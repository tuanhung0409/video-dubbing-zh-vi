"""Small stdlib-only IPC. Never imports Qt or model libraries."""

import json
from typing import Any, cast


class AsrError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def decode_event(line: bytes, job_id: str, revision: int, source_hash: str) -> dict[str, Any]:
    try:

        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            result = {}
            for k, v in items:
                if k in result:
                    raise ValueError()
                result[k] = v
            return result

        if len(line) > 65536:
            raise ValueError()
        e = json.loads(line, object_pairs_hook=pairs)
        if set(e) != {
            "version",
            "job_id",
            "revision",
            "source_hash",
            "event",
            "stage",
            "done",
            "total",
            "code",
        }:
            raise ValueError()
        if (
            type(e["version"]) is not int
            or e["version"] != 1
            or e["job_id"] != job_id
            or type(e["revision"]) is not int
            or e["revision"] != revision
            or e["source_hash"] != source_hash
        ):
            raise AsrError("ASR_STALE")
        if e["stage"] != "asr":
            raise ValueError()
        if e["event"] not in ("loading", "progress", "result", "error"):
            raise ValueError()
        if (
            type(e["done"]) is not int
            or type(e["total"]) is not int
            or not 0 <= e["done"] <= e["total"] <= 600
        ):
            raise ValueError()
        codes = {
            "ASR_RESOURCE",
            "ASR_MODEL",
            "ASR_CUDA",
            "ASR_WORKER",
            "ASR_INPUT",
            "ASR_OOM",
            "ASR_ALIGNMENT",
        }
        if (e["event"] == "error" and e["code"] not in codes) or (
            e["event"] != "error" and e["code"] is not None
        ):
            raise ValueError()
        if e["event"] == "result" and e["done"] != e["total"]:
            raise ValueError()
        return cast(dict[str, Any], e)
    except AsrError:
        raise
    except (ValueError, TypeError, KeyError, RecursionError):
        raise AsrError("ASR_PROTOCOL") from None
