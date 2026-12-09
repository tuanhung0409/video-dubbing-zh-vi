"""Versioned ASR bundle; intervals and acoustic units use the source timeline."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from tool_translate.domain.models import (
    Contract,
    FileArtifact,
    Hash,
    Id,
    Nonnegative,
    Positive,
    Segment,
    Versioned,
)


class AsrResources(Contract):
    rss_bytes: Positive
    min_available_ram_bytes: Nonnegative
    elapsed_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    load_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    inference_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    peak_cuda_allocated_bytes: Nonnegative
    peak_cuda_reserved_bytes: Nonnegative


class AsrSnapshot(Versioned):
    job_id: Id
    input_revision: Nonnegative
    source_fingerprint: Hash
    audio_stream: Nonnegative
    duration_ms: Positive
    # Additive v1 metadata: early snapshots retain their original payload on round-trip.
    source_video_origin_seconds: str = "0"
    audio_offset_ms: int | None = None
    normalized_sample_count: Positive | None = None
    normalized_sample_rate: Literal[16000] = 16000
    timeline_mapping: Literal[
        "normalized_sample/16 => source_ms; offsets applied at extraction"
    ] = "normalized_sample/16 => source_ms; offsets applied at extraction"
    subtitle_policy: Literal["ctc-cues-v2"] | None = None
    alignment_resolution_ms: Literal[60] | None = None
    model_revisions: dict[str, str]
    settings_hash: Hash
    status: Literal["needs_review", "no_speech"]
    resources: AsrResources | None = None
    warnings: list[str]
    segments: list[Segment]
    artifacts: list[FileArtifact]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        def fail(code: str) -> None:
            raise PydanticCustomError(code, "Invalid ASR snapshot invariant")

        import re

        if not re.fullmatch(r"-?\d+(?:\.\d+)?", self.source_video_origin_seconds):
            fail("ASR_SOURCE_ORIGIN")
        if (
            self.normalized_sample_count is not None
            and (self.normalized_sample_count + 15) // 16 != self.duration_ms
        ):
            fail("ASR_SAMPLE_DURATION")
        if (
            self.resources is not None
            and self.resources.peak_cuda_reserved_bytes < self.resources.peak_cuda_allocated_bytes
        ):
            fail("ASR_RESOURCE_METADATA")
        if set(self.model_revisions) != {"vad", "sensevoice"} or any(
            len(v) != 40 or any(c not in "0123456789abcdef" for c in v)
            for v in self.model_revisions.values()
        ):
            fail("MODEL_REVISION")
        if not self.warnings or (not self.segments) != (self.status == "no_speech"):
            fail("ASR_READINESS")
        ids = [self.job_id, *(s.id for s in self.segments), *(a.id for a in self.artifacts)]
        if len(ids) != len(set(ids)):
            fail("DUPLICATE_ID")
        paths = [a.relative_path.casefold() for a in self.artifacts]
        if len(paths) != len(set(paths)):
            fail("DUPLICATE_PATH")
        refs = {a.id for a in self.artifacts}
        previous = 0
        for i, s in enumerate(self.segments):
            if self.subtitle_policy is not None and s.timing_source != "sensevoice_ctc":
                fail("ALIGNMENT_CUE")
            if s.order != i or s.start_ms < previous or s.end_ms > self.duration_ms:
                fail("ASR_INTERVAL")
            if s.status != "succeeded" or s.original_text is None or s.original_text_raw is None:
                fail("ASR_NOT_READY")
            if s.revision != self.input_revision or s.timing_source not in {
                "vad_region",
                "sensevoice_ctc",
            }:
                fail("ASR_REVISION")
            if not s.artifact_refs or not set(s.artifact_refs) <= refs:
                fail("ARTIFACT_REFERENCE")
            if s.translated_text is not None or s.voice_id is not None or s.timing is not None:
                fail("ASR_STAGE_ONLY")
            previous = s.end_ms
        if (self.subtitle_policy is None) != (self.alignment_resolution_ms is None):
            fail("ALIGNMENT_CUE")
        if not self.artifacts:
            fail("ARTIFACT_REFERENCE")
        for a in self.artifacts:
            if (
                a.audio is not None
                or a.kind != "asr_raw"
                or a.input_hash != self.source_fingerprint
                or a.input_revision != self.input_revision
                or a.source_segment_id is not None
            ):
                fail("ARTIFACT_METADATA")
        return self
