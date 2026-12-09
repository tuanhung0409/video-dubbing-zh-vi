"""OmniVoice → Vietnamese timeline WAV → attenuated-source mix → MP4."""

import array
import hashlib
import json
import math
import os
import sys
import threading
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from tool_translate.application.asr_service import single_job
from tool_translate.application.config_service import public_document_json
from tool_translate.application.media_service import MediaSnapshot, source_hash, verify_source
from tool_translate.application.translation_service import (
    ImmutableTranslationResult,
    save_translation_json,
)
from tool_translate.domain.dubbing import DubbingSettings, plan_units
from tool_translate.domain.public_data import require_public
from tool_translate.infrastructure.media_process import MediaError, MediaProcessRunner
from tool_translate.infrastructure.runtime import workspace_root
from tool_translate.infrastructure.secrets import redact

MESSAGES = {
    "DUB_CONFIG": "Kiểm config/dubbing.json, đường dẫn model và reference audio/text.",
    "DUB_ENVIRONMENT": "Chưa cài OmniVoice trong .venv-tts; xem docs/dubbing-omnivoice.md.",
    "DUB_SOURCE": "Nguồn, audio track hoặc revision không khớp bản dịch; chọn lại đúng video.",
    "DUB_CANCELLED": "Đã hủy; không công bố WAV/MP4 dở dang.",
    "DUB_OUTPUT": "Không ghi/kiểm được output; kiểm quyền, dung lượng và FFmpeg.",
    "DUB_PROTOCOL": "Worker trả dữ liệu không hợp lệ; không xuất video.",
    "TTS_MODEL": "Không nạp được model/tokenizer; kiểm model và môi trường .venv-tts.",
    "TTS_CUDA": "OmniVoice cần CUDA trong .venv-tts; chưa hỗ trợ CPU fallback.",
    "TTS_OOM": "Thiếu RAM/VRAM cho OmniVoice; đóng ứng dụng nặng rồi thử lại.",
    "TTS_AUDIO": "Audio TTS rỗng, im lặng hoặc sai định dạng; chưa xuất video.",
    "TTS_TIMING": "Lời Việt không vừa timeline trong giới hạn tốc độ; xem manifest trong .partial.",
}


class DubbingError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(
            code + ": " + MESSAGES.get(code, "Lỗi tạo audio/video; chi tiết riêng đã ẩn.")
        )


@dataclass(frozen=True)
class DubbingInput:
    media: MediaSnapshot
    translation: ImmutableTranslationResult
    original_gain_db: float | None = None
    vietnamese_gain_db: float | None = None


@dataclass(frozen=True)
class DubbingResult:
    directory: Path
    source_fingerprint: str
    input_revision: int


def check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise DubbingError("DUB_CANCELLED")


def read_settings(root: Path) -> DubbingSettings:
    try:
        path = root / "config/dubbing.json"
        if path.stat().st_size > 65536:
            raise ValueError
        raw = json.loads(path.read_text("utf-8"))
        require_public(raw)
        return DubbingSettings.model_validate(raw)
    except (OSError, ValueError):
        raise DubbingError("DUB_CONFIG") from None


def wav_frames(path: Path, rate: int, channels: int) -> int:
    try:
        with wave.open(str(path), "rb") as stream:
            if (
                stream.getframerate(),
                stream.getnchannels(),
                stream.getsampwidth(),
                stream.getcomptype(),
            ) != (rate, channels, 2, "NONE"):
                raise DubbingError("TTS_AUDIO")
            frames = stream.getnframes()
            if frames <= 0:
                raise DubbingError("TTS_AUDIO")
            count = 0
            while block := stream.readframes(rate):
                count += len(block)
            if count != frames * channels * 2:
                raise DubbingError("TTS_AUDIO")
            return frames
    except (OSError, wave.Error, EOFError):
        raise DubbingError("TTS_AUDIO") from None


def write_timeline(
    target: Path,
    pieces: list[tuple[int, Path]],
    duration_ms: int,
    cancel: threading.Event,
) -> None:
    """Stream PCM pieces and zeros. Never cut a speech sample or overlap units."""
    total = duration_ms * 48
    with wave.open(str(target), "wb") as output:
        output.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        cursor = 0
        for start_ms, path in pieces:
            start = start_ms * 48
            frames = wav_frames(path, 48000, 1)
            if start < cursor or start + frames > total:
                raise DubbingError("TTS_TIMING")
            while cursor < start:
                check_cancel(cancel)
                count = min(start - cursor, 48000)
                output.writeframesraw(bytes(count * 2))
                cursor += count
            with wave.open(str(path), "rb") as source:
                while data := source.readframes(48000):
                    check_cancel(cancel)
                    output.writeframesraw(data)
                    cursor += len(data) // 2
        while cursor < total:
            check_cancel(cancel)
            count = min(total - cursor, 48000)
            output.writeframesraw(bytes(count * 2))
            cursor += count


class DubbingService:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or workspace_root()).resolve()
        self.runner = MediaProcessRunner()

    def _synthesize(
        self,
        request: dict[str, Any],
        cancel: threading.Event,
        progress: Callable[[dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        python = self.root / ".venv-tts/Scripts/python.exe"
        if not python.is_file():
            raise DubbingError("DUB_ENVIRONMENT")
        request_path = self.root / "work/dubbing-private" / request["job_id"] / "request.json"
        request_path.parent.mkdir(parents=True, exist_ok=False)
        request_path.write_text(json.dumps(request, ensure_ascii=False), "utf-8")
        terminal: dict[str, Any] | None = None
        previous = 0

        def receive(line: bytes) -> None:
            nonlocal terminal, previous
            try:
                event = json.loads(line)
                if terminal is not None or event["job_id"] != request["job_id"]:
                    raise ValueError
                if event["event"] not in {"loading", "progress", "result", "error"}:
                    raise ValueError
                if event["event"] in {"progress", "result"}:
                    if (
                        type(event["done"]) is not int
                        or event["done"] < previous
                        or event["total"] != len(request["units"])
                        or event["done"] > len(request["units"])
                    ):
                        raise ValueError
                    previous = event["done"]
                if event["event"] in {"result", "error"}:
                    terminal = event
                if progress:
                    progress({**event, "stage": "tts"})
            except (ValueError, KeyError, TypeError):
                raise DubbingError("DUB_PROTOCOL") from None

        worker = self.root / "src/tool_translate/infrastructure/tts_worker.py"
        bootstrap = (
            "import sys,runpy;sys.path.insert(0,sys.argv[1]);"
            "sys.argv=sys.argv[2:];runpy.run_path(sys.argv[0],run_name='__main__')"
        )
        result = self.runner.run(
            python,
            ["-I", "-c", bootstrap, str(self.root / "src"), str(worker), str(request_path)],
            timeout=request["settings"]["worker_timeout_seconds"],
            cancel=cancel,
            on_stdout_line=receive,
            stdout_limit=256 * 1024,
        )
        (request_path.parent / "stderr.txt").write_text(result.stderr, "utf-8")
        if terminal is None:
            raise DubbingError("DUB_PROTOCOL")
        if terminal["event"] == "error":
            raise DubbingError(terminal.get("code", "TTS_MODEL"))
        if terminal["done"] != len(request["units"]):
            raise DubbingError("DUB_PROTOCOL")
        path = Path(request["directory"]) / "tts-result.json"
        if path.stat().st_size > 1024 * 1024:
            raise DubbingError("DUB_PROTOCOL")
        data: dict[str, Any] = json.loads(path.read_text("utf-8"))
        return data

    def run(
        self,
        source: DubbingInput,
        output_root: Path,
        cancel: threading.Event | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> DubbingResult:
        cancel = cancel or threading.Event()
        with single_job(self.root):
            return self._run(source, output_root, cancel, progress)

    def _run(
        self,
        source: DubbingInput,
        output_root: Path,
        cancel: threading.Event,
        progress: Callable[[dict[str, Any]], None] | None,
    ) -> DubbingResult:
        check_cancel(cancel)
        document = source.translation.document()
        public_document_json(document)
        asr = document.source_asr
        if (
            asr != source.translation.source.document()
            or asr.source_fingerprint != source.media.fingerprint
            or asr.duration_ms != source.media.media_info.duration_ms
            or asr.audio_stream not in {s.index for s in source.media.media_info.audio_streams}
        ):
            raise DubbingError("DUB_SOURCE")
        verify_source(source.media, cancel)
        settings = read_settings(self.root)
        data = settings.model_dump(mode="json")
        if source.original_gain_db is not None:
            data["original_gain_db"] = source.original_gain_db
        if source.vietnamese_gain_db is not None:
            data["vietnamese_gain_db"] = source.vietnamese_gain_db
        settings = DubbingSettings.model_validate(data)
        model_path = (self.root / settings.model_path).resolve()
        if not (model_path / "manifest.local.json").is_file():
            raise DubbingError("TTS_MODEL")
        reference = None
        if settings.reference_audio:
            reference = (self.root / settings.reference_audio).resolve()
            if not reference.is_file():
                raise DubbingError("DUB_CONFIG")
        units = plan_units(document.segments, asr.duration_ms)
        job = str(uuid4())
        output_root = output_root.resolve()
        output_root.mkdir(parents=True, exist_ok=True)
        staging, final = output_root / (job + ".partial"), output_root / job
        staging.mkdir()
        manifest: dict[str, Any] = {
            "schema_version": 1,
            "job_id": job,
            "status": "processing",
            "source_fingerprint": asr.source_fingerprint,
            "input_revision": asr.input_revision,
            "translation_sha256": hashlib.sha256(source.translation.payload.encode()).hexdigest(),
            "audio_stream": asr.audio_stream,
            "duration_ms": asr.duration_ms,
            "settings": settings.model_dump(mode="json"),
            "units": units,
            "warnings": [
                "SYNTHETIC_VOICE_REVIEW",
                "TTS_TARGET_DURATION_REVIEW",
                "ORIGINAL_SPEECH_REMAINS",
            ],
        }
        try:
            request = {
                "job_id": job,
                "directory": str(staging),
                "model_path": str(model_path),
                "reference_audio": str(reference) if reference else None,
                "settings": settings.model_dump(mode="json"),
                "units": units,
            }
            tts = self._synthesize(request, cancel, progress)
            files = tts["files"]
            if tts["job_id"] != job or len(files) != len(units):
                raise DubbingError("DUB_PROTOCOL")
            aligned = staging / "aligned"
            aligned.mkdir()
            pieces = []
            for i, (unit, item) in enumerate(zip(units, files, strict=True)):
                check_cancel(cancel)
                expected = f"tts_raw/unit-{i:04d}.wav"
                if item["index"] != i or item["path"] != expected:
                    raise DubbingError("DUB_PROTOCOL")
                raw = staging / expected
                if raw.is_symlink() or not raw.resolve().is_relative_to(staging.resolve()):
                    raise DubbingError("DUB_PROTOCOL")
                if raw.stat().st_size > 10 * 1024 * 1024:
                    raise DubbingError("TTS_AUDIO")
                raw_frames = wav_frames(raw, 24000, 1)
                if item["sample_count"] != raw_frames or item["sample_rate"] != 24000:
                    raise DubbingError("DUB_PROTOCOL")
                start, end = int(str(unit["start_ms"])), int(str(unit["end_ms"]))
                slot = (end - start) / 1000
                speed = max(1.0, raw_frames / 24000 / slot * 1.01)
                if speed > settings.maximum_speed:
                    raise DubbingError("TTS_TIMING")
                # Set consistent RMS (-20dBFS), with at most -3dBFS peak and +12dB gain.
                with wave.open(str(raw), "rb") as stream:
                    samples = array.array("h", stream.readframes(raw_frames))
                if sys.byteorder != "little":
                    samples.byteswap()
                peak = max(abs(v) for v in samples) / 32768
                rms = math.sqrt(sum(v * v for v in samples) / len(samples)) / 32768
                if rms < 1e-6 or not math.isfinite(rms):
                    raise DubbingError("TTS_AUDIO")
                gain = min(0.1 / rms, 0.707 / peak, 4.0)
                path = aligned / f"unit-{i:04d}.wav"
                self.runner.run(
                    "ffmpeg",
                    [
                        "-v",
                        "error",
                        "-nostdin",
                        "-n",
                        "-i",
                        str(raw),
                        "-af",
                        f"volume={gain:.9f},atempo={speed:.9f},aresample=48000",
                        "-ac",
                        "1",
                        "-ar",
                        "48000",
                        "-c:a",
                        "pcm_s16le",
                        str(path),
                    ],
                    timeout=60,
                    cancel=cancel,
                )
                frames = wav_frames(path, 48000, 1)
                if frames > (end - start) * 48:
                    raise DubbingError("TTS_TIMING")
                unit.update(
                    raw_sample_count=raw_frames,
                    applied_speed=speed,
                    aligned_sample_count=frames,
                    normalization_gain=gain,
                )
                pieces.append((start, path))
                if progress:
                    progress({"stage": "timing", "done": i + 1, "total": len(units)})
            write_timeline(staging / "vietnamese_audio.wav", pieces, asr.duration_ms, cancel)
            if progress:
                progress({"stage": "mix"})
            self._mix_and_mux(source.media, asr.audio_stream, staging, settings, cancel)
            verify_source(source.media, cancel)
            check_cancel(cancel)
            manifest.update(status="needs_review", tts=tts)
            manifest["files"] = []
            for name in ("vietnamese_audio.wav", "mixed_audio.wav", "dubbed_video.mp4"):
                path = staging / name
                h = source_hash(path, cancel)
                manifest["files"].append(
                    {"path": name, "sha256": h, "size_bytes": path.stat().st_size}
                )
            save_translation_json(source.translation, staging / "translation.json", cancel)
            require_public(manifest)
            payload = json.dumps(manifest, ensure_ascii=False, indent=2)
            if redact(payload) != payload:
                raise DubbingError("DUB_CONFIG")
            with (staging / "manifest.json").open("w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            check_cancel(cancel)
            os.replace(staging, final)
            return DubbingResult(final, asr.source_fingerprint, asr.input_revision)
        except BaseException as error:
            manifest.update(
                status="cancelled" if cancel.is_set() else "failed",
                error_code=getattr(error, "code", "DUB_OUTPUT"),
            )
            (staging / "manifest.json").write_text(
                redact(json.dumps(manifest, ensure_ascii=False, indent=2)), "utf-8"
            )
            if isinstance(error, MediaError) and cancel.is_set():
                raise DubbingError("DUB_CANCELLED") from None
            raise

    def _mix_and_mux(
        self,
        source: MediaSnapshot,
        stream_index: int,
        folder: Path,
        settings: DubbingSettings,
        cancel: threading.Event,
    ) -> None:
        duration = source.media_info.duration_ms / 1000
        filters = (
            f"[0:{stream_index}]asetpts=PTS-({source.video_origin_seconds})/TB,"
            "aresample=48000:async=1:first_pts=0,apad,"
            f"atrim=end_sample={source.media_info.duration_ms * 48},"
            f"aformat=channel_layouts=stereo,volume={settings.original_gain_db}dB[original];"
            f"[1:a]aformat=channel_layouts=stereo,volume={settings.vietnamese_gain_db}dB[vi];"
            "[original][vi]amix=inputs=2:duration=first:normalize=0,"
            "alimiter=limit=0.891:level=0:latency=1[out]"
        )
        self.runner.run(
            "ffmpeg",
            [
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-copyts",
                "-i",
                str(source.path),
                "-i",
                str(folder / "vietnamese_audio.wav"),
                "-filter_complex",
                filters,
                "-map",
                "[out]",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                "-t",
                str(duration),
                str(folder / "mixed_audio.wav"),
            ],
            timeout=180,
            cancel=cancel,
        )
        if wav_frames(folder / "mixed_audio.wav", 48000, 2) != source.media_info.duration_ms * 48:
            raise DubbingError("DUB_OUTPUT")
        self.runner.run(
            "ffmpeg",
            [
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-copyts",
                "-itsoffset",
                str(-float(source.video_origin_seconds)),
                "-i",
                str(source.path),
                "-i",
                str(folder / "mixed_audio.wav"),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-t",
                str(duration),
                "-map_metadata",
                "-1",
                "-movflags",
                "+faststart",
                str(folder / "dubbed_video.mp4"),
            ],
            timeout=180,
            cancel=cancel,
        )
        probe = self.runner.run(
            "ffprobe",
            [
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(folder / "dubbed_video.mp4"),
            ],
            cancel=cancel,
        )
        data = json.loads(probe.stdout)
        video = [s for s in data["streams"] if s["codec_type"] == "video"]
        audio = [s for s in data["streams"] if s["codec_type"] == "audio"]
        if (
            len(video) != 1
            or len(audio) != 1
            or abs(float(video[0].get("start_time", "0"))) > 0.05
            or abs(float(data["format"]["duration"]) - duration) > 0.15
        ):
            raise DubbingError("DUB_OUTPUT")
