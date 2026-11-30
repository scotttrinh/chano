"""Cookie session sign-in (``GET /login``, ``POST /login``).

Demonstrates Chano's content-type-aware ``Body`` decoding for standard HTML
``application/x-www-form-urlencoded`` forms alongside JSON, with stacked
``@represent_html`` and ``@represent_json`` representations keeping handlers
free of presentation logic.
"""

from __future__ import annotations

from auth import authenticate, session_cookie_header, sign_session
from models import LoginForm, LoginPage, LoginResult
from ui.components import login_page_view, login_success_view

from chano import represent_html, represent_json
from chano.status import OK, Unauthorized


@represent_html(login_page_view)
@represent_json
async def GET(next: str = "/incidents") -> OK[LoginPage]:
    safe_next = next if next.startswith("/") else "/incidents"
    return OK(LoginPage(next_url=safe_next))


@represent_html(login_success_view)
@represent_json
async def POST(form: LoginForm) -> OK[LoginResult] | Unauthorized:
    user = authenticate(form.email, form.password)
    if user is None:
        return Unauthorized("Invalid email or password (demo password is 'pulse').")

    token = sign_session(user.email)
    cookie = session_cookie_header(token)
    target = form.next_url if form.next_url.startswith("/") else "/incidents"
    return OK(
        LoginResult(user=user, next_url=target),
        headers={"set-cookie": cookie},
    )
