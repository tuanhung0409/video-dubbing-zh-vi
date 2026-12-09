"""Isolated OmniVoice process. stdout is progress JSON; model logs use stderr."""

import contextlib
import hashlib
import importlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, TextIO


def run(request: dict[str, Any], protocol: TextIO) -> None:
    def emit(event: str, **values: object) -> None:
        protocol.write(json.dumps({"event": event, "job_id": request["job_id"], **values}) + "\n")
        protocol.flush()

    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        emit("loading")
        np = importlib.import_module("numpy")
        sf = importlib.import_module("soundfile")
        torch = importlib.import_module("torch")
        OmniVoice = importlib.import_module("omnivoice").OmniVoice

        if not torch.cuda.is_available():
            emit("error", code="TTS_CUDA")
            return
        torch.set_num_threads(4)
        torch.cuda.reset_peak_memory_stats()
        torch.manual_seed(request["settings"]["seed"])
        model_path = Path(request["model_path"])
        lock = json.loads((model_path / "manifest.local.json").read_text("utf-8"))
        for item in lock["files"]:
            file = (model_path / item["path"]).resolve()
            if not file.is_relative_to(model_path.resolve()) or not file.is_file():
                raise ValueError("Invalid model path")
            h = hashlib.sha256()
            with file.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    h.update(block)
            if h.hexdigest() != item["sha256"]:
                raise ValueError("Model checksum mismatch")
        emit("loading")
        started = time.monotonic()
        model = OmniVoice.from_pretrained(
            str(model_path),
            device_map="cuda:0",
            dtype=torch.float16,
            attn_implementation="sdpa",
            load_asr=False,
        )
        sr = int(model.sampling_rate)
        if sr != 24000:
            raise ValueError("Unexpected sample rate")
        folder = Path(request["directory"])
        raw = folder / "tts_raw"
        raw.mkdir()
        settings = request["settings"]
        common = {"num_step": settings["num_steps"], "pad_duration": 0.0, "fade_duration": 0.02}
        if request.get("reference_audio"):
            prompt = model.create_voice_clone_prompt(
                ref_audio=request["reference_audio"],
                ref_text=settings["reference_text"],
            )
            voice_mode = "reference"
        else:
            # Bootstrap a synthetic voice, then reuse it; never clone the source actor.
            text = "Xin chào các bạn. Đây là giọng đọc tiếng Việt dành cho bản thuyết minh hôm nay."
            voice = model.generate(text=text, language="vi", duration=6.0, **common)[0]
            sf.write(str(raw / "voice-reference.wav"), voice, sr, subtype="PCM_16")
            prompt = model.create_voice_clone_prompt(
                ref_audio=str(raw / "voice-reference.wav"),
                ref_text=text,
            )
            voice_mode = "synthetic_reference"
        files = []
        units = request["units"]
        for i, unit in enumerate(units):
            slot = (unit["end_ms"] - unit["start_ms"]) / 1000
            # Fixed duration conditions the TTS decoder; it does not establish naturalness.
            audio = model.generate(
                text=unit["text"],
                language="vi",
                voice_clone_prompt=prompt,
                duration=slot,
                **common,
            )[0]
            audio = np.asarray(audio).reshape(-1)
            if not len(audio) or not np.isfinite(audio).all() or np.max(np.abs(audio)) < 1e-5:
                emit("error", code="TTS_AUDIO")
                return
            path = raw / f"unit-{i:04d}.wav"
            sf.write(str(path), audio, sr, subtype="PCM_16")
            files.append(
                {
                    "index": i,
                    "path": f"tts_raw/{path.name}",
                    "sample_count": len(audio),
                    "sample_rate": sr,
                }
            )
            emit("progress", done=i + 1, total=len(units))
        result = {
            "job_id": request["job_id"],
            "files": files,
            "voice_mode": voice_mode,
            "model_id": lock["model_id"],
            "model_revision": lock["revision"],
            "elapsed_seconds": time.monotonic() - started,
            "peak_cuda_allocated_bytes": torch.cuda.max_memory_allocated(),
        }
        (folder / "tts-result.json").write_text(json.dumps(result), "utf-8")
        emit("result", done=len(units), total=len(units))
    except Exception as error:
        code = "TTS_OOM" if "out of memory" in str(error).lower() else "TTS_MODEL"
        emit("error", code=code)


if __name__ == "__main__":
    output = sys.stdout
    output.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    with contextlib.redirect_stdout(sys.stderr):
        run(json.loads(Path(sys.argv[1]).read_text("utf-8")), output)
