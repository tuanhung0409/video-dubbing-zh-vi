"""Job API settings from the shell or the workspace .env (shell values win)."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from tool_translate.infrastructure.secrets import register_secret

NAMES = {
    "JOB_API_KEY",
    "JOB_API_HOST",
    "JOB_API_PORT",
    "JOB_API_INBOX",
    "JOB_API_CALLBACK_PREFIX",
    "JOB_API_MAX_UPLOAD_MB",
}
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm"}


class ApiConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class ApiSettings:
    root: Path
    api_key: str
    host: str
    port: int
    inbox: Path
    jobs_dir: Path
    callback_prefix: str | None
    max_upload_bytes: int


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text("utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if name not in NAMES or not sep:
            continue
        if value[:1] in {"'", '"'} and len(value) >= 2 and value[-1] == value[0]:
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[name] = value
    return values


def load_settings(root: Path) -> ApiSettings:
    values = _read_env_file(root / ".env")
    values.update({name: os.environ[name] for name in NAMES if name in os.environ})
    key = values.get("JOB_API_KEY", "")
    if len(key) < 16 or any(ord(c) < 33 for c in key):
        raise ApiConfigError(
            "JOB_API_KEY phải dài ít nhất 16 ký tự, không có khoảng trắng; đặt trong .env."
        )
    register_secret(key)
    host = values.get("JOB_API_HOST", "127.0.0.1")
    try:
        port = int(values.get("JOB_API_PORT", "8765"))
        max_mb = int(values.get("JOB_API_MAX_UPLOAD_MB", "1024"))
    except ValueError:
        raise ApiConfigError("JOB_API_PORT và JOB_API_MAX_UPLOAD_MB phải là số nguyên.") from None
    if not 1 <= port <= 65535 or not 1 <= max_mb <= 8192:
        raise ApiConfigError("JOB_API_PORT hoặc JOB_API_MAX_UPLOAD_MB ngoài giới hạn.")
    inbox = Path(values.get("JOB_API_INBOX") or root / "work/api-inbox").resolve()
    prefix = values.get("JOB_API_CALLBACK_PREFIX") or None
    if prefix is not None and not re.match(r"https?://[^\s/]+/", prefix):
        raise ApiConfigError("JOB_API_CALLBACK_PREFIX phải là URL http(s) kết thúc bằng '/'.")
    jobs_dir = (root / "work/api-jobs").resolve()
    inbox.mkdir(parents=True, exist_ok=True)
    jobs_dir.mkdir(parents=True, exist_ok=True)
    return ApiSettings(root, key, host, port, inbox, jobs_dir, prefix, max_mb * 1024 * 1024)
