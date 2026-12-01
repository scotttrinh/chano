from __future__ import annotations

from pathlib import Path
from typing import Annotated

import msgspec
import pytest

from chano import (
    Body,
    Boundary,
    Chano,
    CrossOrigin,
    JSONResponse,
    Request,
    create_app,
    create_route_app,
    represent_html,
)
from chano.status import OK, Forbidden
from tests.helpers import make_client, write_project

MUTATING_METHODS = ("POST", "PUT", "PATCH", "DELETE")


class Payload(msgspec.Struct):
    name: str


def _mutating_app(*, cross_origin: CrossOrigin | None = None) -> Chano:
    app = Chano(docs=False, cross_origin=cross_origin)

    async def handle() -> dict[str, bool]:
        return {"ok": True}

    app.add_route("/action", handle, list(MUTATING_METHODS))
    return app


# @lat: [[tests#Cross-origin protection#Sec-Fetch-Site rules]]
@pytest.mark.parametrize("method", MUTATING_METHODS)
def test_sec_fetch_site_rules(method: str) -> None:
    client = make_client(_mutating_app())

    for allowed in ("same-origin", "none", "Same-Origin", "NONE"):
        res = client(method, "/action", headers={"Sec-Fetch-Site": allowed})
        assert res.status_code == 200, (method, allowed)

    for blocked in ("cross-site", "same-site", "unknown"):
        res = client(method, "/action", headers={"Sec-Fetch-Site": blocked})
        assert res.status_code == 403, (method, blocked)


# @lat: [[tests#Cross-origin protection#Origin fallback without Sec-Fetch-Site]]
@pytest.mark.parametrize("method", MUTATING_METHODS)
def test_origin_fallback_without_sec_fetch_site(method: str) -> None:
    client = make_client(_mutating_app())

    for allowed in ("http://test", "http://TEST"):
        res = client(method, "/action", headers={"Origin": allowed})
        assert res.status_code == 200, (method, allowed)

    for blocked in (
        "https://evil.example",
        "null",
        "http://test:8080",
        "http://[::1",
    ):
        res = client(method, "/action", headers={"Origin": blocked})
        assert res.status_code == 403, (method, blocked)


# @lat: [[tests#Cross-origin protection#Requests without origin headers pass]]
@pytest.mark.parametrize("method", MUTATING_METHODS)
def test_no_origin_or_sec_fetch_site_passes(method: str) -> None:
    client = make_client(_mutating_app())

    res = client(method, "/action")
    assert res.status_code == 200


# @lat: [[tests#Cross-origin protection#GET and HEAD are never checked]]
def test_get_and_head_are_never_checked() -> None:
    app = Chano(docs=False)

    async def read() -> dict[str, bool]:
        return {"ok": True}

    app.add_route("/read", read, ["GET"])
    client = make_client(app)
    cross_headers = {
        "Sec-Fetch-Site": "cross-site",
        "Origin": "https://evil.example",
    }

    assert client("GET", "/read", headers=cross_headers).status_code == 200
    assert client("HEAD", "/read", headers=cross_headers).status_code == 200


# @lat: [[tests#Cross-origin protection#Trusted origins and app factories]]
def test_trusted_origins_on_app_and_factories(tmp_path: Path) -> None:
    policy = CrossOrigin(trusted_origins=("https://trusted.example",))
    client = make_client(_mutating_app(cross_origin=policy))

    assert (
        client(
            "POST",
            "/action",
            headers={"Origin": "https://trusted.example"},
        ).status_code
        == 200
    )
    assert (
        client(
            "POST",
            "/action",
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Origin": "https://trusted.example",
            },
        ).status_code
        == 200
    )
    assert (
        client(
            "POST",
            "/action",
            headers={
                "Sec-Fetch-Site": "same-site",
                "Origin": "https://trusted.example",
            },
        ).status_code
        == 200
    )
    assert (
        client(
            "POST",
            "/action",
            headers={"Origin": "https://other.example"},
        ).status_code
        == 403
    )
    assert (
        client(
            "POST",
            "/action",
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Origin": "https://other.example",
            },
        ).status_code
        == 403
    )

    project = write_project(
        tmp_path / "proj",
        {
            "app/ping/route.py": (
                "async def POST() -> dict[str, bool]:\n    return {'ok': True}\n"
            ),
        },
    )
    dev_client = make_client(create_app(project / "app", cross_origin=policy))
    route_client = make_client(
        create_route_app(project / "app", "ping", cross_origin=policy)
    )
    trusted_headers = {
        "Sec-Fetch-Site": "cross-site",
        "Origin": "https://trusted.example",
    }
    untrusted_headers = {
        "Sec-Fetch-Site": "cross-site",
        "Origin": "https://evil.example",
    }

    assert dev_client("POST", "/ping", headers=trusted_headers).status_code == 200
    assert dev_client("POST", "/ping", headers=untrusted_headers).status_code == 403
    assert route_client("POST", "/ping", headers=trusted_headers).status_code == 200
    assert route_client("POST", "/ping", headers=untrusted_headers).status_code == 403


# @lat: [[tests#Cross-origin protection#Boundary overrides and nearest wins]]
def test_boundary_cross_origin_precedence(tmp_path: Path) -> None:
    project = write_project(
        tmp_path / "boundaries",
        {
            "app/webhooks/boundary.py": (
                "from chano import Boundary, CrossOrigin\n"
                "boundary = Boundary(cross_origin=CrossOrigin.allow_all())\n"
            ),
            "app/webhooks/route.py": (
                "async def POST() -> dict[str, str]:\n"
                "    return {'scope': 'webhooks'}\n"
            ),
            "app/webhooks/nested/boundary.py": (
                "from chano import Boundary\nboundary = Boundary()\n"
            ),
            "app/webhooks/nested/route.py": (
                "async def POST() -> dict[str, str]:\n    return {'scope': 'nested'}\n"
            ),
            "app/webhooks/strict/boundary.py": (
                "from chano import Boundary, CrossOrigin\n"
                "boundary = Boundary(cross_origin=CrossOrigin())\n"
            ),
            "app/webhooks/strict/route.py": (
                "async def POST() -> dict[str, str]:\n    return {'scope': 'strict'}\n"
            ),
            "app/items/route.py": (
                "async def POST() -> dict[str, str]:\n    return {'scope': 'items'}\n"
            ),
        },
    )
    client = make_client(create_app(project / "app"))
    cross_headers = {
        "Sec-Fetch-Site": "cross-site",
        "Origin": "https://evil.example",
    }

    assert client("POST", "/webhooks", headers=cross_headers).status_code == 200
    assert client("POST", "/webhooks/nested", headers=cross_headers).status_code == 200
    assert client("POST", "/webhooks/strict", headers=cross_headers).status_code == 403
    assert client("POST", "/items", headers=cross_headers).status_code == 403


# @lat: [[tests#Cross-origin protection#Pipeline order]]
def test_pipeline_order_before_selection_guards_decoding_and_handler() -> None:
    calls: list[str] = []

    def guard() -> None:
        calls.append("guard")

    def view(payload: Payload) -> str:
        calls.append("view")
        return f"<p>{payload.name}</p>"

    @represent_html(view)
    async def create(body: Annotated[Payload, Body()]) -> OK[Payload]:
        calls.append("handler")
        return OK(body)

    async def read() -> dict[str, bool]:
        return {"ok": True}

    app = Chano(docs=False)
    app.add_route("/items", create, ["POST"], boundaries=(Boundary(guards=(guard,)),))
    app.add_route("/readonly", read, ["GET"])
    client = make_client(app)

    # Cross-site POST with unacceptable Accept (would be 406) and unsupported
    # Content-Type (would be 415) must fail at step 2 with 403 before any of them.
    res = client(
        "POST",
        "/items",
        content=b"not-json",
        headers={
            "Sec-Fetch-Site": "cross-site",
            "Accept": "application/json",
            "Content-Type": "text/plain",
        },
    )
    assert res.status_code == 403
    assert calls == []

    # Method check (step 1: 405) runs before cross-origin check (step 2: 403).
    res_405 = client(
        "DELETE",
        "/readonly",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert res_405.status_code == 405


# @lat: [[tests#Cross-origin protection#Pre-selection 403 bypasses recover]]
def test_cross_origin_403_bypasses_boundary_recover() -> None:
    recovered: list[str] = []

    def recover_forbidden(request: Request, exc: Forbidden) -> JSONResponse:
        recovered.append("recovered")
        return JSONResponse({"intercepted": True}, status_code=200)

    async def create() -> dict[str, bool]:
        return {"ok": True}

    app = Chano(docs=False)
    app.add_route(
        "/items",
        create,
        ["POST"],
        boundaries=(Boundary(recover=(recover_forbidden,)),),
    )
    client = make_client(app)

    res = client("POST", "/items", headers={"Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403
    assert recovered == []
