"""9Router settings from workspace .env; shell values take precedence."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from tool_translate.infrastructure.secrets import Credential, register_secret


class TranslationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class RouterSettings:
    base_url: str
    model: str
    key: Credential
    timeout: int = 60
    batch_size: int = 20


def read_router_settings(root: Path) -> RouterSettings:
    names = {
        "ROUTER_BASE_URL",
        "ROUTER_MODEL",
        "ROUTER_API_KEY",
        "ROUTER_TIMEOUT_SECONDS",
        "ROUTER_BATCH_SIZE",
    }
    values: dict[str, str] = {}
    path = root / ".env"
    try:
        if path.exists():
            if path.stat().st_size > 65536:
                raise ValueError
            for line in path.read_text("utf-8-sig").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:]
                name, sep, value = line.partition("=")
                name, value = name.strip(), value.strip()
                if name not in names:
                    continue
                if not sep or name in values:
                    raise ValueError
                if value.startswith(("'", '"')):
                    if len(value) < 2 or value[-1] != value[0]:
                        raise ValueError
                    value = value[1:-1]
                else:
                    value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
                values[name] = value
        values.update({name: os.environ[name] for name in names if name in os.environ})
        base = values.get("ROUTER_BASE_URL", "").rstrip("/")
        model = values.get("ROUTER_MODEL", "")
        key = values.get("ROUTER_API_KEY", "")
        if not base or not model or not key:
            raise TranslationError(
                "TRANSLATION_CONFIG",
                "Điền ROUTER_BASE_URL, ROUTER_MODEL, ROUTER_API_KEY trong .env ở gốc dự án.",
            )
        parsed = urlsplit(base)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or any(ord(c) < 33 for c in base + key)
            or (
                parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            )
            or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,200}", model)
            or base.endswith("/chat/completions")
        ):
            raise ValueError
        timeout = int(values.get("ROUTER_TIMEOUT_SECONDS", "60"))
        batch_size = int(values.get("ROUTER_BATCH_SIZE", "20"))
        if not 1 <= timeout <= 600 or not 1 <= batch_size <= 50:
            raise ValueError
        # Register for existing public-data/log redaction, never for media workers.
        register_secret(key)
        return RouterSettings(base, model, Credential(key), timeout, batch_size)
    except TranslationError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise TranslationError(
            "TRANSLATION_CONFIG",
            ".env không hợp lệ. Kiểm URL (HTTPS hoặc HTTP localhost), model, "
            "timeout 1–600, batch 1–50.",
        ) from None
