"""One-job ASR use case shared by CLI and future Qt binding."""

import contextlib
import hashlib
import json
import msvcrt
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import NAMESPACE_URL, uuid4, uuid5

from tool_translate.application.media_service import MediaService, verify_source
from tool_translate.domain.asr_snapshot import AsrResources, AsrSnapshot
from tool_translate.domain.models import FileArtifact, Segment
from tool_translate.domain.serialization import parse_document, serialize_document
from tool_translate.infrastructure.asr_adapter import REVISIONS, digest
from tool_translate.infrastructure.asr_protocol import AsrError, decode_event
from tool_translate.infrastructure.media_process import MediaProcessRunner
from tool_translate.infrastructure.runtime import workspace_root

SETTINGS = {
    "window_samples": 480000,
    "sample_rate": 16000,
    "language": "zh",
    "use_itn": True,
    "timing_source": "sensevoice_ctc",
    "adapter_revision": "ctc-cues-v2",
    "output_timestamp": True,
    "cue_policy": {
        "max_characters": 24,
        "max_duration_ms": 6000,
        "gap_ms": 600,
        "preferred_duration_ms": 800,
        "short_review_ms": 700,
    },
}
SETTINGS_HASH = hashlib.sha256(json.dumps(SETTINGS, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class ImmutableAsrResult:
    directory: Path
    payload: str  # canonical immutable source; callers receive fresh validated models

    def document(self) -> AsrSnapshot:
        document = parse_document("asr_snapshot", self.payload)
        assert isinstance(document, AsrSnapshot)
        return document


@contextlib.contextmanager
def single_job(root: Path) -> Iterator[None]:
    lock = root / "work/asr.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+b") as file:
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise AsrError("ASR_BUSY") from None
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def build_snapshot(
    result: dict[str, Any],
    job_id: str,
    revision: int,
    source_hash: str,
    stream: int,
    duration: int,
    video_origin: str = "0",
    audio_offset_ms: int | None = None,
    resources: AsrResources | None = None,
) -> AsrSnapshot:
    if (result["job_id"], result["revision"], result["source_hash"]) != (
        job_id,
        revision,
        source_hash,
    ):
        raise AsrError("ASR_STALE")
    if result["model_revisions"] != REVISIONS:
        raise AsrError("ASR_MODEL")
    artifacts = [
        FileArtifact(
            schema_version=1,
            id=str(uuid5(NAMESPACE_URL, source_hash + SETTINGS_HASH + f["path"] + f["checksum"])),
            input_hash=source_hash,
            relative_path=f["path"],
            checksum=f["checksum"],
            source_segment_id=None,
            input_revision=revision,
            kind="asr_raw",
            audio=None,
        )
        for f in result["rawfiles"]
    ]
    by_path = {a.relative_path: a.id for a in artifacts}
    segments = []
    for i, r in enumerate(result["regions"]):
        segments.append(
            Segment(
                schema_version=1,
                id=str(
                    uuid5(
                        NAMESPACE_URL,
                        f"{source_hash}:{stream}:{SETTINGS_HASH}:{REVISIONS}:{r['start_ms']}:{r['end_ms']}",
                    )
                ),
                revision=revision,
                order=i,
                start_ms=r["start_ms"],
                end_ms=r["end_ms"],
                original_duration_ms=r["end_ms"] - r["start_ms"],
                original_text=r["text"],
                original_text_raw=r["raw_text"],
                translated_text=None,
                translation_origin=None,
                timing_source=r.get("timing_source", "vad_region"),
                **({"alignment": r["alignment"]} if "alignment" in r else {}),
                speaker_id=None,
                voice_id=None,
                voice_revision=None,
                status="succeeded",
                warnings=r["warnings"],
                artifact_refs=[by_path[r["raw_path"]]],
                timing=None,
            )
        )
    cue_metadata: dict[str, Any] = (
        {"subtitle_policy": "ctc-cues-v2", "alignment_resolution_ms": 60}
        if result.get("timing_mode") == "sensevoice_ctc"
        else {}
    )
    return AsrSnapshot(
        schema_version=1,
        **cue_metadata,
        job_id=job_id,
        input_revision=revision,
        source_fingerprint=source_hash,
        audio_stream=stream,
        duration_ms=duration,
        source_video_origin_seconds=video_origin,
        audio_offset_ms=audio_offset_ms,
        normalized_sample_count=result.get("sample_count"),
        normalized_sample_rate=16000,
        timeline_mapping="normalized_sample/16 => source_ms; offsets applied at extraction",
        resources=resources,
        model_revisions=REVISIONS,
        settings_hash=SETTINGS_HASH,
        status="needs_review" if segments else "no_speech",
        warnings=(
            [
                "CTC_TIMING_REVIEW"
                if result.get("timing_mode") == "sensevoice_ctc"
                else "VAD_TIMING_REVIEW"
            ]
            + sorted(
                {
                    w
                    for s in segments
                    for w in s.warnings
                    if w not in {"VAD_REGION_NOT_SENTENCE", "CTC_TIMING_REVIEW"}
                }
            )
            + sorted(set(result.get("warnings", [])))
        )
        if segments
        else ["NO_SPEECH", *result.get("warnings", [])],
        segments=segments,
        artifacts=artifacts,
    )


class AsrService:
    def __init__(self, root: Path | None = None, *, worker_timeout_seconds: float = 360) -> None:
        if not 30 <= worker_timeout_seconds <= 1800:
            raise ValueError("Invalid ASR worker timeout")
        self.root = (root or workspace_root()).resolve()
        self.worker_timeout_seconds = worker_timeout_seconds
        self.media = MediaService()
        self.runner = MediaProcessRunner()

    def run(
        self,
        video: Path,
        output_root: Path,
        *,
        stream: int | None = None,
        revision: int = 0,
        cancel: threading.Event | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
        expected_source_fingerprint: str | None = None,
    ) -> ImmutableAsrResult:
        if type(revision) is not int or revision < 0:
            raise AsrError("ASR_INPUT")
        with single_job(self.root):
            return self._run(
                video, output_root, stream, revision, cancel, progress, expected_source_fingerprint
            )

    def _run(
        self,
        video: Path,
        output_root: Path,
        stream: int | None,
        revision: int,
        cancel: threading.Event | None,
        progress: Callable[[dict[str, Any]], None] | None,
        expected_source_fingerprint: str | None,
    ) -> ImmutableAsrResult:
        if not (self.root / ".venv-asr/Scripts/python.exe").is_file():
            raise AsrError("ASR_ENVIRONMENT")
        source = self.media.probe(video, cancel=cancel)
        if (
            expected_source_fingerprint is not None
            and source.fingerprint != expected_source_fingerprint
        ):
            raise AsrError("ASR_STALE")
        # Provisional: only <=156s source has been measured; 180s admission cap.
        if source.media_info.duration_ms > 180000:
            raise AsrError("ASR_DURATION_LIMIT")
        choices = [s.index for s in source.media_info.audio_streams]
        chosen = stream if stream is not None else (choices[0] if len(choices) == 1 else None)
        if chosen not in choices:
            raise AsrError("ASR_STREAM")
        job_id = str(uuid4())
        output_root = Path(output_root).resolve()
        output_root.mkdir(parents=True, exist_ok=True)
        staging, destination = output_root / (job_id + ".partial"), output_root / job_id
        staging.mkdir()
        private = self.root / "work/asr-private" / job_id
        private.mkdir(parents=True)
        terminal: dict[str, Any] | None = None
        last_done = 0

        def receive(line: bytes) -> None:
            nonlocal terminal, last_done
            event = decode_event(line, job_id, revision, source.fingerprint)
            if terminal is not None or event["done"] < last_done:
                raise AsrError("ASR_PROTOCOL")
            last_done = event["done"]
            if event["event"] in ("result", "error"):
                terminal = event
            if progress:
                progress(event)

        try:
            audio = self.media.extract(source, chosen, private / "media", cancel=cancel)
            request = dict(
                root=str(self.root),
                directory=str(staging),
                audio=str(audio.directory / "audio.wav"),
                audio_checksum=audio.artifact.checksum,
                job_id=job_id,
                revision=revision,
                source_hash=source.fingerprint,
                stream=chosen,
                model_revisions=REVISIONS,
            )
            requestpath = private / "request.json"
            requestpath.write_text(json.dumps(request), encoding="utf-8")
            worker = self.root / "src/tool_translate/infrastructure/asr_worker.py"
            bootstrap = (
                "import sys,runpy;sys.path.insert(0,sys.argv[1]);"
                "sys.argv=sys.argv[2:];runpy.run_path(sys.argv[0],run_name='__main__')"
            )
            process = self.runner.run(
                self.root / ".venv-asr/Scripts/python.exe",
                ["-I", "-c", bootstrap, str(self.root / "src"), str(worker), str(requestpath)],
                timeout=self.worker_timeout_seconds,
                cancel=cancel,
                stdout_limit=256 * 1024,
                on_stdout_line=receive,
            )
            (private / "worker.stderr.txt").write_text(process.stderr, encoding="utf-8")
            if terminal is None:
                raise AsrError("ASR_PROTOCOL")
            if terminal["event"] == "error":
                raise AsrError(terminal["code"])
            resultpath = staging / "worker-result.json"
            if resultpath.stat().st_size > 2 * 1024 * 1024:
                raise AsrError("ASR_PROTOCOL")
            result = json.loads(resultpath.read_text("utf-8"))
            assert audio.artifact.audio is not None
            expected_windows = (audio.artifact.audio.sample_count + 479999) // 480000
            if terminal["total"] != expected_windows or len(result["rawfiles"]) != expected_windows:
                raise AsrError("ASR_PROTOCOL")
            if result["sample_count"] != audio.artifact.audio.sample_count:
                raise AsrError("ASR_INPUT")
            telemetry = json.loads((staging / "telemetry.json").read_text("utf-8"))
            measurements = AsrResources.model_validate(
                {k: telemetry[k] for k in AsrResources.model_fields}
            )
            snapshot = build_snapshot(
                result,
                job_id,
                revision,
                source.fingerprint,
                chosen,
                source.media_info.duration_ms,
                source.video_origin_seconds,
                next(s.offset_ms for s in source.media_info.audio_streams if s.index == chosen),
                measurements,
            )
            if measurements.min_available_ram_bytes < 512 * 1024**2:
                data = snapshot.model_dump(mode="json")
                data["warnings"].append("LOW_RAM_OBSERVED")
                snapshot = AsrSnapshot.model_validate(data)
            coverage = 0
            for index, artifact in enumerate(snapshot.artifacts):
                path = staging / artifact.relative_path
                if (
                    not path.resolve().is_relative_to(staging.resolve())
                    or path.stat().st_size > 2 * 1024 * 1024
                    or digest(path) != artifact.checksum
                ):
                    raise AsrError("ASR_ARTIFACT")
                raw = json.loads(path.read_text("utf-8"))
                expected_end = min(coverage + 480000, audio.artifact.audio.sample_count)
                if (
                    raw["chunk_index"] != index
                    or raw["start_sample"] != coverage
                    or raw["end_sample"] != expected_end
                ):
                    raise AsrError("ASR_COVERAGE")
                coverage = expected_end
            if coverage != audio.artifact.audio.sample_count:
                raise AsrError("ASR_COVERAGE")
            from tool_translate.domain.public_data import require_public
            from tool_translate.infrastructure.secrets import redact

            for artifact in snapshot.artifacts:
                raw_payload = (staging / artifact.relative_path).read_text("utf-8")
                require_public(json.loads(raw_payload))
                if redact(raw_payload) != raw_payload or any(
                    p and p in raw_payload.replace("\\", "/")
                    for p in (self.root.as_posix(), source.path.as_posix())
                ):
                    raise AsrError("ASR_PRIVATE_DATA")
            payload = serialize_document(snapshot)
            # Existing secret-safe boundary also rejects credentials registered in environment.
            from tool_translate.application.config_service import public_document_json

            public_document_json(snapshot)
            for name in ("telemetry.json", "worker-result.json"):
                os.replace(staging / name, private / name)
            with (staging / "result.json").open("w", encoding="utf-8") as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            verify_source(source, cancel)
            if cancel is not None and cancel.is_set():
                raise AsrError("ASR_CANCELLED")
            os.replace(staging, destination)
            return ImmutableAsrResult(destination, payload)
        except BaseException as error:
            (private / "failure.json").write_text(
                json.dumps({"code": getattr(error, "code", "ASR_FAILURE"), "published": False}),
                encoding="utf-8",
            )
            # Only this owned UUID staging directory; never remove arbitrary paths.
            # New jobs namespace raw refs by job ID, so independent saves cannot collide.
            raw_root = staging / "raw"
            owned_raw = raw_root / job_id
            for raw_file in list(raw_root.glob("*.json")) + list(owned_raw.glob("*.json")):
                failedraw = private / "failed-raw"
                failedraw.mkdir(exist_ok=True)
                os.replace(raw_file, failedraw / raw_file.name)
            if owned_raw.exists():
                owned_raw.rmdir()
            if raw_root.exists():
                raw_root.rmdir()
            for name in ("telemetry.json", "worker-result.json", "result.json"):
                (staging / name).unlink(missing_ok=True)
            staging.rmdir()
            raise
