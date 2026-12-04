import json
import sys
from pathlib import Path
from typing import Annotated, Any

import msgspec
import pytest

from chano import (
    Body,
    Chano,
    ChanoConfig,
    Cookie,
    Depends,
    Header,
    Query,
    Request,
    create_app,
    load_config,
)
from chano.openapi import swagger_html
from chano.routing import create_route_app
from tests.helpers import (
    make_client,
    raw_get,
    write_project,
)


def test_hello_app_http_methods(client):
    assert client("GET", "/").json() == {"message": "Hello from Chano"}
    assert client("GET", "/api/hello?name=jj").json() == {"hello": "jj"}
    head = client("HEAD", "/api/hello")
    assert (head.status_code, head.content) == (200, b"")

    response = client("POST", "/api/hello")
    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD, OPTIONS"
    assert client("GET", "/nope").json() == {"detail": "Not Found"}


@pytest.mark.parametrize("single_route", [False, True], ids=["dev", "deployment"])
@pytest.mark.parametrize("explicit", [False, True], ids=["automatic", "explicit"])
def test_route_options(tmp_path, isolated_project_imports, single_route, explicit):
    route = "def GET(): return 'get'\n"
    if explicit:
        route += "def OPTIONS(): return 'custom'\n"
    write_project(tmp_path, {"app/items/route.py": route})
    app_dir = tmp_path / "app"
    app = create_route_app(app_dir, "items") if single_route else create_app(app_dir)
    client = make_client(app)
    response = client("OPTIONS", "/items")
    if explicit:
        assert response.status_code == 200
        assert response.json() == "custom"
    else:
        assert (response.status_code, response.content) == (204, b"")
        assert response.headers["allow"] == "GET, HEAD, OPTIONS"
    assert client("DELETE", "/items").headers["allow"] == "GET, HEAD, OPTIONS"
    assert client("OPTIONS", "/missing").status_code == 404


def test_public_docs_and_files(client, example_app):
    assert "static file" in client("GET", "/hello.txt").text
    assert raw_get(example_app, "/../pyproject.toml")[0] == 404
    assert raw_get(example_app, "/hello.txt/")[0] == 404
    assert "/openapi.json" in client("GET", "/docs").text
    operation = client("GET", "/openapi.json").json()["paths"]["/api/items/{item_id}"][
        "put"
    ]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert set(operation["responses"]) == {"200", "401", "422"}


def test_project_config_defaults_and_keys(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "x"\n')
    assert load_config(pyproject) == ChanoConfig(
        base_path="", tree_shake=True, include=()
    )

    pyproject.write_text(
        '[tool.chano]\nbase_path = "svc.funcs/x.func.d/"\n'
        'tree_shake = false\ninclude = ["anyio"]\n'
    )
    assert load_config(pyproject) == ChanoConfig(
        base_path="/svc.funcs/x.func.d", tree_shake=False, include=("anyio",)
    )

    with pytest.raises(ValueError, match="invalid base_path"):
        ChanoConfig(base_path="/a\x00b")


@pytest.mark.parametrize(
    ("table", "error"),
    [
        ("base_pth = '/api'", "unknown field `base_pth`"),
        ("base_path = 1", "Expected `str`, got `int`"),
        ("base_path = '/a//b'", "invalid base_path"),
        ("base_path = '/../up'", "invalid base_path"),
        ("base_path = '/{x}'", "invalid base_path"),
        ("base_path = '/a b'", "invalid base_path"),
        ("base_path = '/a%2fb'", "invalid base_path"),
        ("base_path = '/a?b'", "invalid base_path"),
        ("base_path = '/v1/svc.func/'", "invalid base_path"),
        ("tree_shake = 1", "Expected `bool`, got `int`"),
        ("include = 'anyio'", "Expected `array`, got `str`"),
        ("include = [1]", "Expected `str`, got `int`"),
    ],
)
def test_project_config_invalid_chano_table(tmp_path, table, error):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(f"[tool.chano]\n{table}\n")
    with pytest.raises(ValueError, match=error):
        load_config(pyproject)


@pytest.mark.parametrize(
    ("toml", "error"),
    [
        ("tool = true", "`tool` must be a table"),
        ("[tool]\nchano = true", "`tool.chano` must be a table"),
    ],
    ids=["tool-not-table", "tool-chano-not-table"],
)
def test_project_config_invalid_tool_table(tmp_path, toml, error):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(f"{toml}\n")
    with pytest.raises(ValueError, match=rf"invalid \[tool\.chano\] .*{error}"):
        load_config(pyproject)


def test_swagger_html_escapes_title_and_url():
    page = swagger_html("<b>&", '/x"y</script><!--')
    assert "<title>&lt;b&gt;&amp;</title>" in page
    script = page.split("<script>\n", 1)[1].split("\n</script>", 1)[0]
    assert "<" not in script
    assert 'url: "/x\\"y\\u003c/script>\\u003c!--"' in script
    url = script.split("url: ", 1)[1].split(", dom_id", 1)[0]
    assert json.loads(url) == '/x"y</script><!--'


def test_prefixed_dev_routing(prefixed_project, isolated_project_imports):
    # base_path comes from [tool.chano] beside app/, as in `chano dev`.
    app = create_app(prefixed_project / "app", public_dir=prefixed_project / "public")
    client = make_client(app)

    assert client("GET", "/api").json() == {"route": "root"}
    assert client("GET", "/api/users").json() == {"route": "users"}
    assert client("GET", "/api/users/7").json() == {"id": 7, "path": "/api/users/7"}
    assert client("GET", "/api/hello.txt").text == "prefixed static\n"
    assert raw_get(app, "/api/../pyproject.toml")[0] == 404
    assert raw_get(app, "/api/../../pyproject.toml")[0] == 404

    docs = client("GET", "/api/docs").text
    assert "/api/openapi.json" in docs
    schema = client("GET", "/api/openapi.json").json()
    assert set(schema["paths"]) == {"/api", "/api/users", "/api/users/{id}"}

    # Outside the prefix (or on its trailing-slash root): Chano's JSON 404.
    for path in ["/", "/api/", "/users", "/hello.txt", "/apiary/hello.txt", "/docs"]:
        response = client("GET", path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "Not Found"}

    # An explicit base_path overrides the config.
    plain = make_client(create_app(prefixed_project / "app", base_path=""))
    assert plain("GET", "/users").json() == {"route": "users"}


def test_root_path_reconstruction(prefixed_project, isolated_project_imports):
    app = create_app(prefixed_project / "app")

    # What vercel-runtime's prefix strip produces for both /api and /api/.
    assert make_client(app, "/api")("GET", "/").json() == {"route": "root"}
    # Without a strip, /api/ is a literal miss.
    miss = make_client(app, "")("GET", "/api/")
    assert miss.status_code == 404
    assert miss.json() == {"detail": "Not Found"}
    assert make_client(app, "/api")("GET", "/users").json() == {"route": "users"}
    assert make_client(app, "/api/")("GET", "/users/3").json() == {
        "id": 3,
        "path": "/api/users/3",
    }
    # No startswith check: a stripped path may itself begin with the prefix.
    miss = make_client(app, "/api")("GET", "/apiary")
    assert miss.status_code == 404
    assert miss.json() == {"detail": "Not Found"}
    response = make_client(app, "/api")("GET", "/api/users")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}

    route_app = create_route_app(prefixed_project / "app", "api/users/[id]")
    route_client = make_client(route_app, "/api")
    assert route_client("GET", "/users/3").json() == {"id": 3, "path": "/api/users/3"}
    for path in ("/", "/api/users/3", "/apiary/x"):
        response = route_client("GET", path)
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}


def test_dev_routing_priority(tmp_path, isolated_project_imports):
    project = tmp_path / "catchall"
    write_project(
        project,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"\n',
            "app/item__/route.py": ("def GET(item: str):\n    return {'item': item}\n"),
            "app/docs/route.py": "def POST():\n    return {'route': 'docs'}\n",
            "app/users/route.py": "def GET():\n    return {'route': 'users'}\n",
            "public/hello.txt": "static\n",
            "public/users": "shadowed\n",
        },
    )
    (project / "public" / "loop").symlink_to(project / "public" / "loop")
    app = create_app(project / "app", public_dir=project / "public")
    client = make_client(app)

    # The filesystem check and docs rewrite run before dynamic routes.
    assert client("GET", "/api/hello.txt").text == "static\n"
    assert client("HEAD", "/api/hello.txt").content == b""
    assert client("GET", "/api/openapi.json").json()["openapi"] == "3.1.0"
    assert "swagger" in client("GET", "/api/docs.html").text.lower()
    # Literal routes still run, ahead of files and docs, like a static-path
    # function in the filesystem check: GET /api/docs is that function's 405.
    assert client("GET", "/api/users").json() == {"route": "users"}
    assert client("POST", "/api/docs").json() == {"route": "docs"}
    response = client("GET", "/api/docs")
    assert response.status_code == 405
    assert response.headers["allow"] == "OPTIONS, POST"
    # Anything else falls through to the catch-all.
    assert client("GET", "/api/a/b").json() == {"item": "a/b"}
    assert client("POST", "/api/a").headers["allow"] == "GET, HEAD, OPTIONS"

    # Directory-style, looping and traversing paths are not files.
    for path in ["/api/hello.txt/", "/api/loop", "/api/../pyproject.toml"]:
        status, body = raw_get(app, path)
        assert status == 200, path
        assert json.loads(body) == {"item": path.removeprefix("/api/")}

    plain = create_app(project / "app", public_dir=project / "public", base_path="")
    for path in ["/hello.txt/", "/loop", "/../pyproject.toml", "/a\x00b"]:
        assert raw_get(plain, path)[0] == 200, path
    assert raw_get(plain, "/hello.txt")[1] == b"static\n"


def test_dev_docs_precedence(tmp_path, isolated_project_imports):
    project = tmp_path / "docsfiles"
    write_project(
        project,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"\n',
            "app/item__/route.py": (
                "def GET(item: str):\n    return {'get': item}\n\n"
                "def POST(item: str):\n    return {'post': item}\n"
            ),
            "public/docs": "static docs\n",
            "public/docs.html": "stale docs\n",
            "public/openapi.json": "{}\n",
        },
    )
    app = create_app(project / "app", public_dir=project / "public")
    client = make_client(app)
    swagger_url = "/api/openapi.json"

    # public/docs is found by the filesystem check, before the docs rewrite;
    # the generated docs.html and openapi.json overwrite their public/ copies.
    assert client("GET", "/api/docs").text == "static docs\n"
    assert swagger_url in client("GET", "/api/docs.html").text
    assert client("GET", "/api/openapi.json").json()["openapi"] == "3.1.0"
    assert client("HEAD", "/api/docs.html").content == b""

    for path in ["/api/docs", "/api/docs.html", "/api/openapi.json"]:
        response = client("POST", path)
        assert response.status_code == 405, path
        assert response.headers["allow"] == "GET, HEAD"
    assert client("POST", "/api/other").json() == {"post": "other"}

    # Without public/docs, /api/docs is the generated Swagger UI.
    bare = make_client(create_app(project / "app"))
    assert swagger_url in bare("GET", "/api/docs").text
    assert bare("POST", "/api/docs").headers["allow"] == "GET, HEAD"
    assert bare("POST", "/api/a/b").json() == {"post": "a/b"}


def logging_segment(log: Path, name: str) -> str:
    """Source for a segment file that appends ``name`` to ``log`` when run."""
    return (
        f"NAME = {name!r}\n"
        f"with open({str(log)!r}, 'a') as f:\n"
        "    f.write(NAME + '\\n')\n"
    )


@pytest.mark.parametrize(
    "marker",
    [Query, Header, Cookie, Body],
    ids=["Query", "Header", "Cookie", "Body"],
)
def test_markers_require_annotated(marker):
    def bad(value: Any = marker()):  # noqa: B008
        return value

    app = Chano()
    with pytest.raises(TypeError, match="must be placed inside Annotated"):
        app.add_route("/", bad, methods=["GET"])


def test_query_rejects_positional_argument():
    query_fn: Any = Query
    with pytest.raises(TypeError, match="positional"):
        query_fn(10)


def test_annotated_query_meta_with_default():
    app = Chano()

    def search(limit: Annotated[int, msgspec.Meta(lt=100), Query()] = 10):
        return {"limit": limit}

    app.add_route("/items", search, methods=["GET"])
    client = make_client(app)

    assert client("GET", "/items").json() == {"limit": 10}
    assert client("GET", "/items?limit=42").json() == {"limit": 42}
    assert client("GET", "/items?limit=100").status_code == 422


type _QueryTags = list[str]


def test_list_query_unions_and_type_aliases():
    from typing import Optional

    app = Chano()

    def union_pipe(tags: Annotated[list[str] | None, Query()] = None):
        return {"tags": tags}

    def union_optional(tags: Optional[list[str]] = None):  # noqa: UP045
        return {"tags": tags}

    def alias_direct(tags: _QueryTags):
        return {"tags": tags}

    def alias_optional(tags: Annotated[_QueryTags | None, Query()] = None):
        return {"tags": tags}

    app.add_route("/pipe", union_pipe, methods=["GET"])
    app.add_route("/optional", union_optional, methods=["GET"])
    app.add_route("/alias", alias_direct, methods=["GET"])
    app.add_route("/alias-opt", alias_optional, methods=["GET"])
    client = make_client(app)

    for path in ("/pipe", "/optional", "/alias", "/alias-opt"):
        resp = client("GET", f"{path}?tags=a&tags=b")
        assert resp.status_code == 200, (path, resp.text)
        assert resp.json() == {"tags": ["a", "b"]}

        single = client("GET", f"{path}?tags=only")
        assert single.status_code == 200, (path, single.text)
        assert single.json() == {"tags": ["only"]}

    for path in ("/pipe", "/optional", "/alias-opt"):
        absent = client("GET", path)
        assert absent.status_code == 200
        assert absent.json() == {"tags": None}

    def dep_q(q: str) -> str:
        return q

    def mixed(
        q: Annotated[str | list[str], Query()],
        from_dep: str = Depends(dep_q),
    ):
        return [q, from_dep]

    app.add_route("/mixed", mixed, methods=["GET"])
    mixed_resp = client("GET", "/mixed?q=a")
    assert mixed_resp.status_code == 200
    assert mixed_resp.json() == ["a", "a"]

    openapi_resp = client("GET", "/openapi.json")
    assert openapi_resp.status_code == 200
    assert "/mixed" in openapi_resp.json()["paths"]


@pytest.mark.parametrize(
    "raw_body",
    [b"{bad", b"[1, 2]", b"null"],
    ids=["malformed-json", "json-array", "json-null"],
)
def test_embedded_body_malformed_or_non_object_json(raw_body):
    app = Chano()

    def create(
        name: Annotated[str, Body()],
        count: Annotated[int, Body()],
    ):
        return {"name": name, "count": count}

    app.add_route("/items", create, methods=["POST"])
    client = make_client(app)

    resp = client(
        "POST",
        "/items",
        content=raw_body,
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert len(detail) == 1, detail
    assert detail[0]["loc"] == ["body"]


def test_embedded_body_empty_reports_missing_fields():
    app = Chano()

    def create(
        name: Annotated[str, Body()],
        count: Annotated[int, Body()],
    ):
        return {"name": name, "count": count}

    app.add_route("/items", create, methods=["POST"])
    client = make_client(app)

    empty = client("POST", "/items", content=b"")
    assert empty.status_code == 422
    assert empty.json()["detail"] == [
        {"loc": ["body", "name"], "msg": "Field required"},
        {"loc": ["body", "count"], "msg": "Field required"},
    ]


def _write_view_route(project, parameter, outcome, payload):
    write_project(
        project,
        {
            "app/items/route.py": f"""\
from collections.abc import Sequence
from typing import Annotated, Any
from chano import represent_html
from chano.status import OK, Created, NoContent

type Node[T] = list[Node[T]] | T

def render(value: {parameter}) -> str:
    return str(value)

@represent_html(render)
def GET() -> {outcome}:
    return OK({payload})
"""
        },
    )


@pytest.mark.parametrize(
    "parameter,outcome",
    [
        ("str", "OK[str] | Created[int]"),
        ("Annotated[str, 'view']", "Annotated[OK[int], 'result']"),
        ("list[int]", "OK[list[str]]"),
        ("Node[str]", "OK[Node[int]]"),
        ("Sequence[str]", "OK[tuple[str, int]]"),
        ("Sequence[str]", "OK[tuple[int, ...]]"),
    ],
)
def test_incompatible_html_view_names_route_and_renderer(
    tmp_path, isolated_project_imports, parameter, outcome
):
    _write_view_route(tmp_path, parameter, outcome, "1")
    with pytest.raises(TypeError) as error:
        create_app(tmp_path / "app")
    assert "items/route.py" in str(error.value)
    assert "render" in str(error.value)


@pytest.mark.parametrize(
    "parameter,outcome,payload,html",
    [
        ("Sequence[str]", "OK[tuple[str, ...]]", "('a', 'b')", "('a', 'b')"),
        ("Sequence[int]", "OK[list[int]] | NoContent", "[1]", "[1]"),
        ("Node[int]", "OK[Node[int]]", "[1, [2]]", "[1, [2]]"),
        ("int | str", "OK[int] | Created[str]", "42", "42"),
        ("Any", "OK[int]", "7", "7"),
        ("int", "OK[Any]", "3", "3"),
        ("int", "OK[bool]", "True", "True"),
    ],
)
def test_compatible_view_renders_the_payload(
    tmp_path, isolated_project_imports, parameter, outcome, payload, html
):
    _write_view_route(tmp_path, parameter, outcome, payload)
    client = make_client(create_route_app(tmp_path / "app", "items"))
    assert client("GET", "/items", headers={"accept": "text/html"}).text == html


def test_create_bundle_app(tmp_path: Path, isolated_project_imports: None):
    from chano import CrossOrigin
    from chano.responses import ASSET_MANIFEST_FILE
    from chano.routing import create_bundle_app

    class TextBodyDecoder:
        media_type = "text/plain"

        async def decode(self, request: Request, annotation: Any) -> Any:
            return (await request.body()).decode("utf-8")

    project = tmp_path / "bundled_app"
    write_project(
        project,
        {
            "pyproject.toml": (
                '[project]\nname = "bundled-app"\nversion = "0"\n\n'
                '[tool.chano]\nbase_path = "/v1"\n'
            ),
            ASSET_MANIFEST_FILE: json.dumps({"app.css": "abc12345"}),
            "app/_console/boundary.py": (
                "from chano import Boundary, Bundle, CrossOrigin\n"
                "async def add_header(request, call_next):\n"
                "    resp = await call_next(request)\n"
                "    resp.headers['x-console'] = '1'\n"
                "    return resp\n"
                "boundary = Boundary(\n"
                "    wrap=[add_header],\n"
                "    cross_origin=CrossOrigin.allow_all(),\n"
                "    bundle=Bundle(memory=1024),\n"
                ")\n"
            ),
            "app/_console/items/new/route.py": (
                "from chano import static_url\n"
                "def GET():\n"
                "    return {'route': 'new', 'css': static_url('app.css')}\n"
            ),
            "app/_console/items/item_id_/route.py": (
                "from typing import Annotated\n"
                "from chano import Body\n"
                "def GET(item_id: str):\n"
                "    return {'item_id': item_id}\n"
                "def POST(\n"
                "    item_id: str,\n"
                "    note: Annotated[str, Body(media_types=['text/plain'])],\n"
                "):\n"
                "    return {'item_id': item_id, 'note': note}\n"
            ),
            "app/outside/route.py": "def GET():\n    return {'outside': True}\n",
        },
    )

    app_dir = project / "app"
    app = create_bundle_app(
        app_dir,
        ("v1/items/[item_id]", "v1/items/new"),
        body_decoders=[TextBodyDecoder()],
        cross_origin=CrossOrigin(),
    )
    client = make_client(app)

    # Static route wins over dynamic route regardless of argument order.
    r_new = client("GET", "/v1/items/new")
    assert r_new.status_code == 200
    assert r_new.headers["x-console"] == "1"
    assert r_new.json() == {"route": "new", "css": "/app.css?v=abc12345"}

    r_item = client("GET", "/v1/items/42")
    assert r_item.status_code == 200
    assert r_item.headers["x-console"] == "1"
    assert r_item.json() == {"item_id": "42"}

    # Preserves body_decoders and boundary cross_origin.
    r_post = client(
        "POST",
        "/v1/items/42",
        content=b"hello",
        headers={"content-type": "text/plain", "sec-fetch-site": "cross-site"},
    )
    assert r_post.status_code == 200
    assert r_post.json() == {"item_id": "42", "note": "hello"}

    # Paths outside the bundle return 404.
    assert client("GET", "/v1/outside").status_code == 404
    assert client("GET", "/v1/docs").status_code == 404
    assert client("GET", "/items/new").status_code == 404

    with pytest.raises(LookupError, match="v1/missing"):
        create_bundle_app(app_dir, ("v1/items/new", "v1/missing"))
    with pytest.raises(ValueError, match="at least one"):
        create_bundle_app(app_dir, ())
    with pytest.raises(TypeError):
        create_bundle_app(app_dir, "v1/items/new")


def test_relative_imports_share_app_state_across_routes(
    tmp_path, isolated_project_imports
):
    write_project(
        tmp_path,
        {
            "app/incidents/views.py": "messages = []",
            "app/incidents/route.py": """\
from .views import messages
def POST(text: str):
    messages.append(text)
    return len(messages)
""",
            "app/incidents/feed/route.py": """\
from ..views import messages
def GET(): return messages
""",
        },
    )
    client = make_client(create_app(tmp_path / "app"))
    assert client("POST", "/incidents?text=outage").json() == 1
    assert client("GET", "/incidents/feed").json() == ["outage"]


def test_colocated_import_before_app_loads(
    tmp_path, isolated_project_imports, monkeypatch
):
    import importlib

    project = tmp_path / "proj"
    write_project(
        project,
        {
            "app/incidents/views.py": (
                'LABEL = "original"\n\ndef title() -> str:\n    return LABEL\n'
            ),
            "app/incidents/route.py": (
                "from .views import title\n\n"
                'def GET():\n    return {"title": title()}\n'
            ),
        },
    )

    for name in [k for k in sys.modules if k == "app" or k.startswith("app.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(
        sys,
        "path",
        [str(project), *(p for p in sys.path if not (Path(p) / "app").is_dir())],
    )
    views = importlib.import_module("app.incidents.views")

    app = create_app(project / "app")
    client = make_client(app)
    assert client("GET", "/incidents").json() == {"title": "original"}

    monkeypatch.setattr(views, "LABEL", "patched-before")
    assert client("GET", "/incidents").json() == {"title": "patched-before"}


def test_colocated_user_init_py_runs(tmp_path, isolated_project_imports):
    log = tmp_path / "init.log"
    write_project(
        tmp_path,
        {
            "app/__init__.py": logging_segment(log, "root"),
            "app/incidents/__init__.py": logging_segment(log, "incidents"),
            "app/incidents/views.py": 'VALUE = "ok"\n',
            "app/incidents/route.py": (
                'from .views import VALUE\n\ndef GET():\n    return {"value": VALUE}\n'
            ),
            "app/incidents/detail/route.py": (
                "from ..views import VALUE\n\n"
                'def GET():\n    return {"detail": VALUE}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    client = make_client(app)
    assert client("GET", "/incidents").json() == {"value": "ok"}
    assert client("GET", "/incidents/detail").json() == {"detail": "ok"}
    assert log.read_text().split() == ["root", "incidents"]


def test_colocated_failed_import_retries(tmp_path, isolated_project_imports):
    flag = tmp_path / "allow"
    write_project(
        tmp_path,
        {
            "app/flaky/route.py": (
                "from pathlib import Path\n\n"
                f"if not Path({str(flag)!r}).exists():\n"
                "    raise RuntimeError('flaky boom')\n\n"
                'def GET():\n    return {"ok": True}\n'
            ),
        },
    )

    with pytest.raises(RuntimeError, match="flaky boom"):
        create_app(tmp_path / "app")
    flag.write_text("go")
    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/flaky").json() == {"ok": True}


def test_colocated_stem_non_package_dir_keeps_relative_imports(
    tmp_path, isolated_project_imports
):
    write_project(
        tmp_path,
        {
            "app/views.py": 'LABEL = "from-views"\n',
            "app/route.py": (
                'from .views import LABEL\n\ndef GET():\n    return {"label": LABEL}\n'
            ),
            "app/route/assets.txt": "not a package\n",
        },
    )

    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/").json() == {"label": "from-views"}


def test_create_resolved_app_matches_discovered_route_and_bundle(
    tmp_path: Path, isolated_project_imports: None
):
    from chano.responses import ASSET_MANIFEST_FILE
    from chano.routing import create_bundle_app, create_resolved_app

    project = tmp_path / "resolved-parity"
    write_project(
        project,
        {
            "pyproject.toml": (
                '[project]\nname = "resolved-parity"\nversion = "0"\n\n'
                '[tool.chano]\nbase_path = "/v1"\n'
            ),
            ASSET_MANIFEST_FILE: json.dumps({"app.css": "deadbeef"}),
            "app/boundary.py": (
                "from chano import Boundary\n"
                "async def add_root(request, call_next):\n"
                "    resp = await call_next(request)\n"
                '    resp.headers["x-root"] = "1"\n'
                "    return resp\n"
                "boundary = Boundary(wrap=[add_root])\n"
            ),
            "app/_console/boundary.py": (
                "from chano import Boundary\n"
                "async def add_console(request, call_next):\n"
                "    resp = await call_next(request)\n"
                '    resp.headers["x-console"] = "1"\n'
                "    return resp\n"
                "boundary = Boundary(wrap=[add_console], bundle=True)\n"
            ),
            "app/_console/items/new/route.py": (
                "from chano import static_url\n"
                "def GET():\n"
                '    return {"route": "new", "css": static_url("app.css")}\n'
            ),
            "app/_console/items/item_id_/route.py": (
                "def GET(item_id: str):\n"
                '    return {"item_id": item_id}\n'
                "def POST(item_id: str):\n"
                '    return {"updated": item_id}\n'
            ),
            "app/_console/files/path__/route.py": (
                'def GET(path: str):\n    return {"path": path}\n'
            ),
            "app/outside/route.py": 'def GET():\n    return {"outside": True}\n',
        },
    )

    app_dir = project / "app"

    # Single-route parity
    discovered_single = create_route_app(app_dir, "v1/items/[item_id]")
    resolved_single = create_resolved_app(
        app_dir,
        routes=[
            {
                "url_path": "/v1/items/{item_id}",
                "function": "v1/items/[item_id]",
                "file": "_console/items/item_id_/route.py",
                "boundaries": ["boundary.py", "_console/boundary.py"],
            }
        ],
        base_path="/v1",
    )
    for app in [discovered_single, resolved_single]:
        client = make_client(app)
        item = client("GET", "/v1/items/42")
        assert item.json() == {"item_id": "42"}
        assert item.headers["x-root"] == item.headers["x-console"] == "1"
        assert client("GET", "/v1/outside").status_code == 404

    # The manifest and discovered bundle serve the same public addresses.
    discovered_bundle = create_bundle_app(
        app_dir,
        ("v1/files/[...path]", "v1/items/[item_id]", "v1/items/new"),
    )
    resolved_bundle = create_resolved_app(
        app_dir,
        routes=[
            {
                "url_path": "/v1/items/new",
                "function": "v1/items/new",
                "file": "_console/items/new/route.py",
                "boundaries": ["boundary.py", "_console/boundary.py"],
            },
            {
                "url_path": "/v1/items/{item_id}",
                "function": "v1/items/[item_id]",
                "file": "_console/items/item_id_/route.py",
                "boundaries": ["boundary.py", "_console/boundary.py"],
            },
            {
                "url_path": "/v1/files/{path:path}",
                "function": "v1/files/[...path]",
                "file": "_console/files/path__/route.py",
                "boundaries": ["boundary.py", "_console/boundary.py"],
            },
        ],
        base_path="/v1",
    )
    for app in [discovered_bundle, resolved_bundle]:
        client = make_client(app)
        assert client("GET", "/v1/items/new").json() == {
            "route": "new",
            "css": "/app.css?v=deadbeef",
        }
        assert client("POST", "/v1/items/99").json() == {"updated": "99"}
        assert client("GET", "/v1/files/a/b/c").json() == {"path": "a/b/c"}
        assert client("GET", "/v1/outside").status_code == 404


def test_resolved_function_does_not_load_broken_sibling(
    tmp_path: Path, isolated_project_imports: None
):
    from chano.routing import create_resolved_app

    write_project(
        tmp_path,
        {
            "app/boundary.py": (
                "from chano import Boundary\n"
                "async def add_root(request, call_next):\n"
                "    resp = await call_next(request)\n"
                '    resp.headers["x-root"] = "yes"\n'
                "    return resp\n"
                "boundary = Boundary(wrap=[add_root])\n"
            ),
            "app/ok/route.py": 'def GET():\n    return {"ok": True}\n',
            "app/broken/boundary.py": 'raise RuntimeError("sibling must not load")\n',
            "app/broken/route.py": 'def GET():\n    return {"broken": True}\n',
        },
    )

    app = create_resolved_app(
        tmp_path / "app",
        routes=[
            {
                "url_path": "/ok",
                "function": "ok",
                "file": "ok/route.py",
                "boundaries": ["boundary.py"],
            }
        ],
        base_path="",
    )
    resp = make_client(app)("GET", "/ok")
    assert resp.status_code == 200
    assert resp.headers["x-root"] == "yes"
    assert resp.json() == {"ok": True}


def test_create_resolved_app_rejects_invalid_paths(
    tmp_path: Path, isolated_project_imports: None
):
    from chano.routing import create_resolved_app

    write_project(
        tmp_path,
        {
            "app/ok/route.py": 'def GET():\n    return {"ok": True}\n',
        },
    )

    for bad_file in ("", "/abs/route.py", "../escape/route.py"):
        with pytest.raises(ValueError, match="relative POSIX path"):
            create_resolved_app(
                tmp_path / "app",
                routes=[
                    {
                        "url_path": "/ok",
                        "function": "ok",
                        "file": bad_file,
                        "boundaries": [],
                    }
                ],
                base_path="",
            )


def test_create_resolved_app_reads_manifest_beside_symlinked_app_dir(
    tmp_path: Path, isolated_project_imports: None
):
    from chano.responses import ASSET_MANIFEST_FILE
    from chano.routing import create_resolved_app

    target_root = tmp_path / "target"
    write_project(
        target_root,
        {
            "app/items/route.py": (
                "from chano import static_url\n\n"
                'def GET():\n    return {"css": static_url("app.css")}\n'
            ),
        },
    )
    project = tmp_path / "project"
    write_project(
        project,
        {
            ASSET_MANIFEST_FILE: json.dumps({"app.css": "12345678"}),
        },
    )
    (project / "app").symlink_to(target_root / "app")

    app = create_resolved_app(
        project / "app",
        routes=[
            {
                "url_path": "/items",
                "function": "items",
                "file": "items/route.py",
                "boundaries": [],
            }
        ],
        base_path="",
    )
    assert make_client(app)("GET", "/items").json() == {"css": "/app.css?v=12345678"}


def test_colocated_second_app_binds_over_prior_regular_package(
    tmp_path, isolated_project_imports
):
    proj1 = tmp_path / "proj1"
    proj2 = tmp_path / "proj2"
    write_project(
        proj1,
        {
            "app/__init__.py": "",
            "app/views.py": 'VERSION = "one"\n',
            "app/route.py": (
                'from .views import VERSION\n\ndef GET():\n    return {"v": VERSION}\n'
            ),
        },
    )
    write_project(
        proj2,
        {
            "app/views.py": 'VERSION = "two"\n',
            "app/key_/route.py": (
                "from app.views import VERSION\n\n"
                'def GET(key: str):\n    return {"key": key, "v": VERSION}\n'
            ),
        },
    )

    app1 = create_app(proj1 / "app")
    assert make_client(app1)("GET", "/").json() == {"v": "one"}

    app2 = create_app(proj2 / "app")
    assert make_client(app2)("GET", "/abc").json() == {"key": "abc", "v": "two"}
    assert make_client(app1)("GET", "/").json() == {"v": "one"}


def test_repeated_path_parameter_is_rejected_with_its_name():
    with pytest.raises(ValueError, match=r"'/a/\{id\}/b/\{id\}' repeats.*'id'"):
        Chano().add_route("/a/{id}/b/{id}", lambda id: id, methods=["GET"])


@pytest.mark.parametrize("phase", ["startup", "shutdown"])
def test_failing_lifespan_hook_reports_failure_to_the_server(phase, capsys):
    import asyncio

    async def ok() -> None:
        return None

    async def broken() -> None:
        raise RuntimeError("database unreachable")

    app = Chano()
    app.on_startup(broken if phase == "startup" else ok)
    app.on_shutdown(broken)
    incoming = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return incoming.pop(0)

    async def send(message: Any) -> None:
        sent.append(dict(message))

    asyncio.run(app({"type": "lifespan"}, receive, send))

    assert sent[-1] == {
        "type": f"lifespan.{phase}.failed",
        "message": "RuntimeError: database unreachable",
    }
    assert [m["type"] for m in sent[:-1]] == (
        [] if phase == "startup" else ["lifespan.startup.complete"]
    )
    assert "database unreachable" in capsys.readouterr().err
