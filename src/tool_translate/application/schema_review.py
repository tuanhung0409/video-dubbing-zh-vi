"""Read-only schema inspection shared by CLI and UI. Does not load/save a project."""

import json
from pathlib import Path

from tool_translate.domain.serialization import SchemaError, parse_document, serialize_document


def inspect_schema(kind: str, payload: str) -> dict[str, object]:
    try:
        model = parse_document(kind, payload)
        normalized = serialize_document(model)
    except SchemaError as error:
        return {
            "status": "INVALID",
            "issues": [
                {"code": issue.code, "location": issue.location, "message": issue.message}
                for issue in error.issues
            ],
        }
    return {
        "status": "VALID",
        "schema_version": 1,
        "kind": kind,
        "normalized": json.loads(normalized),
        "scope": "Schema only; no media/model/artifact file verification",
    }


def inspect_schema_file(kind: str, path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            content = handle.read(1_048_577)
        if len(content) > 1_048_576:
            return {
                "status": "INVALID",
                "issues": [
                    {
                        "code": "SCHEMA_FILE_LIMIT",
                        "location": "$",
                        "message": "Schema review accepts at most 1 MiB",
                    }
                ],
            }
        return inspect_schema(kind, content.decode("utf-8"))
    except (OSError, UnicodeError):
        return {
            "status": "INVALID",
            "issues": [
                {
                    "code": "SCHEMA_FILE_READ",
                    "location": "$",
                    "message": "Cannot read UTF-8 schema document",
                }
            ],
        }
