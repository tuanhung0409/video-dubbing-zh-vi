"""Translation snapshots preserve the immutable ASR source and timeline."""

from typing import Literal, Self

from pydantic import model_validator

from tool_translate.domain.asr_snapshot import AsrSnapshot
from tool_translate.domain.contracts import Versioned
from tool_translate.domain.models import Segment


class TranslationSnapshot(Versioned):
    kind: Literal["translation_zh_vi"] = "translation_zh_vi"
    provider: Literal["9router"] = "9router"
    model: str
    prompt_revision: Literal["zh-vi-v1"] = "zh-vi-v1"
    status: Literal["needs_review"] = "needs_review"
    source_asr: AsrSnapshot
    segments: list[Segment]

    @model_validator(mode="after")
    def preserves_source(self) -> Self:
        if not self.segments or len(self.segments) != len(self.source_asr.segments):
            raise ValueError("Translation coverage mismatch")
        for source, translated in zip(self.source_asr.segments, self.segments, strict=True):
            if not translated.translated_text or not translated.translated_text.strip():
                raise ValueError("Empty translation")
            if translated.translation_origin != "ai":
                raise ValueError("Invalid translation origin")
            left = source.model_dump(exclude={"translated_text", "translation_origin"})
            right = translated.model_dump(exclude={"translated_text", "translation_origin"})
            if left != right:
                raise ValueError("Translation changed ASR source")
        return self
