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
from typing import Annotated
from urllib.parse import quote

from models import User

from chano import Cookie, Request, Response
from chano.status import SeeOther, Unauthorized
from chano_htmx import HxHeaders, get_htmx

SESSION_COOKIE = "pulse_session"
_SECRET = os.environ.get("PULSE_SESSION_SECRET", "dev-only-pulse-secret").encode()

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
    sig = hmac.new(_SECRET, email.encode(), hashlib.sha256).hexdigest()[:24]
    return f"{email}|{sig}"


def verify_session(token: str | None) -> User | None:
    if not token or "|" not in token:
        return None
    email, sig = token.rsplit("|", 1)
    expected = hmac.new(_SECRET, email.encode(), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected):
        return None
    return DEMO_USERS.get(email)


def session_cookie_header(token: str, *, clear: bool = False) -> str:
    if clear:
        return f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    return f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400"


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
    """Boundary guard for ``app/(console)/`` routes."""
    token = request.cookies.get(SESSION_COOKIE)
    if verify_session(token) is not None:
        return None

    hx = get_htmx(request)
    next_param = quote(request.path, safe="/")
    login_url = hx.url(f"/login?next={next_param}")

    if hx.request:
        return Response(b"", status_code=200, headers=HxHeaders().redirect(login_url))

    if (
        request.representation is not None
        and request.representation.media_type == "text/html"
    ):
        return SeeOther(login_url)

    return Unauthorized("Authentication required")
