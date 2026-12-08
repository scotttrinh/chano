import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import htpy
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
from chano.requests import Request
from chano.status import OK, NotFound, Unauthorized
from chano_htmx import HxHeaders, html_error_recover, layout


@dataclass(frozen=True)
class PageMeta:
    title: str


@pytest.fixture
def error_client():
    def brand() -> str:
        return "Pulse"

    async def error_view(
        failure: Failure[Any], request: Request, name: str = Depends(brand)
    ) -> Rendered[PageMeta]:
        return Rendered(
            htpy.p[f"{name}:{request.path}:{failure.status_code}"],
            meta=PageMeta(title=f"Error {failure.status_code}"),
            headers=HxHeaders().retarget("#errors"),
        )

    recover = html_error_recover(error_view, validation_status=400)

    boundary = Boundary(
        recover=(recover,),
        layouts=(
            layout(
                lambda body, meta: f"<html><title>{meta.title}</title>{body}</html>",
                slot="#main",
                on_slot=lambda meta: f"<title>{meta.title}</title>",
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

    def get(n: int | str, headers: dict[str, str]) -> httpx.Response:
        async def request() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                return await client.get("/items", params={"n": n}, headers=headers)

        return asyncio.run(request())

    return get


def test_html_error_renders_the_view_in_the_full_layout(error_client):
    response = error_client(0, {"Accept": "text/html"})
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["x-reason"] == "gone"
    assert response.headers["hx-retarget"] == "#errors"
    assert (
        response.text == "<html><title>Error 404</title><p>Pulse:/items:404</p></html>"
    )


def test_htmx_error_renders_only_the_requested_slot(error_client):
    response = error_client(0, {"HX-Request": "true", "HX-Target": "#main"})
    assert response.status_code == 404
    assert response.text == "<p>Pulse:/items:404</p><title>Error 404</title>"


def test_html_unauthorized_error_preserves_authenticate_header(error_client):
    response = error_client(-1, {"Accept": "text/html"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_html_validation_error_uses_configured_status(error_client):
    response = error_client("not-an-int", {"Accept": "text/html"})
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    assert "<p>Pulse:/items:422</p>" in response.text


def test_html_recovery_leaves_json_errors_to_the_default_handler(error_client):
    response = error_client(0, {"Accept": "application/json"})
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["x-reason"] == "gone"
    assert response.json() == {"detail": "missing"}


def test_json_validation_error_keeps_status_422(error_client):
    response = error_client("not-an-int", {"Accept": "application/json"})
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/json")


def test_html_error_view_shares_dependency_with_handler_but_not_across_requests():
    from itertools import count

    visits = count(1)

    def ticket() -> int:
        return next(visits)

    def error_view(failure: Failure[Any], number: int = Depends(ticket)) -> str:
        return f"{failure.content.detail}; view {number}"

    @represent_html(lambda value: str(value))
    def item(number: int = Depends(ticket)) -> NotFound:
        return NotFound(f"handler {number}")

    app = Chano()
    boundary = Boundary(recover=[html_error_recover(error_view)])
    app.add_route("/items", item, ["GET"], boundaries=[boundary])

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            for n in (1, 2):
                response = await client.get("/items", headers={"Accept": "text/html"})
                assert response.status_code == 404
                assert response.text == f"handler {n}; view {n}"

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
