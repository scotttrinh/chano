import json
import re
import subprocess

import pytest

from chano import create_app
from chano._errors import BuildFailedError, ProjectError
from chano.build import build
from tests.helpers import HOST_PYTHON, REPO_ROOT, invoke, make_client, project

pytestmark = pytest.mark.usefixtures("isolated_project_imports")

HTML_BOUNDARY = """
    from chano import Boundary, Layout, Request, recover_as, recover_view

    def missing(exc):
        return f"<p>{exc.content.detail}</p>"

    def shell(body):
        return f"<main>{body}</main>"

    def problem(exc, request: Request):
        return {
            "missing": exc.content.detail, "media": request.representation.media_type,
        }

    async def wrap(request, call_next):
        response = await call_next(request)
        response.headers["x-wrapped"] = "true"
        return response

    boundary = Boundary(
        recover=[recover_view("text/html", missing){json_hook}],
        layouts=[Layout(shell)],
        wrap=[wrap],
    )
"""

ACCEPT_CASES = [
    ({}, "html"),
    ({"AcCePt": "*/*"}, "html"),
    ({"AcCePt": "text/html"}, "html"),
    (
        {"AcCePt": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
        "html",
    ),
    ({"AcCePt": "application/json"}, "json"),
    ({"AcCePt": "application/json, text/plain, */*"}, "json"),
    ({"AcCePt": "application/json ; q=1.00, text/html"}, "json"),
    ({"AcCePt": "application/json;q=0.9, text/html"}, "html"),
    ({"AcCePt": "text/plain, application/json"}, "html"),
]


def make_project(tmp_path, boundary, *, base_path="", files=None):
    return project(
        tmp_path,
        {
            "pyproject.toml": f"""
                [project]
                name = "not-found-test"
                version = "0"
                requires-python = ">=3.13"
                dependencies = ["chano"]

                [tool.uv.sources]
                chano = {{path = {json.dumps(str(REPO_ROOT / "packages/chano"))}}}

                [tool.chano]
                base_path = {base_path!r}
            """,
            "app/boundary.py": boundary,
            "app/route.py": "def GET(): return 'home'\n",
            **(files or {}),
        },
    )


@pytest.mark.parametrize(
    ("base_path", "scope", "matches", "misses"),
    [
        ("", "/.*", ("/", "/nested/missing"), ()),
        (
            "/docs.app",
            r"^/docs\.app(?:/.*)?$",
            ("/docs.app", "/docs.app/nested/missing"),
            ("/docs.app-elsewhere/missing", "/docsXapp/missing"),
        ),
    ],
)
@pytest.mark.parametrize(
    ("json_hook", "json_media", "json_body"),
    [
        ("", "application/json", b'{"detail":"Not Found"}'),
        (
            ', recover_as(problem, media_type="application/problem+json", '
            'when=("application/json",))',
            "application/problem+json",
            b'{"missing":"Not Found","media":"application/json"}',
        ),
    ],
    ids=("default-json", "custom-json"),
)
def test_unmatched_dev_matches_built_not_found(
    tmp_path,
    offline_build,
    base_path,
    scope,
    matches,
    misses,
    json_hook,
    json_media,
    json_body,
):
    root = make_project(
        tmp_path,
        HTML_BOUNDARY.replace("{json_hook}", json_hook),
        base_path=base_path,
        files={"app/items/id_/route.py": "def GET(id: int): return id"},
    )
    request = make_client(create_app(root / "app"))
    output = build(root, **offline_build())
    routes = json.loads((output / "config.json").read_bytes())["routes"]
    start = routes.index({"handle": "error"})
    assert routes[start - 1]["dest"] == f"{base_path}/items/[id]"
    accept_re = r"^application/json(?:\s*;\s*q=1(?:\.0+)?)?(?:\s*,|$)"
    assert routes[start:] == [
        {"handle": "error"},
        {
            "src": scope,
            "status": 404,
            "dest": f"{base_path}/404.json",
            "headers": {"Vary": "Accept"},
            "has": [{"type": "header", "key": "accept", "value": {"re": accept_re}}],
        },
        {
            "src": scope,
            "status": 404,
            "dest": f"{base_path}/404.html",
            "headers": {"Vary": "Accept"},
        },
    ]
    assert all(re.fullmatch(scope, path) for path in matches)
    assert not any(re.fullmatch(scope, path) for path in misses)

    variants = {
        "html": ("text/html; charset=utf-8", b"<main><p>Not Found</p></main>"),
        "json": (json_media, json_body),
    }
    for headers, ext in ACCEPT_CASES:
        expected_media, expected_body = variants[ext]
        response = request("GET", f"{base_path}/missing", headers=headers)
        assert response.status_code == 404
        assert response.headers["vary"] == "Accept"
        assert "x-wrapped" not in response.headers
        assert response.headers["content-type"] == expected_media
        assert response.content == expected_body
        assert (
            response.content == (output / f"static{base_path}/404.{ext}").read_bytes()
        )


@pytest.mark.parametrize(
    ("ext", "boundary", "expected"),
    [
        (
            "html",
            """
                from chano import Boundary, StreamingResponse
                from chano.status import NotFound

                async def chunks():
                    yield b"<p>"
                    yield "Missing</p>"

                async def html(request, exc: NotFound):
                    return StreamingResponse(chunks(), 404, media_type="text/html")

                boundary = Boundary(recover=[html])
            """,
            b"<p>Missing</p>",
        ),
        (
            "json",
            """
                from chano import Boundary, Layout, recover_as
                from chano.status import NotFound

                def shell(body):
                    return f"<main>{body}</main>"

                def problem(exc: NotFound):
                    return {"custom": exc.content.detail}

                boundary = Boundary(
                    layouts=[Layout(shell)],
                    recover=[recover_as(problem, when="application/json")],
                )
            """,
            b'{"custom":"Not Found"}',
        ),
    ],
    ids=("streamed-html", "json-with-html-layout"),
)
def test_single_not_found_variant(tmp_path, offline_build, ext, boundary, expected):
    root = make_project(tmp_path, boundary)
    request = make_client(create_app(root / "app"))
    output = build(root, **offline_build())
    routes = json.loads((output / "config.json").read_bytes())["routes"]
    assert routes[-2:] == [
        {"handle": "error"},
        {"src": "/.*", "status": 404, "dest": f"/404.{ext}"},
    ]
    file = output / f"static/404.{ext}"
    assert list(file.parent.glob("404.*")) == [file]
    body = file.read_bytes()
    assert body == expected
    for headers in ({}, {"accept": "text/html"}, {"accept": "application/json"}):
        response = request("GET", "/missing", headers=headers)
        assert (response.status_code, response.content) == (404, body)
        assert "vary" not in response.headers


def test_no_matching_recover_keeps_platform_fallback(tmp_path, offline_build):
    root = make_project(
        tmp_path,
        """
            from chano import Boundary
            from chano.status import Forbidden

            def unrelated(request, exc: Forbidden):
                raise AssertionError("must not be called")

            boundary = Boundary(recover=[unrelated])
        """,
    )
    request = make_client(create_app(root / "app"))
    output = build(root, **offline_build())
    routes = json.loads((output / "config.json").read_bytes())["routes"]
    assert {"handle": "error"} not in routes
    assert not list((output / "static").glob("404.*"))
    for accept in ("text/html", "application/json"):
        response = request("GET", "/missing", headers={"accept": accept})
        assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})
        assert "vary" not in response.headers


@pytest.mark.parametrize(
    ("hook", "error"),
    [
        ("recover_as(crash)", "returned status 500"),
        ("recover_as(needs_query)", "returned status 422"),
        ("recover_as(wrong_status)", "returned status 410"),
        ("recover_as(broken_stream)", "failed: stream broke"),
    ],
)
def test_root_not_found_build_failure_names_rendering(
    tmp_path, offline_build, hook, error
):
    root = make_project(
        tmp_path,
        """
            from typing import Annotated

            from chano import (
                Boundary, HTMLResponse, Query, StreamingResponse, recover_as,
            )
            from chano.status import NotFound

            def crash(exc: NotFound):
                raise RuntimeError("broken")

            def needs_query(exc: NotFound, token: Annotated[str, Query()]):
                return token

            def wrong_status(exc: NotFound):
                return HTMLResponse("gone", status_code=410)

            async def chunks():
                yield b"<p>"
                raise RuntimeError("stream broke")

            def broken_stream(exc: NotFound):
                return StreamingResponse(
                    chunks(), status_code=404, media_type="text/html",
                )

            boundary = Boundary(recover=[HOOK])
        """.replace("HOOK", hook),
    )
    with pytest.raises(BuildFailedError, match=f"root not-found rendering .*{error}"):
        build(root, **offline_build())
    assert not (root / ".vercel/output").exists()


@pytest.mark.parametrize(
    ("files", "output_path"),
    [
        ({"public/404.html": "an existing file"}, "/404.html"),
        (
            {
                "app/four_oh_four/route.py": "def GET(): return 'existing route'",
                "app/four_oh_four/boundary.py": """
                    from chano import Boundary

                    boundary = Boundary(segment="404")
                """,
            },
            "/404",
        ),
    ],
)
def test_not_found_output_collision(tmp_path, offline_build, files, output_path):
    root = make_project(tmp_path, HTML_BOUNDARY.replace("{json_hook}", ""), files=files)
    with pytest.raises(
        ProjectError,
        match=rf"{re.escape(output_path)}.*claimed by both.*generated not-found page",
    ):
        build(root, **offline_build())


@pytest.mark.slow
def test_matched_handler_not_found_uses_its_own_recovery(tmp_path):
    root = make_project(
        tmp_path,
        HTML_BOUNDARY.replace("{json_hook}", ""),
        files={
            "app/known/route.py": """
                from chano.status import NotFound

                def GET():
                    return NotFound("route returned")

                def POST():
                    raise NotFound("route raised")
            """,
        },
    )
    request = make_client(create_app(root / "app"))
    subprocess.run(["uv", "lock"], cwd=root, check=True)
    output = build(root, python=HOST_PYTHON, platform=None)
    assert (output / "static/404.json").read_bytes() == b'{"detail":"Not Found"}'
    for method, verb in [("GET", "returned"), ("POST", "raised")]:
        headers = {"accept": "application/json"}
        dev = request(method, "/known", headers=headers)
        built = invoke(output, "known", "/known", method=method, headers=headers)
        assert dev.status_code == built["statusCode"] == 404
        assert dev.headers["x-wrapped"] == built["headers"]["x-wrapped"][0] == "true"
        assert dev.json() == json.loads(built["body"]) == {"detail": f"route {verb}"}
