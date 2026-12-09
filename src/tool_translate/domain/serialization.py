"""Validated JSON boundary with stable, safe errors and no input echo."""

import json
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from pydantic_core import PydanticCustomError

from tool_translate.domain.asr_snapshot import AsrSnapshot
from tool_translate.domain.configuration import AppConfig
from tool_translate.domain.models import (
    AlignedArtifact,
    ExportManifest,
    FileArtifact,
    Job,
    Project,
    Segment,
    TimingResult,
    TTSArtifact,
    Versioned,
)
from tool_translate.domain.public_data import require_public
from tool_translate.domain.translation import TranslationSnapshot
from tool_translate.domain.workflow import ExecutionSnapshot

MODELS: dict[str, type[Versioned]] = {
    "translation_snapshot": TranslationSnapshot,
    "asr_snapshot": AsrSnapshot,
    "app_config": AppConfig,
    "project": Project,
    "segment": Segment,
    "tts_raw": TTSArtifact,
    "aligned_audio": AlignedArtifact,
    "file_artifact": FileArtifact,
    "timing": TimingResult,
    "job": Job,
    "export": ExportManifest,
    "execution": ExecutionSnapshot,
}


@dataclass(frozen=True)
class SchemaIssue:
    code: str
    location: str
    message: str


class SchemaError(ValueError):
    def __init__(self, issues: list[SchemaIssue]) -> None:
        self.issues = issues
        super().__init__("; ".join(f"{i.code} at {i.location}: {i.message}" for i in issues))


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise SchemaError([SchemaIssue("JSON_DUPLICATE_KEY", "$", "Duplicate object key")])
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise SchemaError([SchemaIssue("JSON_NONFINITE", "$", "JSON forbids nonfinite numbers")])


def parse_document(kind: str, payload: str) -> Versioned:
    if kind not in MODELS:
        raise SchemaError([SchemaIssue("DOCUMENT_KIND", "$", "Unsupported document kind")])
    try:
        data = json.loads(payload, object_pairs_hook=_pairs, parse_constant=_constant)
    except SchemaError:
        raise
    except (ValueError, RecursionError):
        raise SchemaError(
            [SchemaIssue("JSON_INVALID", "$", "Cannot decode JSON document")]
        ) from None
    try:
        require_public(data)
        return MODELS[kind].model_validate(data)
    except PydanticCustomError:
        raise SchemaError(
            [
                SchemaIssue(
                    "CONFIG_SECRET_FORBIDDEN", "$", "Credentials are forbidden in public documents"
                )
            ]
        ) from None
    except ValidationError as error:
        issues = []
        for entry in error.errors(include_url=False, include_context=False, include_input=False):
            location = ".".join(str(part) for part in entry["loc"]) or "$"
            raw_code = entry["type"]
            if raw_code.isupper():
                code, message = raw_code, entry["msg"]
            elif entry["loc"] and entry["loc"][-1] == "schema_version":
                code, message = "SCHEMA_VERSION", "Missing or unsupported schema version"
            elif raw_code == "extra_forbidden":
                code, message = "SCHEMA_UNKNOWN_FIELD", "Unknown field is forbidden"
            elif raw_code == "missing":
                code, message = "SCHEMA_REQUIRED", "Required field is missing"
            else:
                code, message = "SCHEMA_VALUE", "Field has invalid type or value"
            issues.append(SchemaIssue(code, location, message))
        raise SchemaError(issues) from None


def serialize_document(document: Versioned) -> str:
    # Revalidate at boundary: nested containers/model_copy may have been changed by callers.
    payload = json.dumps(
        document.model_dump(mode="json", exclude_unset=True),
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
    )
    kind = next(name for name, model in MODELS.items() if type(document) is model)
    parse_document(kind, payload)
    return payload


def json_schema(kind: str) -> dict[str, Any]:
    schema = MODELS[kind].model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://tool-translate.local/schema/v1/{kind}.json"
    schema["x-runtime-validation"] = (
        "Cross-field invariants require parse_document; see docs/schema/README.md"
    )
    return schema
