"""Shared strict, versioned contract base without Qt/GPU dependencies."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator
from pydantic_core import PydanticCustomError


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)


class Versioned(Contract):
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def supported_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise PydanticCustomError(
                "SCHEMA_VERSION", "Only integer schema version 1 is supported"
            )
        return value
