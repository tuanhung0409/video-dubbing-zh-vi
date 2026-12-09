"""Isolated worker entry. stdout is bounded NDJSON only, never model logs."""

import contextlib
import importlib
import json
import math
import os
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, TextIO

from tool_translate.infrastructure.asr_adapter import REVISIONS, FunAsrAdapter, digest, plain_text
from tool_translate.infrastructure.asr_protocol import AsrError
from tool_translate.infrastructure.subtitle_cues import subtitle_cues


def atomic_json(path: Path, value: Any) -> None:
    with path.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())


def run(request: dict[str, Any], output: TextIO) -> None:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["MODELSCOPE_OFFLINE"] = "1"
    if request["model_revisions"] != REVISIONS:
        raise AsrError("ASR_MODEL")
    started = time.monotonic()
    root, directory = Path(request["root"]), Path(request["directory"])

    def emit(event: str, done: int = 0, total: int = 0, code: str | None = None) -> None:
        output.write(
            json.dumps(
                dict(
                    version=1,
                    stage="asr",
                    job_id=request["job_id"],
                    revision=request["revision"],
                    source_hash=request["source_hash"],
                    event=event,
                    done=done,
                    total=total,
                    code=code,
                )
            )
            + "\n"
        )
        output.flush()

    psutil = importlib.import_module("psutil")

    if (
        sys.prefix == sys.base_prefix
        or Path(sys.executable).resolve() != (root / ".venv-asr/Scripts/python.exe").resolve()
    ):
        raise AsrError("ASR_INPUT")
    # Provisional admission only, not a guarantee of whole-system headroom.
    if psutil.virtual_memory().available < 2500 * 1024**2:
        emit("error", code="ASR_RESOURCE")
        return
    peaks = dict(rss_bytes=0, min_available_ram_bytes=psutil.virtual_memory().available)
    stop = threading.Event()

    def sample() -> None:
        process = psutil.Process()
        while not stop.is_set():
            peaks["rss_bytes"] = max(peaks["rss_bytes"], process.memory_info().rss)
            peaks["min_available_ram_bytes"] = min(
                peaks["min_available_ram_bytes"], psutil.virtual_memory().available
            )
            stop.wait(0.05)

    monitor = threading.Thread(target=sample, daemon=True)
    monitor.start()
    try:
        emit("loading")
        adapter = FunAsrAdapter(root)
        load_seconds = time.monotonic() - started
        np = importlib.import_module("numpy")

        wavpath = Path(request["audio"])
        if digest(wavpath) != request["audio_checksum"]:
            raise AsrError("ASR_INPUT")
        rawdir = directory / "raw" / request["job_id"]
        rawdir.mkdir(parents=True)
        regions: list[dict[str, Any]] = []
        chunks: list[dict[str, int]] = []
        rawfiles: list[dict[str, str]] = []
        transcript_warnings: list[str] = []
        with wave.open(str(wavpath), "rb") as wav:
            count = wav.getnframes()
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (
                16000,
                1,
                2,
            ) or count > 180 * 16000:
                raise AsrError("ASR_INPUT")
            total = math.ceil(count / 480000)
            previous = 0
            for index in range(total):
                offset = index * 480000
                data = wav.readframes(min(480000, count - offset))
                pcm = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
                if len(pcm) != min(480000, count - offset):
                    raise AsrError("ASR_INPUT")
                vr = adapter.detect(pcm)
                raw = dict(
                    chunk_index=index,
                    start_sample=offset,
                    end_sample=offset + len(pcm),
                    vad=vr,
                    asr=[],
                )
                for response in vr:
                    for pair in response.get("value", []):
                        if len(pair) != 2 or any(type(t) is not int for t in pair):
                            raise AsrError("ASR_INPUT")
                        a, b = pair
                        upper = len(pcm) * 1000 / 16000
                        if a < 0 or b <= a or b > upper + 40:
                            raise AsrError("ASR_INPUT")
                        end = min(b, math.floor(upper))
                        start = a
                        mapped_a, mapped_b = offset // 16 + start, offset // 16 + end
                        if mapped_b <= mapped_a or mapped_a < previous:
                            raise AsrError("ASR_INPUT")
                        result = adapter.transcribe(pcm[start * 16 : min(end * 16, len(pcm))])
                        if (
                            not isinstance(result, list)
                            or len(result) != 1
                            or not isinstance(result[0].get("text"), str)
                        ):
                            raise AsrError("ASR_INPUT")
                        text, tags = plain_text(result[0]["text"])
                        if not any(c.isalnum() for c in text):
                            transcript_warnings.append("NONLEXICAL_ASR_REGION")
                        warnings: list[str] = []
                        if b > upper:
                            warnings.append("VAD_END_CLAMPED")
                        if (index > 0 and a < 250) or (index < total - 1 and end > upper - 250):
                            warnings.append("CHUNK_BOUNDARY_REVIEW")
                        if not text:
                            warnings.append("ASR_EMPTY_TEXT")
                        raw["asr"].append(dict(vad_pair=pair, response=result, control_tags=tags))
                        # Preserve the actual response even when alignment validation fails.
                        atomic_json(rawdir / f"chunk-{index:03d}.json", raw)
                        regions.extend(
                            subtitle_cues(
                                result[0],
                                mapped_a,
                                mapped_b,
                                f"raw/{request['job_id']}/chunk-{index:03d}.json",
                                warnings,
                            )
                        )
                        previous = mapped_b
                path = rawdir / f"chunk-{index:03d}.json"
                atomic_json(path, raw)
                rawfiles.append(
                    dict(path=path.relative_to(directory).as_posix(), checksum=digest(path))
                )
                chunks.append(dict(start_sample=offset, end_sample=offset + len(pcm)))
                emit("progress", index + 1, total)
        stop.set()
        monitor.join()
        telemetry = dict(
            **peaks,
            elapsed_seconds=time.monotonic() - started,
            load_seconds=load_seconds,
            inference_seconds=time.monotonic() - started - load_seconds,
            peak_cuda_allocated_bytes=adapter.torch.cuda.max_memory_allocated(),
            peak_cuda_reserved_bytes=adapter.torch.cuda.max_memory_reserved(),
            interpreter_environment=".venv-asr",
            python_version=sys.version.split()[0],
            input_samples=count,
            windows=chunks,
            max_window_samples=480000,
            queue_depth=1,
            model_revisions=REVISIONS,
        )
        atomic_json(directory / "telemetry.json", telemetry)
        if (
            peaks["rss_bytes"] > 4500 * 1024**2
            or telemetry["peak_cuda_allocated_bytes"] > 2 * 1024**3
        ):
            raise AsrError("ASR_RESOURCE")
        atomic_json(
            directory / "worker-result.json",
            dict(
                job_id=request["job_id"],
                revision=request["revision"],
                source_hash=request["source_hash"],
                regions=regions,
                timing_mode="sensevoice_ctc",
                warnings=sorted(set(transcript_warnings)),
                rawfiles=rawfiles,
                model_revisions=REVISIONS,
                sample_count=count,
            ),
        )
        emit("result", total, total)
    except Exception as error:
        code = (
            error.code
            if isinstance(error, AsrError)
            else ("ASR_OOM" if "out of memory" in str(error).lower() else "ASR_WORKER")
        )
        emit("error", code=code)
    finally:
        stop.set()
        monitor.join(timeout=1)


if __name__ == "__main__":
    protocol = sys.stdout
    protocol.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    with contextlib.redirect_stdout(sys.stderr):
        run(json.loads(Path(sys.argv[1]).read_text("utf-8")), protocol)
