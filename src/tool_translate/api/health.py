"""Readiness checks n8n can poll before sending work (HTTP 503 when not ready)."""

import shutil
import subprocess
from pathlib import Path
from typing import Any

from tool_translate.api.jobs import JobRunner
from tool_translate.api.pipeline import Pipeline


def _check(ok: bool, detail: str, required: bool = True) -> dict[str, Any]:
    return {"ok": ok, "detail": detail, "required": required}


def _gpu() -> dict[str, Any]:
    if shutil.which("nvidia-smi") is None:
        return _check(False, "Không thấy nvidia-smi trong PATH", required=False)
    try:
        output = (
            subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            .stdout.strip()
            .splitlines()[0]
        )
        name, used, total = (part.strip() for part in output.split(","))
        return {
            **_check(True, name, required=False),
            "memory_used_mib": int(used),
            "memory_total_mib": int(total),
        }
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return _check(False, "nvidia-smi không trả kết quả", required=False)


def _dubbing_config(root: Path) -> dict[str, Any]:
    from tool_translate.application.dubbing_service import DubbingError, read_settings

    try:
        settings = read_settings(root)
    except DubbingError as error:
        return _check(False, error.code)
    if not ((root / settings.model_path) / "manifest.local.json").is_file():
        return _check(False, "TTS_MODEL")
    return _check(True, "ok")


def readiness(root: Path, jobs_dir: Path, runner: JobRunner, pipeline: Pipeline) -> dict[str, Any]:
    reachable, router_detail = pipeline.router_reachable()
    free_gib = shutil.disk_usage(jobs_dir).free / 1024**3
    checks = {
        "worker": _check(runner.alive(), "running" if runner.alive() else "stopped"),
        "asr_environment": _check((root / ".venv-asr/Scripts/python.exe").is_file(), ".venv-asr"),
        "tts_environment": _check((root / ".venv-tts/Scripts/python.exe").is_file(), ".venv-tts"),
        "ffmpeg": _check(
            shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None,
            "ffmpeg + ffprobe",
        ),
        "translation_router": _check(reachable, router_detail),
        "dubbing_config": _dubbing_config(root),
        "disk": {
            **_check(free_gib >= 5, f"{free_gib:.1f} GiB trống"),
            "free_gib": round(free_gib, 1),
        },
        "gpu": _gpu(),
    }
    ready = all(c["ok"] for c in checks.values() if c["required"])
    return {
        "status": "ok" if ready else "degraded",
        "queue": {"waiting": runner.queue.qsize(), "running_job": runner.current},
        "checks": checks,
    }
