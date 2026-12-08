import json
from pathlib import Path
from typing import Any

import pytest

from chano import CrossOrigin, Request
from chano._manifest import ResolvedBoundary, ResolvedRoute
from chano.responses import ASSET_MANIFEST_FILE
from chano.routing import create_bundle_app, create_resolved_app, create_route_app
from tests.helpers import make_client, project


class TextBodyDecoder:
    media_type = "text/plain"

    async def decode(self, request: Request, annotation: Any) -> Any:
        return (await request.body()).decode("utf-8")


@pytest.fixture
def app_dir(tmp_path, isolated_project_imports) -> Path:
    root = project(
        tmp_path,
        {
            "pyproject.toml": """
                [project]
                name = "bundled-app"
                version = "0"

                [tool.chano]
                base_path = "/v1"
            """,
            ASSET_MANIFEST_FILE: json.dumps({"app.css": "abc12345"}),
            "app/boundary.py": """
                from chano import Boundary

                async def add_root(request, call_next):
                    response = await call_next(request)
                    response.headers["x-root"] = "1"
                    return response

                boundary = Boundary(wrap=[add_root])
            """,
            "app/_console/boundary.py": """
                from chano import Boundary, Bundle, CrossOrigin

                async def add_header(request, call_next):
                    response = await call_next(request)
                    response.headers["x-console"] = "1"
                    return response

                boundary = Boundary(
                    wrap=[add_header],
                    cross_origin=CrossOrigin.allow_all(),
                    bundle=Bundle(memory=1024),
                )
            """,
            "app/_console/items/new/route.py": """
                from chano import static_url

                def GET():
                    return {"route": "new", "css": static_url("app.css")}
            """,
            "app/_console/items/item_id_/route.py": """
                from typing import Annotated
                from chano import Body

                def GET(item_id: str):
                    return {"item_id": item_id}

                def POST(
                    item_id: str,
                    note: Annotated[str, Body(media_types=["text/plain"])],
                ):
                    return {"item_id": item_id, "note": note}
            """,
            "app/_console/files/path__/route.py": """
                def GET(path: str):
                    return {"path": path}
            """,
            "app/outside/route.py": """
                def GET():
                    return {"outside": True}
            """,
        },
    )
    return root / "app"


@pytest.fixture
def bundle_routes():
    return [
        ResolvedRoute(
            url_path="/v1/items/new",
            function="v1/items/new",
            file="_console/items/new/route.py",
            boundaries=[
                ResolvedBoundary("boundary.py"),
                ResolvedBoundary("_console/boundary.py"),
            ],
        ),
        ResolvedRoute(
            url_path="/v1/items/{item_id}",
            function="v1/items/[item_id]",
            file="_console/items/item_id_/route.py",
            boundaries=[
                ResolvedBoundary("boundary.py"),
                ResolvedBoundary("_console/boundary.py"),
            ],
        ),
        ResolvedRoute(
            url_path="/v1/files/{path:path}",
            function="v1/files/[...path]",
            file="_console/files/path__/route.py",
            boundaries=[
                ResolvedBoundary("boundary.py"),
                ResolvedBoundary("_console/boundary.py"),
            ],
        ),
    ]


def discovered_bundle(app_dir):
    return create_bundle_app(
        app_dir,
        ("v1/files/[...path]", "v1/items/[item_id]", "v1/items/new"),
        body_decoders=[TextBodyDecoder()],
        cross_origin=CrossOrigin(),
    )


def resolved_bundle(app_dir, routes):
    return create_resolved_app(
        app_dir, routes=routes, base_path="/v1", body_decoders=[TextBodyDecoder()]
    )


@pytest.fixture(params=["discovered", "resolved"])
def bundle_client(request, app_dir, bundle_routes):
    app = (
        discovered_bundle(app_dir)
        if request.param == "discovered"
        else resolved_bundle(app_dir, bundle_routes)
    )
    return make_client(app)


def test_literal_bundle_route_wins_and_keeps_manifest_and_boundaries(bundle_client):
    response = bundle_client("GET", "/v1/items/new")
    assert response.status_code == 200
    assert response.headers["x-console"] == response.headers["x-root"] == "1"
    assert response.json() == {"route": "new", "css": "/app.css?v=abc12345"}


def test_bundle_dispatches_dynamic_and_catch_all_routes(bundle_client):
    response = bundle_client("GET", "/v1/items/42")
    assert response.status_code == 200
    assert response.headers["x-console"] == "1"
    assert response.json() == {"item_id": "42"}
    assert bundle_client("GET", "/v1/files/a/b/c").json() == {"path": "a/b/c"}


def test_bundle_applies_body_decoder_and_cross_origin_policy(bundle_client):
    response = bundle_client(
        "POST",
        "/v1/items/42",
        content=b"hello",
        headers={"content-type": "text/plain", "sec-fetch-site": "cross-site"},
    )
    assert response.status_code == 200
    assert response.json() == {"item_id": "42", "note": "hello"}


@pytest.mark.parametrize("path", ["/v1/outside", "/v1/docs", "/items/new"])
def test_bundle_does_not_serve_non_member_paths(bundle_client, path):
    assert bundle_client("GET", path).status_code == 404


@pytest.mark.parametrize(
    ("routes", "error", "message"),
    [
        (("v1/items/new", "v1/missing"), LookupError, "v1/missing"),
        ((), ValueError, "at least one"),
        ("v1/items/new", TypeError, None),
    ],
)
def test_bundle_rejects_invalid_members(app_dir, routes, error, message):
    with pytest.raises(error, match=message):
        create_bundle_app(app_dir, routes)


def test_resolved_single_route_keeps_boundaries_and_excludes_siblings(
    app_dir, bundle_routes
):
    discovered = create_route_app(
        app_dir, "v1/items/[item_id]", body_decoders=[TextBodyDecoder()]
    )
    resolved = resolved_bundle(app_dir, bundle_routes[1:2])
    for app in (discovered, resolved):
        client = make_client(app)
        response = client("GET", "/v1/items/42")
        assert response.json() == {"item_id": "42"}
        assert response.headers["x-root"] == response.headers["x-console"] == "1"
        assert client("GET", "/v1/outside").status_code == 404
