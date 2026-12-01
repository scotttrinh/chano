import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from chano import (
    Boundary,
    Chano,
    Depends,
    Failure,
    Rendered,
    create_app,
    represent_html,
    represent_json,
)
from chano.exceptions import RequestValidationError
from chano.requests import Request
from chano.status import OK, NotFound, Unauthorized
from chano_htmx import HxHeaders, html_error_recover, layout


@dataclass(frozen=True)
class PageMeta:
    title: str


class SafeHtml:
    def __init__(self, raw: str) -> None:
        self._raw = raw

    def __html__(self) -> str:
        return self._raw


# @lat: [[tests#Chano HTMX#HTML error recovery and JSON passthrough]]
def test_html_error_recover_renders_html_and_reraises_for_json():
    def error_view(failure: Failure[Any]) -> Rendered[PageMeta]:
        return Rendered(
            SafeHtml(f"<p class='err'>{failure.status_code}</p>"),
            meta=PageMeta(title=f"Error {failure.status_code}"),
            headers=HxHeaders().retarget("#errors"),
        )

    recover = html_error_recover(error_view, validation_status=400)
    assert getattr(recover, "__chano_error_view__", None) is error_view

    boundary = Boundary(
        recover=(recover,),
        layouts=(
            layout(
                lambda body, meta: f"<html><title>{meta.title}</title>{body}</html>"
            ),
        ),
    )

    @represent_html(lambda d: Rendered(f"<p>{d['n']}</p>", meta=PageMeta(title="OK")))
    @represent_json
    async def item(n: int) -> OK[dict[str, int]] | NotFound | Unauthorized:
        if n == 0:
            return NotFound("missing", headers={"X-Reason": "gone"})
        if n < 0:
            return Unauthorized("nope", headers={"WWW-Authenticate": "Bearer"})
        return OK({"n": n})

    app = Chano()
    app.add_route("/items", item, ["GET"], boundaries=[boundary])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            # HTML representation -> error_view + layout, preserving headers
            res_html = await client.get("/items?n=0", headers={"Accept": "text/html"})
            assert res_html.status_code == 404
            assert res_html.headers["content-type"].startswith("text/html")
            assert res_html.headers["x-reason"] == "gone"
            assert res_html.headers["hx-retarget"] == "#errors"
            assert (
                res_html.text
                == "<html><title>Error 404</title><p class='err'>404</p></html>"
            )

            # Preserves WWW-Authenticate header on 401
            res_401 = await client.get("/items?n=-1", headers={"Accept": "text/html"})
            assert res_401.status_code == 401
            assert res_401.headers["www-authenticate"] == "Bearer"

            # RequestValidationError uses validation_status
            res_val = await client.get(
                "/items?n=not-an-int", headers={"Accept": "text/html"}
            )
            assert res_val.status_code == 400
            assert res_val.headers["content-type"].startswith("text/html")
            assert "<p class='err'>422</p>" in res_val.text

            # JSON representation -> re-raises so JSON default applies
            res_json = await client.get(
                "/items?n=0", headers={"Accept": "application/json"}
            )
            assert res_json.status_code == 404
            assert res_json.headers["content-type"].startswith("application/json")
            assert res_json.headers["x-reason"] == "gone"
            assert res_json.json() == {"detail": "missing"}

            # JSON validation error -> default 422 JSON
            res_json_val = await client.get(
                "/items?n=not-an-int", headers={"Accept": "application/json"}
            )
            assert res_json_val.status_code == 422
            assert res_json_val.headers["content-type"].startswith("application/json")

    asyncio.run(run())


def test_html_error_recover_supports_async_view_request_and_depends():
    def get_brand() -> str:
        return "acme"

    async def async_error_view(
        failure: Failure[Any],
        request: Request,
        brand: str = Depends(get_brand),
    ) -> str:
        kind = "validation" if isinstance(failure, RequestValidationError) else "other"
        return f"<div data-brand='{brand}' data-path='{request.path}'>{kind}</div>"

    boundary = Boundary(recover=(html_error_recover(async_error_view),))

    @represent_html(lambda d: f"<p>{d['n']}</p>")
    @represent_json
    async def check(n: int) -> OK[dict[str, int]] | NotFound:
        if n == 0:
            return NotFound("missing")
        return OK({"n": n})

    app = Chano()
    app.add_route("/check", check, ["GET"], boundaries=[boundary])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            res = await client.get("/check?n=0", headers={"Accept": "text/html"})
            assert res.status_code == 404
            assert res.text == "<div data-brand='acme' data-path='/check'>other</div>"

            res_val = await client.get("/check?n=bad", headers={"Accept": "text/html"})
            assert res_val.status_code == 422
            assert (
                res_val.text
                == "<div data-brand='acme' data-path='/check'>validation</div>"
            )

    asyncio.run(run())


def test_html_error_recover_participates_in_load_time_layout_metadata_check(
    tmp_path: Path,
):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "boundary.py").write_text(
        "from dataclasses import dataclass\n"
        "from chano import Boundary, Failure\n"
        "from chano_htmx import html_error_recover, layout\n"
        "@dataclass(frozen=True)\n"
        "class PageMeta:\n"
        "    title: str\n"
        "def shell(body: str, meta: PageMeta) -> str:\n"
        "    return f'<title>{meta.title}</title>{body}'\n"
        "def bad_error_view(failure: Failure) -> str:\n"
        "    return '<p>err</p>'\n"
        "boundary = Boundary(\n"
        "    layouts=(layout(shell),),\n"
        "    recover=(html_error_recover(bad_error_view),),\n"
        ")\n"
    )
    (app_dir / "route.py").write_text(
        "from chano import Rendered, represent_html\n"
        "from app.boundary import PageMeta\n"
        "def ok_view(data: dict) -> Rendered[PageMeta]:\n"
        "    return Rendered('<p>ok</p>', meta=PageMeta(title='Home'))\n"
        "@represent_html(ok_view)\n"
        "async def GET() -> dict:\n"
        "    return {'ok': True}\n"
    )

    with pytest.raises(TypeError, match="bad_error_view"):
        create_app(app_dir)


def test_html_error_recover_rejects_raw_response_return():
    from chano.responses import HTMLResponse

    def bad_view(failure: Failure[Any]) -> Any:
        return HTMLResponse("<p>bypassed</p>", status_code=200)

    boundary = Boundary(recover=(html_error_recover(bad_view),))

    @represent_html(lambda d: "<p>ok</p>")
    async def endpoint() -> OK[dict[str, bool]] | NotFound:
        return NotFound("missing", headers={"X-Reason": "gone"})

    app = Chano()
    app.add_route("/fail", endpoint, ["GET"], boundaries=[boundary])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            res = await client.get("/fail", headers={"Accept": "text/html"})
            assert res.status_code == 500

    asyncio.run(run())
