"""Cookie session sign-in (``GET /login``, ``POST /login``).

Demonstrates Chano's content-type-aware ``Body`` decoding for standard HTML
``application/x-www-form-urlencoded`` forms alongside JSON, with stacked
``@represent_html`` and ``@represent_json`` representations keeping handlers
free of presentation logic.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from auth import authenticate, session_cookie_header, sign_session
from models import LoginForm, LoginPage, LoginResult

from chano import Request, represent_html, represent_json
from chano.status import OK, Unauthorized

from .views import login_page_view, login_success_view


def _console_destination(path: str) -> str:
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or any(ord(char) < 32 or ord(char) == 127 for char in path)
    ):
        return "/incidents"
    parts = urlsplit(path)
    return path if not parts.scheme and not parts.netloc else "/incidents"


@represent_html(login_page_view)
@represent_json
async def GET(next: str = "/incidents") -> OK[LoginPage]:
    return OK(LoginPage(next_url=_console_destination(next)))


@represent_html(login_success_view)
@represent_json
async def POST(form: LoginForm, request: Request) -> OK[LoginResult] | Unauthorized:
    user = authenticate(form.email, form.password)
    if user is None:
        return Unauthorized("Invalid email or password (demo password is 'pulse').")

    token = sign_session(user.email)
    cookie = session_cookie_header(request, token)
    return OK(
        LoginResult(user=user, next_url=_console_destination(form.next_url)),
        headers={"set-cookie": cookie},
    )
