from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chano import Boundary, Chano, create_app
from chano.routing import create_route_app
from tests.helpers import make_client, write_project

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


def test_recovery_covers_method_and_validation_errors_not_wrapper_errors(
    recovering_app,
):
    assert recovering_app("POST", "/admin").json() == {
        "by": "group",
        "error": "405: Method Not Allowed",
    }
    assert recovering_app("GET", "/admin?n=bad").json()["by"] == "group"
    error = recovering_app("GET", "/admin", headers={"x-break": "group"})
    assert error.status_code == 403
    assert error.json() == {"detail": "wrapper refused"}
    assert "x-return" not in error.headers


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
def test_bad_recover_annotation_fails_when_the_app_loads(
    tmp_path, isolated_project_imports, annotation, message
):
    write_project(
        tmp_path,
        {
            "app/boundary.py": f"""\
from chano import Boundary, PlainTextResponse
def recover(request, exc: "{annotation}"): return PlainTextResponse("recovered")
boundary = Boundary(recover=[recover])
""",
            "app/route.py": ROUTE,
        },
    )
    with pytest.raises(TypeError, match=message):
        create_app(tmp_path / "app")
