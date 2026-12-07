import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chano import (
    Boundary,
    Chano,
    HTMLResponse,
    PlainTextResponse,
    RequestValidationError,
    create_app,
    recover_as,
)
from chano.build import build
from chano.routing import create_route_app
from chano.status import NotFound
from tests.helpers import (
    HOST_PYTHON,
    REPO_ROOT,
    asgi,
    invoke,
    make_client,
    project,
    write_project,
)

WRAPPER = """\
from chano import Boundary, JSONResponse
from chano.status import Forbidden

async def wrap(request, call_next):
    request.scope.setdefault('visited', []).append(NAME)
    if request.headers.get('x-stop') == NAME:
        return JSONResponse({'stopped': NAME}, 418)
    if request.headers.get('x-break') == NAME:
        raise Forbidden('wrapper refused')
    response = await call_next(request)
    response.headers['x-return'] = response.headers.get('x-return', '') + NAME
    return response
"""

ROUTE = """\
from chano import Request
from chano.status import Unauthorized

def GET(request: Request, n: int = 0):
    if n == 1:
        raise RuntimeError('boom')
    if n == 2:
        raise Unauthorized('login', headers={'www-authenticate': 'Bearer'})
    return request.scope.get('visited', [])
"""


def wrapper(name):
    return f"NAME = {name!r}\n" + WRAPPER + "\nboundary = Boundary(wrap=[wrap])\n"


@pytest.fixture
def nested_project(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/boundary.py": wrapper("R"),
            "app/_group/boundary.py": wrapper("G"),
            "app/_group/admin/boundary.py": wrapper("A"),
            "app/_group/admin/route.py": ROUTE,
            "app/public/route.py": ROUTE,
            "public/hello.txt": "hello",
        },
    )
    return tmp_path


def test_boundary_wraps_response_even_when_inner_layer_stops(nested_project):
    client = make_client(
        create_app(nested_project / "app", public_dir=nested_project / "public")
    )
    response = client("GET", "/admin")
    assert response.json() == ["R", "G", "A"]
    assert response.headers["x-return"] == "AGR"
    stopped = client("GET", "/admin", headers={"x-stop": "G"})
    assert stopped.status_code == 418
    assert stopped.json() == {"stopped": "G"}
    assert stopped.headers["x-return"] == "R"
    assert client("GET", "/public").json() == ["R"]
    for path in ["/hello.txt", "/openapi.json", "/missing"]:
        assert "x-return" not in client("GET", path).headers


@pytest.mark.usefixtures("isolated_project_imports")
@settings(max_examples=25, deadline=None)
@given(levels=st.lists(st.tuples(st.booleans(), st.booleans()), min_size=1, max_size=5))
def test_only_physical_ancestors_wrap_a_route(levels):
    folder = "app"
    visible, expected = [], []
    files = {"app/sibling/boundary.py": wrapper("S"), "app/sibling/route.py": ROUTE}
    for i, (group, has_wrapper) in enumerate(levels):
        name = f"d{i}"
        folder += "/" + ("_" + name if group else name)
        if not group:
            visible.append(name)
        if has_wrapper:
            files[f"{folder}/boundary.py"] = wrapper(str(i))
            expected.append(str(i))
    files[f"{folder}/leaf/route.py"] = ROUTE
    with TemporaryDirectory() as workspace:
        project = write_project(Path(workspace), files)
        client = make_client(create_app(project / "app"))
        response = client("GET", "/" + "/".join([*visible, "leaf"]))
        assert response.json() == expected
        assert response.headers.get("x-return", "") == "".join(reversed(expected))


@pytest.mark.parametrize(
    "method,path,status",
    [
        ("GET", "/admin?n=2", 401),
        ("GET", "/admin?n=invalid", 422),
        ("GET", "/admin?n=1", 500),
        ("POST", "/admin", 405),
    ],
)
def test_route_function_wraps_error_responses(nested_project, method, path, status):
    app = create_route_app(nested_project / "app", "admin")
    response = make_client(app)(method, path)
    assert response.status_code == status
    assert response.headers["x-return"] == "AGR"


RECOVER = """\
from chano import Boundary, JSONResponse
from chano.status import Conflict

{kind}def recover(request, exc):
    action = request.headers.get('x-' + NAME)
    if action == 'pass':
        raise
    if action == 'replace':
        raise Conflict(NAME)
    if action == 'invalid':
        return None
    return JSONResponse({{'by': NAME, 'error': str(exc)}}, 503)

boundary = Boundary(wrap=[wrap], recover=[recover])
"""


@pytest.fixture
def recovering_app(tmp_path, isolated_project_imports):
    def boundary(name, kind):
        return f"NAME = {name!r}\n" + WRAPPER + RECOVER.format(kind=kind)

    write_project(
        tmp_path,
        {
            "app/boundary.py": boundary("root", ""),
            "app/_group/boundary.py": boundary("group", "async "),
            "app/_group/admin/route.py": ROUTE,
        },
    )
    return make_client(create_app(tmp_path / "app"))


def test_nearest_recover_can_pass_or_replace_the_error(recovering_app):
    get = recovering_app
    assert get("GET", "/admin?n=1").json() == {"by": "group", "error": "boom"}
    assert get("GET", "/admin?n=1", headers={"x-group": "pass"}).json() == {
        "by": "root",
        "error": "boom",
    }
    replacement = get(
        "GET", "/admin?n=1", headers={"x-group": "replace", "x-root": "pass"}
    )
    assert replacement.status_code == 409
    assert replacement.json() == {"detail": "group"}
    assert replacement.headers["x-return"] == "grouproot"


def test_recovery_covers_method_validation_and_wrapper_errors(recovering_app):
    assert recovering_app("POST", "/admin").json() == {
        "by": "group",
        "error": "405: Method Not Allowed",
    }
    assert recovering_app("GET", "/admin?n=bad").json()["by"] == "group"
    error = recovering_app("GET", "/admin", headers={"x-break": "group"})
    assert error.status_code == 503
    assert error.json() == {"by": "group", "error": "403: wrapper refused"}
    assert error.headers["x-return"] == "root"


@pytest.fixture
def pipeline_project(tmp_path, isolated_project_imports):
    return project(
        tmp_path,
        {
            "pyproject.toml": f"""
                [project]
                name = "recovery-fixture"
                version = "0"
                requires-python = ">=3.13"
                dependencies = ["chano"]

                [tool.uv.sources]
                chano = {{path = {json.dumps(str(REPO_ROOT / "packages/chano"))}}}
            """,
            "app/boundary.py": """
                from chano import (
                    Boundary, Failure, HTMLResponse, JSONResponse, Layout, recover_view,
                )
                from chano.status import (
                    Forbidden, MethodNotAllowed, NotAcceptable, NotFound,
                )

                def error_page(exc: Failure):
                    return f"<p>{exc.status_code}: {exc.content.detail}</p>"

                def error_text(exc: Failure):
                    return f"# {exc.status_code}"

                def recover(request, exc: Forbidden | MethodNotAllowed | NotAcceptable):
                    return JSONResponse(
                        {"selected": request.representation is not None,
                         "ran": request.scope.get("ran", False)},
                        status_code=exc.status_code, headers=exc.headers,
                    )

                def recover_missing(request, exc: NotFound):
                    return HTMLResponse("root missing", status_code=404)

                def recover_crash(request, exc: RuntimeError):
                    return HTMLResponse("root crash", status_code=500)

                def root_layout(body):
                    return f"<main>{body}</main>"

                async def decorate(request, call_next):
                    response = await call_next(request)
                    response.headers["x-root"] = str(response.status_code)
                    return response

                async def break_at_root(request, call_next):
                    response = await call_next(request)
                    if request.headers.get("x-break") == "root":
                        raise RuntimeError("root broke")
                    return response

                boundary = Boundary(
                    recover=[recover_view("text/html", error_page),
                             recover_view("text/markdown", error_text),
                             recover, recover_missing, recover_crash],
                    wrap=[decorate, break_at_root], layouts=[Layout(root_layout)],
                )
            """,
            "app/nested/boundary.py": """
                from chano import Boundary, HTMLResponse, Layout
                from chano.status import Forbidden

                async def wrap(request, call_next):
                    match request.headers.get("x-break"):
                        case "raised":
                            raise Forbidden("nested raised")
                        case "ancestor":
                            raise RuntimeError("nested broke")
                        case "returned":
                            return Forbidden("nested returned")
                    return await call_next(request)

                def recover(request, exc: Forbidden):
                    if request.headers.get("x-break") != "raised":
                        raise
                    return HTMLResponse("nested refused", status_code=403)

                def layout(body):
                    return f"<section>{body}</section>"

                boundary = Boundary(
                    wrap=[wrap], recover=[recover], layouts=[Layout(layout)],
                )
            """,
            "app/nested/leaf/boundary.py": """
                from chano import Boundary, HTMLResponse, Layout
                from chano.status import Forbidden

                def recover(request, exc: Forbidden | RuntimeError):
                    if "x-break" not in request.headers:
                        raise
                    return HTMLResponse("leaf recovered", status_code=500)

                def layout(body):
                    return f"<article>{body}</article>"

                boundary = Boundary(recover=[recover], layouts=[Layout(layout)])
            """,
            "app/nested/leaf/route.py": """
                from chano import (
                    PlainTextResponse, Request, represent_html, represent_markdown,
                )

                def view(value: str) -> str:
                    return value

                @represent_html(view)
                def GET(request: Request) -> str:
                    request.scope["ran"] = True
                    return "get"

                @represent_markdown(view)
                @represent_html(view)
                def POST() -> str:
                    return "post"

                @represent_html(view)
                def PUT(request: Request, raw: bool = False) -> str | PlainTextResponse:
                    request.scope["ran"] = True
                    return PlainTextResponse("raw") if raw else "put"
            """,
            "app/stream/route.py": """
                from chano import StreamingResponse

                async def stream():
                    yield b"first chunk"
                    raise RuntimeError("stream broke")

                def GET() -> StreamingResponse:
                    return StreamingResponse(stream())
            """,
            "public/hello.txt": "hello",
        },
    )


@pytest.mark.parametrize("mode", ["dev", pytest.param("built", marks=pytest.mark.slow)])
def test_error_pipeline_before_response_start(pipeline_project, mode):
    path = "/nested/leaf"
    if mode == "dev":
        request = make_client(create_app(pipeline_project / "app"))
    else:
        subprocess.run(["uv", "lock"], cwd=pipeline_project, check=True)
        output = build(pipeline_project, python=HOST_PYTHON, platform=None)

        # The built adapter buffers the stream and observes a truncated HTTP body.
        with pytest.raises(AssertionError, match=r"IncompleteRead\(11 bytes read\)"):
            invoke(output, "stream", "/stream")

        def request(method, path, *, headers=None):
            result = invoke(output, "nested/leaf", path, method=method, headers=headers)
            return httpx.Response(
                result["statusCode"],
                headers=[
                    (k, v) for k, values in result["headers"].items() for v in values
                ],
                content=result["body"],
            )

    rejected = request("GET", path, headers={"accept": "audio/wav"})
    assert rejected.status_code == 406
    assert rejected.json() == {"selected": False, "ran": False}
    assert rejected.headers["x-root"] == "406"
    deferred = request("PUT", path, headers={"accept": "audio/wav"})
    assert deferred.status_code == 406
    assert deferred.json() == {"selected": False, "ran": True}
    raw = request("PUT", f"{path}?raw=true", headers={"accept": "audio/wav"})
    assert (raw.status_code, raw.text) == (200, "raw")

    cross_site = {"sec-fetch-site": "cross-site"}
    blocked = request("POST", path, headers={**cross_site, "accept": "audio/wav"})
    assert blocked.status_code == 403
    assert blocked.json() == {"selected": False, "ran": False}
    blocked_html = request("POST", path, headers={**cross_site, "accept": "text/html"})
    assert blocked_html.status_code == 403
    assert blocked_html.text == (
        "<main><section><article><p>403: Cross-origin request forbidden</p>"
        "</article></section></main>"
    )
    assert blocked_html.headers["x-root"] == "403"

    for accept in ("text/html", "*/*"):
        wrong_method = request("PATCH", path, headers={"accept": accept, **cross_site})
        assert wrong_method.status_code == 405
        assert wrong_method.text == (
            "<main><section><article><p>405: Method Not Allowed</p>"
            "</article></section></main>"
        )
        assert wrong_method.headers["allow"] == "GET, HEAD, OPTIONS, POST, PUT"
        assert wrong_method.headers["vary"] == "Accept"
    markdown = request("PATCH", path, headers={"accept": "text/markdown"})
    assert (markdown.status_code, markdown.text) == (405, "# 405")
    unacceptable = request("PATCH", path, headers={"accept": "audio/wav"})
    assert unacceptable.status_code == 405
    assert unacceptable.json() == {"selected": False, "ran": False}
    options = request("OPTIONS", path, headers={"accept": "audio/wav"})
    assert (options.status_code, options.content) == (204, b"")
    assert options.headers["allow"] == "GET, HEAD, OPTIONS, POST, PUT"

    nested = request("GET", path, headers={"x-break": "raised"})
    assert (nested.status_code, nested.text) == (
        403,
        "<main><section>nested refused</section></main>",
    )
    assert nested.headers["x-root"] == "403"
    ancestor = request("GET", path, headers={"x-break": "ancestor"})
    assert (ancestor.status_code, ancestor.text) == (
        500,
        "<main><section>root crash</section></main>",
    )
    assert ancestor.headers["x-root"] == "500"
    root = request("GET", path, headers={"x-break": "root"})
    assert (root.status_code, root.text) == (500, "<main>root crash</main>")
    assert root.headers["x-root"] == "500"
    returned = request("GET", path, headers={"x-break": "returned"})
    assert returned.status_code == 403
    assert returned.json() == {"detail": "nested returned"}
    assert returned.headers["x-root"] == "403"


def test_dev_fallback_uses_root_boundary_without_root_route(pipeline_project):
    app = create_app(pipeline_project / "app", public_dir=pipeline_project / "public")
    request = make_client(app)
    missing = request("GET", "/missing", headers={"accept": "text/html"})
    assert (missing.status_code, missing.text) == (
        404,
        "<main><p>404: Not Found</p></main>",
    )
    assert "x-root" not in missing.headers
    for path in ("/hello.txt", "/openapi.json"):
        wrong_method = request("POST", path)
        assert wrong_method.status_code == 405
        assert wrong_method.headers["allow"] == "GET, HEAD"
        assert wrong_method.json() == {"selected": False, "ran": False}
        assert "x-root" not in wrong_method.headers


def test_dev_fallback_with_no_route_modules(tmp_path, isolated_project_imports):
    project(
        tmp_path,
        {
            "app/boundary.py": """
            from chano import Boundary, HTMLResponse
            from chano.status import NotFound

            def recover(request, exc: NotFound):
                return HTMLResponse("boundary without routes", status_code=404)

            boundary = Boundary(recover=[recover])
        """
        },
    )
    missing = make_client(create_app(tmp_path / "app"))("GET", "/missing")
    assert (missing.status_code, missing.text) == (404, "boundary without routes")


def test_programmatic_root_route_supplies_unmatched_recovery():
    def recover(request, exc: NotFound):
        return HTMLResponse("programmatic root", status_code=404)

    app = Chano()
    app.add_route(
        "/", lambda: {}, methods=["GET"], boundaries=[Boundary(recover=[recover])]
    )
    missing = make_client(app)("GET", "/missing")
    assert (missing.status_code, missing.text) == (404, "programmatic root")


def test_stream_error_does_not_restart_recovery(pipeline_project):
    app = create_app(pipeline_project / "app")
    messages = []

    def observe(sent):
        messages[:] = sent

    with pytest.raises(RuntimeError, match="stream broke"):
        asgi(app).get("/stream", on_send=observe)
    start, chunk = messages
    assert start["status"] == 200
    assert (b"x-root", b"200") in start["headers"]
    assert chunk["body"] == b"first chunk"
    assert chunk["more_body"] is True


def test_invalid_recover_result_is_an_error_for_next_recover(recovering_app):
    response = recovering_app("GET", "/admin?n=1", headers={"x-group": "invalid"})
    assert response.json()["by"] == "root"
    assert "not a Response" in response.json()["error"]


def test_boundary_conflicting_chains():
    async def w(request, call_next):
        return await call_next(request)

    app = Chano()
    app.add_route(
        "/x",
        lambda: {},
        methods=["GET"],
        boundaries=(Boundary(wrap=[w]),),
    )
    with pytest.raises(ValueError, match="conflicting boundaries for route '/x'"):
        app.add_route("/x", lambda: {}, methods=["POST"], boundaries=())


ASYNC_RESULT = (
    "from chano import JSONResponse\n\n"
    "async def respond(request, exc, by):\n"
    "    if request.headers.get('x-reraise'):\n"
    "        raise\n"
    "    return JSONResponse({'by': by, 'error': str(exc)}, 503)\n\n"
)


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_error_awaitable_handlers(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/boundary.py": (
                "from chano import Boundary, JSONResponse\n\n"
                "def handle_error(request, exc):\n"
                "    return JSONResponse({'by': 'root', 'error': str(exc)}, 500)\n\n"
                "boundary = Boundary(recover=[handle_error])\n"
            ),
            "app/obj/boundary.py": ASYNC_RESULT
            + (
                "from chano import Boundary\n\n"
                "class Handler:\n"
                "    async def __call__(self, request, exc):\n"
                "        return await respond(request, exc, 'obj')\n\n"
                "boundary = Boundary(recover=[Handler()])\n"
            ),
            "app/obj/route.py": ROUTE,
            "app/wrapper/boundary.py": ASYNC_RESULT
            + (
                "from chano import Boundary\n\n"
                "def handle_error(request, exc):\n"
                "    return respond(request, exc, 'wrapper')\n\n"
                "boundary = Boundary(recover=[handle_error])\n"
            ),
            "app/wrapper/route.py": ROUTE,
        },
    )
    app_dir = tmp_path / "app"
    for name in ["obj", "wrapper"]:
        app = create_route_app(app_dir, name)
        client = make_client(app)
        response = client("GET", f"/{name}?n=1")
        assert response.json() == {"by": name, "error": "boom"}

        # A bare raise in the awaited body re-raises the original exception.
        response = client("GET", f"/{name}?n=1", headers={"x-reraise": "1"})
        assert response.json() == {"by": "root", "error": "boom"}


@pytest.mark.parametrize("source", ["missing = 1", "boundary = 1"])
def test_invalid_boundary_names_the_file(tmp_path, isolated_project_imports, source):
    write_project(
        tmp_path, {"app/_group/boundary.py": source, "app/_group/admin/route.py": ROUTE}
    )
    with pytest.raises(TypeError, match=r"_group/boundary\.py"):
        create_app(tmp_path / "app")


def test_invalid_wrapper_result_is_server_error(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/boundary.py": """\
from chano import Boundary
async def wrap(request, call_next): return {}
boundary = Boundary(wrap=[wrap])
""",
            "app/route.py": ROUTE,
        },
    )
    response = make_client(create_app(tmp_path / "app"))("GET", "/")
    assert (response.status_code, response.text) == (500, "Internal Server Error")


@pytest.mark.parametrize(
    "annotation,message",
    [
        ("Missing", r"recover app\.boundary\.recover: cannot resolve.*Missing"),
        ("404", r"recover app\.boundary\.recover: parameter 'exc' must be.*got 404"),
    ],
    ids=["unresolvable", "not-a-type"],
)
@pytest.mark.parametrize("structured", [False, True], ids=["plain", "structured"])
def test_bad_recover_annotation_fails_when_the_app_loads(
    tmp_path, isolated_project_imports, annotation, message, structured
):
    params = "" if structured else "request, "
    hook = "recover_as(recover)" if structured else "recover"
    write_project(
        tmp_path,
        {
            "app/boundary.py": f"""\
from chano import Boundary, PlainTextResponse, recover_as
def recover({params}exc: "{annotation}"): return PlainTextResponse("recovered")
boundary = Boundary(recover=[{hook}])
""",
            "app/route.py": ROUTE,
        },
    )
    with pytest.raises(TypeError, match=message):
        create_app(tmp_path / "app")


@pytest.fixture
def problem_project(tmp_path, isolated_project_imports):
    return project(
        tmp_path,
        {
            "pyproject.toml": f"""
                [project]
                name = "problem-fixture"
                version = "0"
                requires-python = ">=3.13"
                dependencies = ["chano"]

                [tool.uv.sources]
                chano = {{path = {json.dumps(str(REPO_ROOT / "packages/chano"))}}}
            """,
            "app/boundary.py": """
                from typing import Annotated
                from msgspec import Struct
                from chano import (
                    Boundary, Depends, Layout, Query, Request, recover_as, recover_view,
                )
                from chano.status import Forbidden

                class Problem(Struct):
                    error: str
                    ticket: int
                    selected: str | None
                    client: str

                def ticket(request: Request) -> int:
                    request.scope["ticket"] = request.scope.get("ticket", 0) + 1
                    return request.scope["ticket"]

                def guard(case: str = "failure") -> Forbidden | None:
                    if case == "guard":
                        return Forbidden("guard")
                    return None

                def wrong_representation(exc: Exception) -> str:
                    return "not negotiated"

                async def to_problem(
                    exc: Exception,
                    request: Request,
                    number: int = Depends(ticket),
                    client: Annotated[str, Query(alias="client-id")] = "default",
                ) -> Problem:
                    selected = request.representation
                    return Problem(
                        type(exc).__name__, number,
                        selected.media_type if selected else None, client,
                    )

                def error_page(exc):
                    return f"<p>{exc.status_code}</p>"

                def shell(body):
                    return f"<main>{body}</main>"

                boundary = Boundary(
                    guards=[guard], layouts=[Layout(shell)], recover=[
                        recover_as(wrong_representation, when="text/markdown"),
                        recover_as(
                            to_problem,
                            media_type="application/problem+json",
                            when=("Application/JSON; charset=utf-8",),
                        ),
                        recover_view("text/html", error_page),
                    ],
                )
            """,
            "app/items/route.py": """
                from chano import Depends, NotAcceptable, represent_html, represent_json
                from chano.status import Conflict, NotFound
                from app.boundary import ticket

                def html(data: dict) -> str:
                    return "<p>ok</p>"

                def lookup(case: str = "failure") -> Conflict | int:
                    return Conflict("dependency") if case == "dependency" else 123

                @represent_html(html)
                @represent_json
                def GET(
                    limit: int,
                    case: str = "failure",
                    number: int = Depends(ticket),
                    data: int = Depends(lookup),
                ) -> dict | NotFound | NotAcceptable:
                    if case == "crash":
                        raise RuntimeError("boom")
                    if case == "reject":
                        return NotAcceptable("explicit rejection")
                    missing = NotFound("missing", headers={
                        "content-type": "text/plain", "x-reason": "missing",
                    })
                    missing.set_cookie("first", "1")
                    missing.set_cookie("second", "2")
                    return missing
            """,
            "app/plain/route.py": """
                from chano import PlainTextResponse
                from chano.status import NotFound

                def GET() -> PlainTextResponse | NotFound:
                    return NotFound("gone")
            """,
        },
    )


@pytest.mark.parametrize("mode", ["dev", pytest.param("built", marks=pytest.mark.slow)])
def test_structured_error_recovery(problem_project, mode):
    if mode == "dev":
        client = make_client(create_app(problem_project / "app"))
        schema = client("GET", "/openapi.json").json()

        def request(path, accept="application/json"):
            return client("GET", path, headers={"accept": accept})
    else:
        subprocess.run(["uv", "lock"], cwd=problem_project, check=True)
        output = build(problem_project, python=HOST_PYTHON, platform=None)
        schema = json.loads((output / "static/openapi.json").read_bytes())

        def request(path, accept="application/json"):
            route = path.split("?", 1)[0].lstrip("/")
            result = invoke(output, route, path, headers={"accept": accept})
            return httpx.Response(
                result["statusCode"],
                headers=[
                    (k, v) for k, values in result["headers"].items() for v in values
                ],
                content=result["body"],
                request=httpx.Request("GET", f"http://test{path}"),
            )

    for query, status, error in [
        ("limit=10&client-id=web", 404, "NotFound"),
        ("limit=invalid", 422, "RequestValidationError"),
        ("limit=10&case=crash", 500, "RuntimeError"),
        ("limit=10&case=guard", 403, "Forbidden"),
        ("limit=10&case=dependency", 409, "Conflict"),
    ]:
        response = request(f"/items?{query}")
        assert response.status_code == status
        assert response.headers["content-type"] == "application/problem+json"
        assert int(response.headers["content-length"]) == len(response.content)
        assert response.json() == {
            "error": error,
            "ticket": 1,
            "selected": "application/json",
            "client": "web" if status == 404 else "default",
        }
        if status == 404:
            assert response.headers["x-reason"] == "missing"
            assert dict(response.cookies) == {"first": "1", "second": "2"}

    plain = request("/plain")
    assert plain.status_code == 404
    assert plain.headers["content-type"] == "application/problem+json"
    assert plain.json()["selected"] is None

    html = request("/items?limit=10", "text/html")
    assert (html.status_code, html.text) == (404, "<main><p>404</p></main>")
    for rejection in (
        request("/items?limit=10", "image/png"),
        request("/items?limit=10&case=reject"),
    ):
        assert rejection.status_code == 406
        assert rejection.headers["content-type"] == "application/json"
        assert "detail" in rejection.json()
    if mode == "dev":
        missing = request("/unmatched")
        assert missing.status_code == 404
        assert missing.headers["content-type"] == "application/problem+json"
        assert missing.headers["vary"] == "Accept"
        assert missing.json() == {
            "error": "NotFound",
            "ticket": 1,
            "selected": "application/json",
            "client": "default",
        }

    problem_schema = {"schema": {"$ref": "#/components/schemas/Problem"}}
    expected = {
        "application/problem+json": problem_schema,
        "text/html": {"schema": {"type": "string"}},
    }
    responses = schema["paths"]["/items"]["get"]["responses"]
    for status in ("403", "404", "409", "422"):
        assert responses[status]["content"] == expected
    assert set(responses["406"]["content"]) == {"application/json"}
    assert schema["paths"]["/plain"]["get"]["responses"]["404"]["content"] == {
        "application/problem+json": problem_schema,
    }
    assert schema["components"]["schemas"]["Problem"]["properties"]["ticket"] == {
        "type": "integer",
    }


def test_structured_error_recovery_status_override_and_response_passthrough():
    def respond(exc: NotFound | RequestValidationError) -> str | PlainTextResponse:
        if isinstance(exc, NotFound):
            return PlainTextResponse("gone", 410, headers={"x-source": "direct"})
        return "invalid"

    def get(n: int) -> NotFound:
        return NotFound(str(n))

    app = Chano()
    app.add_route(
        "/",
        get,
        ["GET"],
        boundaries=[
            Boundary(
                recover=[
                    recover_as(respond, validation_status=400),
                ]
            )
        ],
    )
    client = make_client(app)
    invalid = client("GET", "/")
    assert (invalid.status_code, invalid.json()) == (400, "invalid")
    direct = client("GET", "/?n=1")
    assert (direct.status_code, direct.text) == (410, "gone")
    assert direct.headers["x-source"] == "direct"
    unmatched = client("GET", "/unmatched", headers={"accept": "text/html"})
    assert (unmatched.status_code, unmatched.text) == (410, "gone")
    invalid_doc = client("GET", "/openapi.json").json()["paths"]["/"]["get"][
        "responses"
    ]
    assert invalid_doc["400"]["content"] == {
        "application/json": {"schema": {"type": "string"}}
    }
