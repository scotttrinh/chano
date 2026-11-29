"""Cookie session sign-in (``GET /login``, ``POST /login``).

Demonstrates Chano's content-type-aware ``Body`` decoding for standard HTML
``application/x-www-form-urlencoded`` forms alongside JSON, plus HTMX 4's
``HX-Redirect`` vs standard ``303 SeeOther`` progressive enhancement.
"""

from __future__ import annotations

from auth import authenticate, session_cookie_header, sign_session
from models import LoginForm, LoginPage

from chano import Depends, Response
from chano.status import OK, SeeOther, Unauthorized
from chano_htmx import Htmx, HxHeaders, get_htmx


async def GET(next: str = "/incidents") -> OK[LoginPage]:
    safe_next = next if next.startswith("/") else "/incidents"
    return OK(LoginPage(next_url=safe_next))


async def POST(
    form: LoginForm,
    hx: Htmx = Depends(get_htmx),
) -> Response | SeeOther | Unauthorized:
    user = authenticate(form.email, form.password)
    if user is None:
        return Unauthorized("Invalid email or password (demo password is 'pulse').")

    token = sign_session(user.email)
    cookie = session_cookie_header(token)
    target = form.next_url if form.next_url.startswith("/") else "/incidents"

    if hx.request:
        headers = HxHeaders().redirect(hx.url(target))
        headers["set-cookie"] = cookie
        return Response(b"", status_code=200, headers=headers)

    return SeeOther(hx.url(target), headers={"set-cookie": cookie})
