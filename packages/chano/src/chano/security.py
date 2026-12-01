"""Credential schemes and cross-origin protection."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from chano.requests import Request
from chano.status import Forbidden, Unauthorized

# OpenAPI 3.1 requires component names to match this.
_COMPONENT_NAME = re.compile(r"[a-zA-Z0-9._-]+")
_PROTECTED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SAFE_FETCH_SITES = frozenset({"same-origin", "none"})


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


@dataclass(frozen=True)
class CrossOrigin:
    """Stateless cross-origin protection for mutating HTTP requests.

    Rejects cross-site ``POST``, ``PUT``, ``PATCH``, and ``DELETE`` requests
    using ``Sec-Fetch-Site`` with an ``Origin``/``Host`` fallback. Pass
    ``trusted_origins`` to allow specific extra origins, or use
    ``CrossOrigin.allow_all()`` to disable the check for an app or boundary.
    """

    trusted_origins: Sequence[str] = ()
    _allow_all: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.trusted_origins, str):
            raise TypeError(
                "CrossOrigin.trusted_origins must be a sequence of origin "
                "strings, not a single str"
            )
        normalized = tuple(_normalize_origin(o) for o in self.trusted_origins)
        object.__setattr__(self, "trusted_origins", normalized)

    @classmethod
    def allow_all(cls) -> CrossOrigin:
        """Disable cross-origin checks for an app or boundary."""
        return cls(_allow_all=True)

    def _is_trusted(self, origin: str | None) -> bool:
        if origin is None or not self.trusted_origins:
            return False
        return _normalize_origin(origin) in self.trusted_origins

    def check(self, request: Request) -> Forbidden | None:
        """Return ``Forbidden`` if ``request`` violates this policy, else ``None``."""
        if self._allow_all or request.method not in _PROTECTED_METHODS:
            return None

        sec_fetch_site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")

        if sec_fetch_site is not None:
            if sec_fetch_site.strip().lower() in _SAFE_FETCH_SITES:
                return None
            if self._is_trusted(origin):
                return None
            return Forbidden("Cross-origin request forbidden")

        if origin is not None:
            if self._is_trusted(origin):
                return None
            host = request.headers.get("host", "").strip().lower()
            try:
                parsed = urlsplit(origin.strip())
            except ValueError:
                return Forbidden("Cross-origin request forbidden")
            if (
                parsed.scheme
                and parsed.netloc
                and host
                and parsed.netloc.lower() == host
            ):
                return None
            return Forbidden("Cross-origin request forbidden")

        return None


class HTTPBearer:
    """A dependency returning the token from ``Authorization: Bearer <token>``.

    Use it as ``token: str = Depends(bearer)``. A missing or non-bearer
    credential returns ``Unauthorized`` with ``WWW-Authenticate: Bearer``.
    OpenAPI documents it once under ``components.securitySchemes[name]`` and
    lists it in the ``security`` of every operation that depends on it.
    """

    def __init__(self, name: str = "HTTPBearer") -> None:
        if not isinstance(name, str) or not _COMPONENT_NAME.fullmatch(name):
            raise ValueError(
                "HTTPBearer name must be an OpenAPI component name "
                f"(letters, digits, '.', '_' or '-'), got {name!r}"
            )
        self.name = name

    def openapi(self) -> dict[str, Any]:
        return {"type": "http", "scheme": "bearer"}

    def __call__(self, request: Request) -> str | Unauthorized:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return Unauthorized(
                "Not authenticated", headers={"www-authenticate": "Bearer"}
            )
        return token
