"""Sign-out endpoint (``POST /logout``)."""

from __future__ import annotations

from auth import session_cookie_header
from models import LogoutResult

from chano import represent_html, represent_json
from chano.status import OK

from .views import logout_success_view


@represent_html(logout_success_view)
@represent_json
async def POST() -> OK[LogoutResult]:
    cookie = session_cookie_header("", clear=True)
    return OK(
        LogoutResult(redirect_to="/login"),
        headers={"set-cookie": cookie},
    )
