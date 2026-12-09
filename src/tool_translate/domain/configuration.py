"""Public configuration contracts. Credentials are deliberately absent."""

import re
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from tool_translate.domain.contracts import Contract, Versioned


class TimingPolicy(Contract):
    padding_below: Annotated[float, Field(gt=0, le=1)] = 0.85
    stretch_until: Annotated[float, Field(ge=1, le=1.25)] = 1.15
    maximum_speed: Annotated[float, Field(ge=1, le=1.25)] = 1.25
    shortening_rounds: Annotated[int, Field(ge=0, le=2)] = 2

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if not self.padding_below <= self.stretch_until <= self.maximum_speed:
            raise PydanticCustomError("CONFIG_TIMING_ORDER", "Timing thresholds must be ordered")
        return self


ModelId = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9._:/-]+$")]


class TranslationConfig(Contract):
    provider: Literal["gemini", "openrouter"] = "gemini"
    translation_model: ModelId | None = None
    timeout_seconds: Annotated[int, Field(ge=1, le=600)] = 60
    concurrency: Annotated[int, Field(ge=1, le=4)] = 1

    @field_validator("translation_model")
    @classmethod
    def model_not_credential(cls, value: str | None) -> str | None:
        if value and re.search(r"(?:AIza|sk-or-|sk-)[A-Za-z0-9_-]{10,}", value):
            raise PydanticCustomError("CONFIG_SECRET_FORBIDDEN", "Credential is not a model id")
        return value


class AppConfig(Versioned):
    translation: TranslationConfig = Field(default_factory=TranslationConfig)
    timing_policy: TimingPolicy = Field(default_factory=TimingPolicy)
    # Scheduler must implement this constraint in T029; this is not a resource benchmark.
    heavy_worker_concurrency: Literal[1] = 1

    @field_validator("heavy_worker_concurrency", mode="before")
    @classmethod
    def single_worker(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise PydanticCustomError("CONFIG_WORKER_LIMIT", "Only one heavy worker is permitted")
        return value
