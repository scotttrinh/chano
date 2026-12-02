"""Signed cookie session auth + HTMX-aware auth guard.

Demonstrates how a single ``Boundary`` guard can cleanly handle three distinct
client types:
- HTMX requests (``HX-Request: true``) -> ``200`` with ``HX-Redirect: /login``
- Browser navigations (``Accept: text/html``) -> ``303 SeeOther("/login")``
- JSON API clients -> ``401 Unauthorized``
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Annotated
from urllib.parse import quote

from models import User

from chano import Cookie, Request, Response
from chano.status import SeeOther, Unauthorized
from chano_htmx import HxHeaders, get_htmx

SESSION_COOKIE = "pulse_session"
PRIVATE_CACHE = "private, no-store"
_SESSION_TTL = 86400
_DEPLOYED = os.environ.get("VERCEL_ENV") in {"preview", "production"}
_configured_secret = os.environ.get("PULSE_SESSION_SECRET")
if not _configured_secret and _DEPLOYED:
    raise RuntimeError("Set PULSE_SESSION_SECRET before deploying Pulse")
_SECRET = _configured_secret.encode() if _configured_secret else secrets.token_bytes(32)

# Demo users (password for all demo accounts is "pulse").
DEMO_USERS: dict[str, User] = {
    "maya@pulse.dev": User(
        id="usr-maya", email="maya@pulse.dev", name="Maya Lin", role="commander"
    ),
    "alex@pulse.dev": User(
        id="usr-alex", email="alex@pulse.dev", name="Alex Rivera", role="responder"
    ),
    "sam@pulse.dev": User(
        id="usr-sam", email="sam@pulse.dev", name="Sam Patel", role="responder"
    ),
}


def sign_session(email: str) -> str:
    payload = f"{email}|{int(time.time()) + _SESSION_TTL}"
    sig = hmac.new(_SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def verify_session(token: str | None) -> User | None:
    if not token or not token.isascii():
        return None
    payload, _, sig = token.rpartition("|")
    expected = hmac.new(_SECRET, payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    email, _, expires = payload.rpartition("|")
    if not expires.isdecimal() or int(expires) <= time.time():
        return None
    return DEMO_USERS.get(email)


def session_cookie_header(request: Request, token: str, *, clear: bool = False) -> str:
    max_age = 0 if clear else _SESSION_TTL
    secure = request.scope.get("scheme") == "https" or _DEPLOYED
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        + ("; Secure" if secure else "")
    )


def authenticate(email: str, password: str) -> User | None:
    user = DEMO_USERS.get(email.strip().lower())
    if user is None or password != "pulse":
        return None
    return user


def current_user(
    pulse_session: Annotated[str | None, Cookie()] = None,
) -> User | Unauthorized:
    user = verify_session(pulse_session)
    if user is None:
        return Unauthorized("Sign in required")
    return user


def require_console_auth(request: Request) -> Response | SeeOther | Unauthorized | None:
    """Boundary guard for ``app/_console/`` routes."""
    token = request.cookies.get(SESSION_COOKIE)
    if verify_session(token) is not None:
        return None

    hx = get_htmx(request)
    next_param = quote(request.scope["path"], safe="/")
    login_url = hx.url(f"/login?next={next_param}")

    headers = {"cache-control": PRIVATE_CACHE}
    if hx.request:
        headers.update(HxHeaders().redirect(login_url))
        return Response(b"", status_code=200, headers=headers)

    if (
        request.representation is not None
        and request.representation.media_type == "text/html"
    ):
        return SeeOther(login_url, headers=headers)

    return Unauthorized("Authentication required", headers=headers)
