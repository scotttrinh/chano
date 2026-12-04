from __future__ import annotations

from typing import Any

import msgspec

from chano._errors import UserError as UserError
from chano.status import UnprocessableContent


class ClientDisconnect(Exception):
    """Raised when the client disconnects while reading the request body."""


class ValidationErrorDetail(msgspec.Struct):
    """Payload of a ``RequestValidationError``: one ``{"loc", "msg"}`` per problem."""

    detail: list[dict[str, Any]]


# An ``Outcome`` class's own docstring is its OpenAPI response description, so
# this one stays the short phrase documented for every operation's ``422``.
# The failure is raised when request inputs fail validation; ``errors`` holds
# one ``{"loc": [...], "msg": "..."}`` per problem, also sent as ``detail``.
class RequestValidationError(UnprocessableContent[ValidationErrorDetail]):
    """Validation Error"""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        self.errors = errors
        super().__init__(ValidationErrorDetail(detail=errors))
