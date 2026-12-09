"""Portable CTC evidence. Times are source-video integer milliseconds."""

from typing import Annotated, Self

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from tool_translate.domain.contracts import Contract

Nonnegative = Annotated[int, Field(ge=0)]
Positive = Annotated[int, Field(gt=0)]


def lexical(text: str) -> bool:
    return any(c.isalnum() for c in text)


class AlignedUnit(Contract):
    text: str
    start_ms: Nonnegative
    end_ms: Nonnegative
    raw_index: Nonnegative

    @model_validator(mode="after")
    def valid(self) -> Self:
        if not self.text or self.end_ms < self.start_ms:
            raise PydanticCustomError("ALIGNMENT_UNIT", "Invalid alignment unit")
        if lexical(self.text) and self.end_ms == self.start_ms:
            raise PydanticCustomError("ALIGNMENT_UNIT", "Zero duration lexical unit")
        return self


class CueAlignment(Contract):
    vad_start_ms: Nonnegative
    vad_end_ms: Positive
    token_start_index: Nonnegative
    token_end_index: Positive
    units: list[AlignedUnit] = Field(min_length=1)

    @model_validator(mode="after")
    def valid(self) -> Self:
        previous = self.vad_start_ms
        for i, unit in enumerate(self.units):
            if (
                unit.raw_index != self.token_start_index + i
                or unit.start_ms < previous
                or unit.end_ms > self.vad_end_ms
            ):
                raise PydanticCustomError("ALIGNMENT_UNIT", "Invalid token order/bounds")
            previous = unit.end_ms
        if self.token_end_index != self.token_start_index + len(self.units):
            raise PydanticCustomError("ALIGNMENT_UNIT", "Invalid token coverage")
        return self
