"""Reject credential-shaped fields in persisted public documents."""

import re
from typing import Any

from pydantic_core import PydanticCustomError

SECRET_FIELDS = {
    "apikey",
    "geminiapikey",
    "openrouterapikey",
    "authorization",
    "accesstoken",
    "refreshtoken",
    "password",
    "secret",
    "credential",
    "credentials",
}


def require_public(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z]", "", str(key).lower())
            if normalized in SECRET_FIELDS:
                raise PydanticCustomError(
                    "CONFIG_SECRET_FORBIDDEN", "Credentials are not public data"
                )
            require_public(item)
    elif isinstance(value, list):
        for item in value:
            require_public(item)
    elif isinstance(value, str) and re.search(r"(?:AIza|sk-or-|sk-)[A-Za-z0-9_-]{10,}", value):
        raise PydanticCustomError("CONFIG_SECRET_FORBIDDEN", "Credentials are not public data")
