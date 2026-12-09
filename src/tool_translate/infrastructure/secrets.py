"""Environment credentials and a conservative diagnostic redaction boundary."""

import logging
import os
import re
import sys
import traceback
from collections.abc import Mapping
from urllib.parse import quote, quote_plus

KEY_VARIABLES = {
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "9router": "ROUTER_API_KEY",
}
_REGISTERED_SECRETS: set[str] = set()


def register_secret(value: str) -> None:
    """Include file credentials in redaction without changing shell configuration."""
    if value:
        _REGISTERED_SECRETS.add(value)


class Credential:
    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Only the future HTTP adapter should call this; never log its return value."""
        return self._value

    def __repr__(self) -> str:
        return "Credential([REDACTED])"

    __str__ = __repr__


def credential(provider: str, environment: Mapping[str, str] | None = None) -> Credential | None:
    values = os.environ if environment is None else environment
    value = values.get(KEY_VARIABLES[provider], "")
    if not value or value != value.strip() or any(ord(c) < 33 for c in value):
        return None
    return Credential(value)


def redact(text: str, environment: Mapping[str, str] | None = None) -> str:
    values = os.environ if environment is None else environment
    # Exact replacement also covers custom provider credentials, including encoded URLs.
    secrets = {values.get(name, "") for name in KEY_VARIABLES.values()}
    secrets.update(_REGISTERED_SECRETS)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            for form in sorted(
                {secret, quote(secret, safe=""), quote_plus(secret)}, key=len, reverse=True
            ):
                text = text.replace(form, "[REDACTED]")
    text = re.sub(r"(?:AIza|sk-or-|sk-)[A-Za-z0-9_-]{10,}", "[REDACTED]", text)
    text = re.sub(r"(?i)(bearer\s+)[^\s\"']+", r"\1[REDACTED]", text)
    text = re.sub(
        r"(?i)((?:api[_-]?key|authorization|token|secret)[\"']?\s*[:=]\s*[\"']?)[^\s\"',&}]+",
        r"\1[REDACTED]",
        text,
    )
    return text


class SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Operate on a copy: other handlers must install this formatter too.
        safe = logging.makeLogRecord(record.__dict__.copy())
        safe.msg = redact(record.getMessage())
        safe.args = ()
        safe.exc_text = None
        if record.exc_info:
            safe.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))
            safe.exc_info = None
        if safe.stack_info:
            safe.stack_info = redact(safe.stack_info)
        return redact(super().format(safe))


def safe_exception_hook(kind: type[BaseException], error: BaseException, trace: object) -> None:
    # Avoid raw third-party exception strings, source lines or local variables.
    print("UNHANDLED_ERROR: Lỗi ứng dụng; chi tiết đầu vào đã ẩn.", file=sys.stderr)


def install_safe_logging() -> None:
    sys.excepthook = safe_exception_hook
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for handler in root.handlers:
        handler.setFormatter(SafeFormatter("%(levelname)s %(name)s: %(message)s"))
