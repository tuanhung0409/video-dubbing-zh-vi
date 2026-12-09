"""Publish the exact immutable public snapshot and its verified raw sidecar."""

import json
import os
import threading
from pathlib import Path
from uuid import UUID, uuid4

from tool_translate.application.asr_service import ImmutableAsrResult
from tool_translate.application.config_service import public_document_json
from tool_translate.domain.public_data import require_public
from tool_translate.infrastructure.asr_adapter import digest
from tool_translate.infrastructure.asr_protocol import AsrError
from tool_translate.infrastructure.secrets import redact


def save_asr_json(
    result: ImmutableAsrResult, target: Path, cancel: threading.Event | None = None
) -> Path:
    return save_snapshot_bundle(result, target, cancel, result.payload)


def save_snapshot_bundle(
    result: ImmutableAsrResult,
    target: Path,
    cancel: threading.Event | None,
    payload: str,
) -> Path:
    """JSON is the commit marker. Never overwrite a mismatched raw bundle."""
    document = result.document()
    public_document_json(document)
    require_public(json.loads(payload))
    if redact(payload) != payload:
        raise AsrError("ASR_PRIVATE_DATA")
    target = Path(target).absolute()
    if target.suffix.lower() != ".json" or not target.parent.is_dir() or target.is_symlink():
        raise AsrError("EXPORT_PATH")
    if target.resolve().is_relative_to(result.directory.resolve()):
        raise AsrError("EXPORT_PATH")  # never overwrite the immutable source bundle
    if target.parent.parent.name.lower() == "raw":
        try:
            UUID(target.parent.name)
        except ValueError:
            pass
        else:
            raise AsrError("EXPORT_PATH")  # protect raw namespaces already referenced by JSON
    namespace = Path("raw") / document.job_id
    paths = [Path(a.relative_path) for a in document.artifacts]
    if any(p.parent != namespace for p in paths):
        raise AsrError("EXPORT_LAYOUT")
    parent = target.parent.resolve()
    raw_parent = parent / "raw"
    if raw_parent.resolve() != raw_parent or raw_parent.is_symlink():
        raise AsrError("EXPORT_PATH")
    destination = parent / namespace
    stage = raw_parent / (document.job_id + "." + str(uuid4()) + ".partial")
    temporary = parent / ("." + target.name + "." + str(uuid4()) + ".partial")

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise AsrError("EXPORT_CANCELLED")

    def validate_raw(path: Path, checksum: str, base: Path) -> bytes:
        if not path.resolve().is_relative_to(base.resolve()) or path.is_symlink():
            raise AsrError("EXPORT_ARTIFACT")
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            raise AsrError("EXPORT_ARTIFACT")
        payload = path.read_bytes()
        if digest(path) != checksum:
            raise AsrError("EXPORT_ARTIFACT")
        text = payload.decode("utf-8")
        require_public(json.loads(text))
        if redact(text) != text:
            raise AsrError("ASR_PRIVATE_DATA")
        return payload

    try:
        check_cancel()
        raw_parent.mkdir(exist_ok=True)
        stage.mkdir()
        for artifact in document.artifacts:
            check_cancel()
            source = result.directory / artifact.relative_path
            raw_payload = validate_raw(source, artifact.checksum, result.directory)
            path = stage / Path(artifact.relative_path).name
            with path.open("xb") as file:
                file.write(raw_payload)
                file.flush()
                os.fsync(file.fileno())
            validate_raw(path, artifact.checksum, stage)
        check_cancel()
        # Existing immutable raw may be reused only byte-identically, including the file set.
        if destination.exists():
            if destination.is_symlink() or not destination.is_dir():
                raise AsrError("EXPORT_ARTIFACT")
            expected = {p.name for p in paths}
            if {p.name for p in destination.iterdir()} != expected:
                raise AsrError("EXPORT_ARTIFACT")
            for artifact in document.artifacts:
                validate_raw(
                    destination / Path(artifact.relative_path).name, artifact.checksum, parent
                )
        else:
            os.rename(stage, destination)  # on Windows fails if another writer created it
        with temporary.open("x", encoding="utf-8", newline="") as json_file:
            json_file.write(payload)
            json_file.flush()
            os.fsync(json_file.fileno())
        if temporary.read_text("utf-8") != payload:
            raise AsrError("EXPORT_WRITE")
        check_cancel()
        os.replace(temporary, target)  # final commit; old JSON remains on any earlier failure
        return target
    except OSError:
        raise AsrError("EXPORT_WRITE") from None
    finally:
        temporary.unlink(missing_ok=True)
        if stage.exists():
            for path in stage.iterdir():
                path.unlink()
            stage.rmdir()
        # A failed JSON commit can leave a complete, checksum-verified unreferenced raw bundle.
        # Keep it immutable: another successful export might already reference this job.
