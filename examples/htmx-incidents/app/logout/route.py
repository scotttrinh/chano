"""Sign-out endpoint (``POST /logout``)."""

from __future__ import annotations

from auth import session_cookie_header

from chano import Depends, Response
from chano.status import SeeOther
from chano_htmx import Htmx, HxHeaders, get_htmx


async def POST(hx: Htmx = Depends(get_htmx)) -> Response | SeeOther:
    cookie = session_cookie_header("", clear=True)
    login_url = hx.url("/login")
    if hx.request:
        headers = HxHeaders().redirect(login_url)
        headers["set-cookie"] = cookie
        return Response(b"", status_code=200, headers=headers)
    return SeeOther(login_url, headers={"set-cookie": cookie})
