"""Validated settings and timing plans for single-voice video narration."""

from typing import Annotated, Self

from pydantic import Field, model_validator

from tool_translate.domain.contracts import Versioned
from tool_translate.domain.models import Segment


class DubbingSettings(Versioned):
    model_path: str = "models/tts/khanh-omnivoice"
    original_gain_db: Annotated[float, Field(ge=-60, le=0)] = -18.0
    vietnamese_gain_db: Annotated[float, Field(ge=-12, le=6)] = 0.0
    maximum_speed: Annotated[float, Field(ge=1, le=1.25)] = 1.25
    num_steps: Annotated[int, Field(ge=8, le=64)] = 32
    seed: Annotated[int, Field(ge=0, le=2147483647)] = 42
    worker_timeout_seconds: Annotated[int, Field(ge=30, le=7200)] = 1800
    reference_audio: str | None = None
    reference_text: str | None = None

    @model_validator(mode="after")
    def reference_pair(self) -> Self:
        if bool(self.reference_audio) != bool(self.reference_text):
            raise ValueError("Reference audio and text must be supplied together")
        return self


def plan_units(segments: list[Segment], duration_ms: int) -> list[dict[str, object]]:
    """Group short adjacent cues without changing their source intervals or IDs."""
    groups: list[list[Segment]] = []
    for segment in segments:
        if not segment.translated_text or not segment.translated_text.strip():
            raise ValueError("Missing Vietnamese translation")
        if groups:
            current = groups[-1]
            span = current[-1].end_ms - current[0].start_ms
            gap = segment.start_ms - current[-1].end_ms
            ends_sentence = (
                (current[-1].translated_text or "").rstrip().endswith((".", "!", "?", "…"))
            )
            if (
                (span < 1500 or not ends_sentence)
                and gap <= (1500 if span < 1500 else 600)
                and segment.end_ms - current[0].start_ms <= 12000
            ):
                current.append(segment)
                continue
        groups.append([segment])
    units: list[dict[str, object]] = []
    for i, group in enumerate(groups):
        next_start = groups[i + 1][0].start_ms if i + 1 < len(groups) else duration_ms
        # At most 500ms of following silence may be used, never the next unit's speech.
        end = min(next_start, group[-1].end_ms + 500, duration_ms)
        start = group[0].start_ms
        if end <= start:
            raise ValueError("Invalid dubbing interval")
        units.append(
            {
                "index": i,
                "source_segment_ids": [s.id for s in group],
                "start_ms": start,
                "end_ms": end,
                "text": " ".join((s.translated_text or "").strip() for s in group),
            }
        )
    if not units:
        raise ValueError("No speech to synthesize")
    return units
