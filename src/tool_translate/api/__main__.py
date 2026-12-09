"""Run: .venv-api\\Scripts\\python -m tool_translate.api"""

import io
import sys

from tool_translate.api.settings import ApiConfigError, load_settings
from tool_translate.infrastructure.runtime import require_virtual_environment, workspace_root
from tool_translate.infrastructure.secrets import install_safe_logging


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    install_safe_logging()
    require_virtual_environment()
    try:
        settings = load_settings(workspace_root())
    except ApiConfigError as error:
        print(f"JOB_API_CONFIG: {error}", file=sys.stderr)
        return 2
    import logging

    import uvicorn

    from tool_translate.api.app import create_app

    logging.getLogger().setLevel(logging.INFO)
    if settings.host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            "CẢNH BÁO: API đang mở ra ngoài máy (JOB_API_HOST). Chỉ dùng trong mạng tin cậy.",
            file=sys.stderr,
        )
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,  # keep the redacting root handler from install_safe_logging
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
