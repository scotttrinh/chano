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
    represent_html,
)
from chano.routing import create_route_app
from chano.status import OK, Forbidden
from tests.helpers import make_client, write_project


class Payload(msgspec.Struct):
    name: str


@pytest.mark.parametrize(
    "method,status",
    [
        ("GET", 200),
        ("HEAD", 200),
        ("POST", 403),
        ("PUT", 403),
        ("PATCH", 403),
        ("DELETE", 403),
    ],
)
def test_browser_cross_site_reads_allowed_writes_refused(method, status):
    app = Chano()
    app.add_route("/action", lambda: "ok", ["GET", "POST", "PUT", "PATCH", "DELETE"])
    response = make_client(app)(
        method, "/action", headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert response.status_code == status


@pytest.mark.parametrize(
    "headers,status",
    [
        ({}, 200),
        ({"Origin": "http://TEST"}, 200),
        ({"Origin": "http://test:8080"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://[::1"}, 403),
        ({"Sec-Fetch-Site": "Same-Origin"}, 200),
        ({"Sec-Fetch-Site": "NONE"}, 200),
        ({"Sec-Fetch-Site": "same-site", "Origin": "http://test"}, 403),
        ({"Sec-Fetch-Site": "unknown"}, 403),
        ({"Origin": "https://trusted.example"}, 200),
        ({"Origin": "https://trusted.example", "Sec-Fetch-Site": "cross-site"}, 200),
        ({"Origin": "https://trusted.example", "Sec-Fetch-Site": "same-site"}, 200),
        ({"Origin": "https://other.example"}, 403),
    ],
)
def test_fetch_metadata_then_origin_fallback(headers, status):
    app = Chano(cross_origin=CrossOrigin(trusted_origins=("https://trusted.example",)))
    app.add_route("/action", lambda: "ok", ["POST"])
    assert make_client(app)("POST", "/action", headers=headers).status_code == status


def test_boundary_cross_origin_precedence(
    tmp_path: Path, isolated_project_imports
) -> None:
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
    policy = CrossOrigin(trusted_origins=("https://trusted.example",))
    client = make_client(create_app(project / "app", cross_origin=policy))
    cross_headers = {
        "Sec-Fetch-Site": "cross-site",
        "Origin": "https://evil.example",
    }

    assert client("POST", "/webhooks", headers=cross_headers).status_code == 200
    assert client("POST", "/webhooks/nested", headers=cross_headers).status_code == 200
    assert client("POST", "/webhooks/strict", headers=cross_headers).status_code == 403

    route_client = make_client(
        create_route_app(project / "app", "items", cross_origin=policy)
    )
    for send in [client, route_client]:
        assert send(
            "POST", "/items", headers={"Origin": "https://trusted.example"}
        ).json() == {"scope": "items"}
        assert send("POST", "/items", headers=cross_headers).status_code == 403


def test_cross_origin_recovery_precedes_guards_decoding_and_handler() -> None:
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

    def recover(request: Request, exc: Forbidden) -> JSONResponse:
        calls.append("recover")
        return JSONResponse(
            {"representation": request.representation}, status_code=exc.status_code
        )

    app = Chano(docs=False)
    app.add_route(
        "/items",
        create,
        ["POST"],
        boundaries=(Boundary(guards=[guard], recover=[recover]),),
    )
    app.add_route("/readonly", read, ["GET"])
    client = make_client(app)

    # Cross-site POST with unacceptable Accept (would be 406) and unsupported
    # Content-Type (would be 415) must fail with 403 before either rejection.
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
    assert res.json() == {"representation": None}
    assert calls == ["recover"]

    # Method check (405) still wins over the cross-origin check (403).
    res_405 = client(
        "DELETE",
        "/readonly",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert res_405.status_code == 405
