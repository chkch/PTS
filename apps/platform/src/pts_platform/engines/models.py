"""Bounded, public-fixture-only engine configuration."""

import re
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

from pts_platform.http_spec.models import canonical, strict_json

Engine = Literal["k6", "locust"]
RESERVED = {22, 8000, 8001, 8080, 8081, 8082, 8083, 8085, 9222, 31460, 50002}


class SmokeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    engine: Engine
    url: Annotated[StrictStr, Field(max_length=512)]
    iterations: Annotated[StrictInt, Field(ge=1, le=20)] = 3
    method: Literal["GET", "POST"] = "GET"
    body_json: StrictStr | None = None
    interval_ms: Annotated[StrictInt, Field(ge=100, le=1000)] = 100

    @field_validator("url")
    @classmethod
    def fixture_only(cls, value):
        try:
            url = urlsplit(value)
            params = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
            values = dict(params)
            valid = (
                url.scheme == "http"
                and url.hostname == "127.0.0.1"
                and url.port is not None
                and 1024 <= url.port <= 65535
                and url.netloc == f"127.0.0.1:{url.port}"
                and url.port not in RESERVED
                and url.path in {"/v1/echo", "/v1/fail", "/v1/slow"}
                and not url.fragment
                and len(params) == len(values)
                and set(values) <= {"namespace", "delay_ms"}
                and re.fullmatch("[a-z0-9-]{1,64}", values.get("namespace", "")) is not None
                and not any(c.isspace() for c in value)
                and "#" not in value
            )
            if "delay_ms" in values:
                valid = (
                    valid
                    and url.path == "/v1/slow"
                    and values["delay_ms"].isdigit()
                    and 1 <= int(values["delay_ms"]) <= 2000
                )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("SMOKE_TARGET_NOT_ALLOWED")
        return value

    @classmethod
    def describes(cls, url: str) -> bool:
        """Whether `url` is a loopback fixture target under the rules above.

        The smoke fixture itself is plaintext. A load or chain run may name the same
        fixture over TLS, which differs in the scheme alone, so https is read as http here.
        """
        if url.startswith("https://"):
            url = "http://" + url[8:]
        try:
            cls(engine="k6", url=url)
        except ValidationError:
            return False
        return True

    @field_validator("body_json")
    @classmethod
    def public_body(cls, value):
        if value is not None:
            value = canonical(strict_json(value))
            if len(value.encode()) > 4096:
                raise ValueError("SMOKE_BODY_TOO_LARGE")
        return value
