"""Bounded argv runner. Windows job ownership is established before target launch."""

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

from tool_translate.infrastructure.secrets import KEY_VARIABLES, redact

MESSAGES = {
    "MEDIA_BINARY_MISSING": "Không tìm thấy FFmpeg/ffprobe; kiểm PATH hoặc cấu hình binary.",
    "MEDIA_PROCESS_FAILED": "Công cụ media thất bại; kiểm file/codec và diagnostic đã che.",
    "MEDIA_TIMEOUT": "Xử lý media quá thời gian; thử file ngắn hơn.",
    "MEDIA_CANCELLED": "Đã hủy xử lý media; không công bố file partial.",
    "MEDIA_OUTPUT_LIMIT": "Output công cụ vượt giới hạn; từ chối parse dữ liệu partial.",
    "MEDIA_OWNERSHIP": "Không thiết lập được process ownership; không chạy công cụ.",
    "MEDIA_INPUT": "Video/track/metadata không hợp lệ hoặc chưa hỗ trợ trong bản MP4 này.",
    "MEDIA_SOURCE_CHANGED": "Nguồn đã thay đổi; chọn lại video trước khi xử lý.",
    "MEDIA_STORAGE": "Không lưu được artifact; kiểm quyền/dung lượng/thư mục output.",
    "MEDIA_WAV_INVALID": "WAV sai format/sample count/timeline; không công bố artifact.",
}


class MediaError(RuntimeError):
    def __init__(self, code: str, diagnostic: str = "") -> None:
        self.code = code
        self.diagnostic = redact(diagnostic[-65536:])
        super().__init__(f"{code}: {MESSAGES[code]}")


class _Basic(ctypes.Structure):
    _fields_ = [
        ("ProcessTime", ctypes.c_int64),
        ("JobTime", ctypes.c_int64),
        ("Flags", wintypes.DWORD),
        ("MinWorkingSet", ctypes.c_size_t),
        ("MaxWorkingSet", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("Priority", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint64)
        for name in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")
    ]


class _Extended(ctypes.Structure):
    _fields_ = [
        ("Basic", _Basic),
        ("IO", _IO),
        ("ProcessMemory", ctypes.c_size_t),
        ("JobMemory", ctypes.c_size_t),
        ("PeakProcessMemory", ctypes.c_size_t),
        ("PeakJobMemory", ctypes.c_size_t),
    ]


class _OwnedJob:
    def __init__(self) -> None:
        if os.name != "nt":
            raise MediaError("MEDIA_OWNERSHIP")
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self.api.SetInformationJobObject.restype = wintypes.BOOL
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.AssignProcessToJobObject.restype = wintypes.BOOL
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.CloseHandle.restype = wintypes.BOOL
        self.handle = self.api.CreateJobObjectW(None, None)
        info = _Extended()
        info.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway
        if not self.handle or not self.api.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            self.close()
            raise MediaError("MEDIA_OWNERSHIP")

    def assign(self, process: subprocess.Popen[bytes]) -> None:
        if not self.api.AssignProcessToJobObject(self.handle, int(process._handle)):  # type: ignore[attr-defined]
            raise MediaError("MEDIA_OWNERSHIP")

    def close(self) -> None:
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


# The bootstrap cannot launch a target before receiving stdin AFTER assignment to our job.
_BOOTSTRAP = """
import json, subprocess, sys
request = json.loads(sys.stdin.buffer.readline())
try:
    child = subprocess.Popen(request, shell=False, stdin=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    raise SystemExit(child.wait())
except OSError:
    raise SystemExit(126)
"""


@dataclass(frozen=True)
class ProcessResult:
    stdout: bytes
    stderr: str
    elapsed_seconds: float
    stderr_truncated: bool


class _Capture:
    def __init__(
        self, limit: int, tail: bool, callback: Callable[[bytes], None] | None = None
    ) -> None:
        self.limit, self.tail = limit, tail
        self.callback = callback
        self.callback_error: Exception | None = None
        self.pending = bytearray()
        self.data = bytearray()
        self.exceeded = threading.Event()

    def drain(self, stream: BinaryIO) -> None:
        while block := stream.read1(8192):  # type: ignore[attr-defined]
            if self.callback is not None and self.callback_error is None:
                try:
                    self.pending.extend(block)
                    while b"\n" in self.pending:
                        line, _, rest = self.pending.partition(b"\n")
                        self.pending = bytearray(rest)
                        self.callback(bytes(line))
                    if len(self.pending) > 65536:
                        raise ValueError("IPC line too large")
                except Exception as error:
                    self.callback_error = error
            if len(self.data) + len(block) > self.limit:
                self.exceeded.set()
            if self.tail:
                self.data.extend(block)
                if len(self.data) > self.limit:
                    del self.data[: -self.limit]
            else:
                self.data.extend(block[: max(0, self.limit - len(self.data))])


class MediaProcessRunner:
    def run(
        self,
        executable: Path | str,
        arguments: list[str],
        *,
        timeout: float = 30,
        cancel: threading.Event | None = None,
        stdout_limit: int = 2 * 1024 * 1024,
        stderr_limit: int = 65536,
        on_stdout_line: Callable[[bytes], None] | None = None,
    ) -> ProcessResult:
        if timeout <= 0 or stdout_limit <= 0 or stderr_limit <= 0:
            raise ValueError("Invalid runner limits")
        binary = shutil.which(str(executable))
        if binary is None or not Path(binary).is_file():
            raise MediaError("MEDIA_BINARY_MISSING")
        if cancel is not None and cancel.is_set():
            raise MediaError("MEDIA_CANCELLED")
        job = _OwnedJob()
        process: subprocess.Popen[bytes] | None = None
        threads: list[threading.Thread] = []
        started = time.monotonic()
        stdout, stderr = _Capture(stdout_limit, False, on_stdout_line), _Capture(stderr_limit, True)
        environment = {k: v for k, v in os.environ.items() if k not in KEY_VARIABLES.values()}
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", _BOOTSTRAP],
                shell=False,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
                env=environment,
            )
            job.assign(process)
            assert (
                process.stdin is not None
                and process.stdout is not None
                and process.stderr is not None
            )
            for capture, stream in ((stdout, process.stdout), (stderr, process.stderr)):
                thread = threading.Thread(target=capture.drain, args=(stream,), daemon=True)
                thread.start()
                threads.append(thread)
            process.stdin.write(
                json.dumps([str(Path(binary).resolve()), *arguments]).encode("utf-8") + b"\n"
            )
            process.stdin.close()
            while process.poll() is None:
                if cancel is not None and cancel.is_set():
                    raise MediaError("MEDIA_CANCELLED")
                if time.monotonic() - started > timeout:
                    raise MediaError("MEDIA_TIMEOUT")
                if stdout.callback_error is not None:
                    raise stdout.callback_error
                if stdout.exceeded.is_set():
                    raise MediaError("MEDIA_OUTPUT_LIMIT")
                time.sleep(0.02)
            job.close()  # also closes orphan descendants/pipe writers before draining
            for thread in threads:
                thread.join(timeout=3)
            if any(thread.is_alive() for thread in threads):
                raise MediaError("MEDIA_PROCESS_FAILED")
            if cancel is not None and cancel.is_set():
                raise MediaError("MEDIA_CANCELLED")
            if stdout.callback_error is not None:
                raise stdout.callback_error
            if on_stdout_line is not None and stdout.pending:
                raise ValueError("Unterminated IPC line")
            diagnostic = redact(bytes(stderr.data).decode("utf-8", errors="replace"))
            if stdout.exceeded.is_set():
                raise MediaError("MEDIA_OUTPUT_LIMIT")
            if process.returncode:
                raise MediaError("MEDIA_PROCESS_FAILED", diagnostic)
            return ProcessResult(
                bytes(stdout.data), diagnostic, time.monotonic() - started, stderr.exceeded.is_set()
            )
        except OSError:
            raise MediaError("MEDIA_PROCESS_FAILED") from None
        finally:
            job.close()
            if process is not None:
                if process.poll() is None:
                    process.kill()  # only our gated bootstrap, never arbitrary PID/name
                process.wait(timeout=5)
                for thread in threads:
                    thread.join(timeout=3)
                for pipe in (process.stdin, process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()


def tool_inventory(runner: MediaProcessRunner) -> dict[str, object]:
    versions = {}
    for name in ("ffmpeg", "ffprobe"):
        result = runner.run(name, ["-version"])
        versions[name] = result.stdout.decode("utf-8", errors="replace")
    filters = runner.run("ffmpeg", ["-hide_banner", "-filters"]).stdout.decode("utf-8")
    encoders = runner.run("ffmpeg", ["-hide_banner", "-encoders"]).stdout.decode("utf-8")
    required = {
        "aresample": "aresample" in filters,
        "apad": "apad" in filters,
        "atrim": "atrim" in filters,
        "asetpts": "asetpts" in filters,
        "pcm_s16le": "pcm_s16le" in encoders,
    }
    if not all(required.values()):
        raise MediaError("MEDIA_INPUT")
    return {
        "versions": versions,
        "required_capabilities": required,
        "ownership": "Windows Job Object, gated argv bootstrap",
        "shell": False,
    }
