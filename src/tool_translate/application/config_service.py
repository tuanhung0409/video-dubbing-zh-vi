"""Public app settings, stage readiness and revision-checked project settings."""

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from tool_translate.domain.configuration import AppConfig, TranslationConfig
from tool_translate.domain.contracts import Versioned
from tool_translate.domain.models import Project, ProjectSettings
from tool_translate.domain.serialization import SchemaError, parse_document, serialize_document
from tool_translate.infrastructure.secrets import KEY_VARIABLES, credential, redact


class ConfigError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def public_document_json(document: Versioned) -> str:
    """All future project/export writers must use this credential-aware boundary."""
    payload = serialize_document(document)
    if redact(payload) != payload:
        raise ConfigError("CONFIG_SECRET_FORBIDDEN", "Không được lưu credential trong cấu hình.")
    return payload


def public_json(config: AppConfig) -> str:
    return public_document_json(config)


def project_settings_from_config(config: AppConfig) -> ProjectSettings:
    data = config.translation.model_dump(mode="json")
    data.update(
        timing_policy=config.timing_policy.model_dump(mode="json"),
        preserve_original_timing=True,
        auto_speed_match=True,
        generate_subtitles=False,
        split_long_sentences=False,
    )
    return ProjectSettings.model_validate(data)


def read_config(path: Path) -> AppConfig:
    if not path.exists():
        return AppConfig(schema_version=1)
    try:
        with path.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            raise ConfigError("CONFIG_SIZE", "Cấu hình vượt giới hạn 64 KiB.")
        config = cast(AppConfig, parse_document("app_config", data.decode("utf-8")))
        public_json(config)
        return config
    except (OSError, UnicodeError):
        raise ConfigError(
            "CONFIG_READ", "Không đọc được cấu hình UTF-8; kiểm tra quyền/file."
        ) from None
    except SchemaError:
        raise ConfigError(
            "CONFIG_INVALID", "Cấu hình sai schema/version; kiểm tra docs/configuration.md."
        ) from None


def write_config(path: Path, config: AppConfig) -> None:
    payload = public_json(config)  # validate before creating/replacing anything
    temporary: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".config-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        raise ConfigError(
            "CONFIG_WRITE", "Không lưu được cấu hình; kiểm tra quyền/dung lượng."
        ) from None
    finally:
        if temporary and Path(temporary).exists():
            Path(temporary).unlink(missing_ok=True)


def translation_readiness(config: TranslationConfig) -> dict[str, object]:
    issues: list[dict[str, str]] = []
    if config.translation_model is None:
        issues.append(
            {"code": "CONFIG_MODEL_MISSING", "message": "Chọn model ID đã kiểm chứng cho provider."}
        )
    available = credential(config.provider) is not None
    if not available:
        issues.append(
            {
                "code": "CONFIG_KEY_MISSING",
                "message": (
                    f"Thiết lập {KEY_VARIABLES[config.provider]} rồi mở lại ứng dụng từ shell đó."
                ),
            }
        )
    return {
        "provider": config.provider,
        "model": config.translation_model,
        "key_status": "available" if available else "missing",
        "issues": issues,
        "ready_for_adapter": not issues,
        "live_api_verified": False,
        "local_asr_requires_key": False,
    }


def inspect_config(path: Path) -> dict[str, object]:
    config = read_config(path)
    return {
        "config": json.loads(public_json(AppConfig.model_validate(config.model_dump(mode="json")))),
        "translation": translation_readiness(config.translation),
    }


def update_project_settings(
    project: Project, settings: ProjectSettings, expected_revision: int
) -> Project:
    if type(expected_revision) is not int or project.revision != expected_revision:
        raise ConfigError(
            "PROJECT_REVISION_CONFLICT", "Project đã thay đổi; đọc lại trước khi sửa settings."
        )
    # Revalidate potentially mutated nested models; never echo the input in an exception.
    try:
        public_document_json(project)
        candidate = ProjectSettings.model_validate(settings.model_dump(mode="json"))
        if candidate == project.settings:
            return project
        data = project.model_dump(mode="json", exclude_unset=True)
        data.update(
            settings=candidate.model_dump(mode="json"),
            revision=project.revision + 1,
            updated_at=max(
                datetime.now(timezone.utc),
                datetime.fromisoformat(project.updated_at.replace("Z", "+00:00")),
            ).isoformat(),
            latest_job_id=None,
        )
        updated = cast(Project, parse_document("project", json.dumps(data, ensure_ascii=False)))
        public_document_json(updated)
        return updated
    except ConfigError:
        raise
    except (ValueError, TypeError):
        raise ConfigError("CONFIG_INVALID", "Settings/project không hợp lệ.") from None
