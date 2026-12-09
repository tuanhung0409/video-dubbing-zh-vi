"""Version-one persisted contracts. No Qt, inference, API or filesystem access."""

import math
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from tool_translate.domain.configuration import ModelId, TimingPolicy, TranslationConfig
from tool_translate.domain.contracts import Contract as Contract
from tool_translate.domain.contracts import Versioned as Versioned
from tool_translate.domain.subtitle_alignment import CueAlignment, lexical

Id = Annotated[
    str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Nonnegative = Annotated[int, Field(ge=0, le=9_007_199_254_740_991)]
Positive = Annotated[int, Field(gt=0, le=9_007_199_254_740_991)]
Text = Annotated[str, Field(min_length=1)]
FinitePositive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Stage = Literal["extract", "asr", "translation", "tts", "timing", "mix", "preview", "export"]
TaskState = Literal["pending", "running", "succeeded", "failed", "stale", "skipped"]


def relative_path(value: str) -> str:
    # Canonical portable slash paths, never drive/UNC/ADS/traversal/device aliases.
    parts = value.split("/")
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if (
        not value
        or any(c in value for c in '\\:< >"|?*'.replace(" ", ""))
        or any(ord(c) < 32 for c in value)
        or any(
            p in ("", ".", "..") or p.endswith((".", " ")) or p.split(".")[0].upper() in reserved
            for p in parts
        )
    ):
        raise PydanticCustomError("PATH_RELATIVE", "Expected a safe relative slash path")
    return value


RelativePath = Annotated[Text, AfterValidator(relative_path)]


def timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise PydanticCustomError("DATETIME_INVALID", "Expected an ISO 8601 timestamp") from None
    if parsed.tzinfo is None:
        raise PydanticCustomError("DATETIME_INVALID", "Timestamp must include timezone")
    return value


Timestamp = Annotated[Text, AfterValidator(timestamp)]


class AudioMetadata(Contract):
    sample_rate: Positive
    channels: Annotated[int, Field(ge=1, le=2)]
    sample_count: Positive  # frames per channel, not interleaved scalar count
    duration_ms: FinitePositive

    @model_validator(mode="after")
    def consistent(self) -> Self:
        expected = self.sample_count * 1000 / self.sample_rate
        if not math.isclose(self.duration_ms, expected, rel_tol=1e-12, abs_tol=1e-9):
            raise PydanticCustomError("AUDIO_DURATION_MISMATCH", "Duration must match frames/rate")
        return self


class Artifact(Versioned):
    id: Id
    input_hash: Hash
    relative_path: RelativePath
    checksum: Hash
    source_segment_id: Id | None
    input_revision: Nonnegative


class FileArtifact(Artifact):
    kind: Literal["asr_raw", "extracted_audio", "preview"]
    audio: AudioMetadata | None

    @model_validator(mode="after")
    def format(self) -> Self:
        if self.kind == "extracted_audio" and self.audio is None:
            raise PydanticCustomError("AUDIO_METADATA_REQUIRED", "Extracted audio needs metadata")
        return self


class TTSArtifact(Artifact):
    kind: Literal["tts_raw"]
    source_segment_id: Id
    audio: AudioMetadata
    raw_duration_ms: FinitePositive
    model_revision: Text
    generation_settings: dict[str, JsonValue]

    @model_validator(mode="after")
    def duration(self) -> Self:
        if self.raw_duration_ms != self.audio.duration_ms:
            raise PydanticCustomError("RAW_DURATION_MISMATCH", "Raw duration differs from audio")
        return self


class AlignedArtifact(Artifact):
    kind: Literal["aligned_audio"]
    source_segment_id: Id
    source_raw_artifact_id: Id
    slot_start_ms: Nonnegative
    slot_end_ms: Positive
    audio: AudioMetadata

    @model_validator(mode="after")
    def slot(self) -> Self:
        if self.slot_end_ms <= self.slot_start_ms:
            raise PydanticCustomError("INTERVAL_INVALID", "Expected start < end")
        if self.audio.sample_rate != 48000 or self.audio.channels != 1:
            raise PydanticCustomError("ALIGNED_FORMAT", "Aligned audio must be 48 kHz mono")
        expected = self.slot_end_ms * 48 - self.slot_start_ms * 48
        if self.audio.sample_count != expected:
            raise PydanticCustomError(
                "ALIGNED_SAMPLE_COUNT", "Aligned frames must match source slot"
            )
        return self


ArtifactUnion = Annotated[FileArtifact | TTSArtifact | AlignedArtifact, Field(discriminator="kind")]


class TimingResult(Versioned):
    input_hash: Hash
    slot_duration_ms: Positive
    raw_duration_ms: FinitePositive
    required_speed: FinitePositive
    applied_speed: FinitePositive | None
    aligned_duration_ms: FinitePositive | None
    strategy: Literal["padding", "stretch", "silence_and_stretch", "blocked"]
    padding_samples: Nonnegative | None
    quality_status: Literal["GOOD", "CHECK_SHORT", "CHECK_FAST", "BLOCKED_TIMING"]
    warning_codes: list[Text]

    @model_validator(mode="after")
    def speed(self) -> Self:
        blocked = self.strategy == "blocked"
        if blocked != (self.quality_status == "BLOCKED_TIMING"):
            raise PydanticCustomError("TIMING_RESULT_STATE", "Blocked strategy/status must agree")
        values = (self.applied_speed, self.aligned_duration_ms, self.padding_samples)
        if blocked and any(value is not None for value in values):
            raise PydanticCustomError("TIMING_RESULT_STATE", "Blocked timing has no applied output")
        if not blocked and any(value is None for value in values):
            raise PydanticCustomError(
                "TIMING_RESULT_STATE", "Finished timing requires measured output"
            )
        expected = self.raw_duration_ms / self.slot_duration_ms
        if not math.isclose(self.required_speed, expected, rel_tol=1e-12, abs_tol=1e-12):
            raise PydanticCustomError("REQUIRED_SPEED_MISMATCH", "Required speed must be raw/slot")
        if (
            self.aligned_duration_ms is not None
            and self.aligned_duration_ms > self.slot_duration_ms
        ):
            raise PydanticCustomError("ALIGNED_OVERFLOW", "Aligned duration exceeds source slot")
        return self


class Segment(Versioned):
    id: Id
    revision: Nonnegative
    order: Nonnegative
    start_ms: Nonnegative
    end_ms: Positive
    original_duration_ms: Positive
    original_text: str | None
    original_text_raw: str | None
    translated_text: str | None
    translation_origin: Literal["ai", "manual"] | None
    timing_source: Literal["vad_region", "manual_verified", "sensevoice_ctc"]
    alignment: CueAlignment | None = None
    speaker_id: Id | None
    voice_id: Text | None
    voice_revision: Text | None
    status: TaskState
    warnings: list[Text]
    artifact_refs: list[Id]
    timing: TimingResult | None

    @model_validator(mode="after")
    def interval(self) -> Self:
        if self.timing_source == "sensevoice_ctc":
            evidence = self.alignment
            units = [u for u in evidence.units if lexical(u.text)] if evidence else []
            if (
                not units
                or evidence is None
                or units[0].start_ms != self.start_ms
                or units[-1].end_ms != self.end_ms
                or "".join(u.text for u in evidence.units).strip() != self.original_text
                or self.end_ms - self.start_ms > 6000
            ):
                raise PydanticCustomError("ALIGNMENT_CUE", "Cue must match timed lexical units")
        elif self.alignment is not None:
            raise PydanticCustomError("ALIGNMENT_CUE", "Unexpected alignment evidence")
        if self.end_ms <= self.start_ms:
            raise PydanticCustomError("INTERVAL_INVALID", "Expected start < end")
        if self.original_duration_ms != self.end_ms - self.start_ms:
            raise PydanticCustomError("DURATION_MISMATCH", "Duration must be end_ms - start_ms")
        if (self.translated_text is None) != (self.translation_origin is None):
            raise PydanticCustomError(
                "TRANSLATION_NULLABILITY", "Text and origin must be null together"
            )
        if (self.voice_id is None) != (self.voice_revision is None):
            raise PydanticCustomError(
                "VOICE_NULLABILITY", "Voice id and revision must be null together"
            )
        if len(self.artifact_refs) != len(set(self.artifact_refs)):
            raise PydanticCustomError("DUPLICATE_ID", "Duplicate artifact reference")
        if self.timing is not None and self.timing.slot_duration_ms != self.original_duration_ms:
            raise PydanticCustomError("TIMING_SLOT_MISMATCH", "Timing slot differs from segment")
        return self


class AudioStream(Contract):
    index: Nonnegative
    sample_rate: Positive | None
    channels: Positive | None
    codec: Text | None
    offset_ms: int | None  # signed source PTS offset, not a segment timestamp


class MediaInfo(Contract):
    duration_ms: Positive
    fps: FinitePositive | None
    width: Positive | None
    height: Positive | None
    codec: Text | None
    audio_streams: list[AudioStream]

    @model_validator(mode="after")
    def streams(self) -> Self:
        indexes = [s.index for s in self.audio_streams]
        if len(indexes) != len(set(indexes)):
            raise PydanticCustomError("DUPLICATE_ID", "Duplicate audio stream index")
        return self


class ProjectSettings(Contract):
    @field_validator("preserve_original_timing", mode="before")
    @classmethod
    def preserve(cls, value: object) -> object:
        if value is not True:
            raise PydanticCustomError("PRESERVE_REQUIRED", "MVP requires preserve timing true")
        return value

    @field_validator("translation_model")
    @classmethod
    def model_id(cls, value: str | None) -> str | None:
        return TranslationConfig.model_not_credential(value)

    provider: Literal["gemini", "openrouter"]
    translation_model: ModelId | None
    timeout_seconds: Annotated[int, Field(ge=1, le=600)] = 60
    concurrency: Annotated[int, Field(ge=1, le=4)] = 1
    timing_policy: TimingPolicy = Field(default_factory=TimingPolicy)
    preserve_original_timing: Literal[True]
    auto_speed_match: bool
    generate_subtitles: bool
    split_long_sentences: bool


class Project(Versioned):
    project_id: Id
    revision: Nonnegative
    created_at: Timestamp
    updated_at: Timestamp
    source_path: Text  # original video may be an external absolute path
    source_fingerprint: Hash
    media_info: MediaInfo
    selected_audio_stream: Nonnegative | None
    settings: ProjectSettings
    segments: list[Segment]
    artifacts: list[ArtifactUnion]
    latest_job_id: Id | None

    @model_validator(mode="after")
    def references(self) -> Self:
        if datetime.fromisoformat(self.updated_at.replace("Z", "+00:00")) < datetime.fromisoformat(
            self.created_at.replace("Z", "+00:00")
        ):
            raise PydanticCustomError("DATETIME_ORDER", "updated_at precedes created_at")
        if self.selected_audio_stream is not None and self.selected_audio_stream not in {
            s.index for s in self.media_info.audio_streams
        }:
            raise PydanticCustomError("STREAM_REFERENCE", "Selected audio stream does not exist")
        all_ids = [self.project_id, *(s.id for s in self.segments), *(a.id for a in self.artifacts)]
        if len(all_ids) != len(set(all_ids)):
            raise PydanticCustomError("DUPLICATE_ID", "Duplicate object id")
        orders = [s.order for s in self.segments]
        if len(orders) != len(set(orders)):
            raise PydanticCustomError("DUPLICATE_ORDER", "Duplicate segment order")
        ordered = sorted(self.segments, key=lambda s: s.start_ms)
        for i, segment in enumerate(ordered):
            if segment.end_ms > self.media_info.duration_ms:
                raise PydanticCustomError(
                    "INTERVAL_OUT_OF_BOUNDS", "Segment exceeds video timeline"
                )
            if i and segment.start_ms < ordered[i - 1].end_ms:
                raise PydanticCustomError(
                    "INTERVAL_OVERLAP", "Overlapping source intervals need review"
                )
        by_id = {a.id: a for a in self.artifacts}
        segments = {s.id: s for s in self.segments}
        for segment in self.segments:
            for ref in segment.artifact_refs:
                if ref not in by_id:
                    raise PydanticCustomError(
                        "ARTIFACT_REFERENCE", "Artifact reference does not exist"
                    )
                owner = by_id[ref].source_segment_id
                if owner is not None and owner != segment.id:
                    raise PydanticCustomError(
                        "ARTIFACT_OWNER", "Artifact belongs to another segment"
                    )
        for artifact in self.artifacts:
            if (
                artifact.source_segment_id is not None
                and artifact.source_segment_id not in segments
            ):
                raise PydanticCustomError("ARTIFACT_OWNER", "Source segment does not exist")
            if isinstance(artifact, AlignedArtifact):
                raw = by_id.get(artifact.source_raw_artifact_id)
                if (
                    not isinstance(raw, TTSArtifact)
                    or raw.source_segment_id != artifact.source_segment_id
                ):
                    raise PydanticCustomError(
                        "RAW_ARTIFACT_REFERENCE", "Aligned artifact needs its raw TTS"
                    )
                segment = segments[artifact.source_segment_id]
                if (artifact.slot_start_ms, artifact.slot_end_ms) != (
                    segment.start_ms,
                    segment.end_ms,
                ):
                    raise PydanticCustomError("TIMING_SLOT_MISMATCH", "Aligned source slot differs")
        return self


class ErrorInfo(Contract):
    code: Text
    stage: Stage
    segment_id: Id | None
    retryable: bool
    safe_message: Text
    technical_detail: str | None  # caller must redact; never echo arbitrary input in error wrappers


class Job(Versioned):
    id: Id
    project_id: Id
    input_revision: Nonnegative
    state: Literal[
        "queued", "running", "completed", "needs_review", "failed", "cancelled", "interrupted"
    ]
    active_stage: Stage | None
    completed_stage_checkpoints: dict[Stage, RelativePath]
    segment_task_states: dict[Id, TaskState]
    attempts: Nonnegative
    progress: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    cancellation_requested: bool
    error: ErrorInfo | None
    # Additive v1 fields: legacy nonterminal jobs may omit them; completion requires a plan.
    stage_task_states: dict[Stage, TaskState] = Field(default_factory=dict)
    required_stages: list[Stage] = Field(default_factory=list)
    warnings: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def lifecycle(self) -> Self:
        if len(self.required_stages) != len(set(self.required_stages)):
            raise PydanticCustomError("DUPLICATE_STAGE", "Duplicate required stage")
        if any(stage not in self.stage_task_states for stage in self.required_stages):
            raise PydanticCustomError("JOB_STAGE_PLAN", "Required stage is missing from plan")
        if self.state != "running" and self.active_stage is not None:
            raise PydanticCustomError("JOB_ACTIVE_STAGE", "Only running jobs have an active stage")
        if self.state == "failed" and self.error is None:
            raise PydanticCustomError("JOB_ERROR_REQUIRED", "Failed job requires an error")
        if self.state == "completed":
            bad_states = {"pending", "running", "failed", "stale"}
            if (
                not self.required_stages
                or not self.segment_task_states
                or any(self.stage_task_states[s] != "succeeded" for s in self.required_stages)
                or any(s in bad_states for s in self.stage_task_states.values())
                or any(s in bad_states for s in self.segment_task_states.values())
                or self.progress != 1.0
                or self.warnings
                or self.error is not None
                or self.cancellation_requested
            ):
                raise PydanticCustomError("JOB_NOT_READY", "Job is not ready for completion")
        return self


class ExportFile(Contract):
    relative_path: RelativePath
    checksum: Hash


class ExportManifest(Versioned):
    export_id: Id
    source_project_revision: Nonnegative
    settings_hash: Hash
    exported_files: list[ExportFile]
    omitted_files: list[RelativePath]
    duration_ms: Positive
    created_at: Timestamp

    @model_validator(mode="after")
    def files(self) -> Self:
        exported = [f.relative_path for f in self.exported_files]
        all_paths = exported + self.omitted_files
        if len(all_paths) != len(set(p.casefold() for p in all_paths)):
            raise PydanticCustomError("DUPLICATE_PATH", "Export paths collide or are also omitted")
        return self
