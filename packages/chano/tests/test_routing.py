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
    create_route_app,
    load_config,
)
from chano.config import normalize_base_path
from chano.openapi import swagger_html
from chano.routing import discover_routes, load_module
from tests.helpers import (
    AUTH,
    make_client,
    raw_get,
    write_project,
)


# @lat: [[tests#Routes and parameters]]
def test_routes_and_parameters(client):
    assert client("GET", "/").json() == {"message": "Hello from Chano"}
    assert client("GET", "/api/hello?name=jj").json() == {"hello": "jj"}
    assert client("GET", "/api/items/7?verbose=true").json() == {
        "item_id": 7,
        "verbose": True,
    }
    assert client("HEAD", "/api/hello").content == b""

    response = client("POST", "/api/hello")
    assert response.status_code == 405
    assert response.headers["allow"] == "GET"
    assert client("GET", "/nope").json() == {"detail": "Not Found"}


# @lat: [[tests#Validation errors]]
def test_validation_errors(client):
    response = client("GET", "/api/items/nope")
    assert response.status_code == 422
    assert response.json() == {
        "detail": [{"loc": ["path", "item_id"], "msg": "Expected `int`, got `str`"}]
    }

    response = client("PUT", "/api/items/7", json={"name": "x"}, headers=AUTH)
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {"loc": ["body"], "msg": "Object missing required field `price`"}
    ]

    # Constraints declared with msgspec.Meta are enforced, with a path.
    item = {"name": "x", "price": -1}
    response = client("PUT", "/api/items/7", json=item, headers=AUTH)
    assert response.json()["detail"] == [
        {"loc": ["body", "price"], "msg": "Expected `float` > 0.0"}
    ]

    response = client(
        "PUT",
        "/api/items/7",
        content=b"{nope",
        headers={**AUTH, "content-type": "application/json"},
    )
    assert response.status_code == 422
    assert "malformed" in response.json()["detail"][0]["msg"]

    response = client("PUT", "/api/items/7", headers=AUTH)
    assert response.json()["detail"] == [{"loc": ["body"], "msg": "Field required"}]


# @lat: [[tests#Body and dependencies]]
def test_body_and_dependencies(client):
    item = {"name": "x", "price": 1.5}
    assert client("PUT", "/api/items/7", json=item, headers=AUTH).json() == item

    response = client("PUT", "/api/items/7", json=item)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"

    headers = {"Authorization": "Bearer wrong"}
    response = client("PUT", "/api/items/7", json=item, headers=headers)
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


# @lat: [[tests#Dev docs and static files]]
def test_dev_docs_and_static_files(client, example_app):
    assert "static file" in client("GET", "/hello.txt").text
    assert raw_get(example_app, "/../pyproject.toml")[0] == 404
    assert raw_get(example_app, "/hello.txt/")[0] == 404
    assert "swagger" in client("GET", "/docs").text.lower()

    schema = client("GET", "/openapi.json").json()
    put = schema["paths"]["/api/items/{item_id}"]["put"]
    assert put["summary"] == "Replace an item. Requires `Authorization: Bearer secret`."
    # The bearer credential is a security scheme, not a header parameter.
    assert [(p["name"], p["in"]) for p in put["parameters"]] == [("item_id", "path")]
    assert put["security"] == [{"HTTPBearer": []}]
    assert schema["components"]["securitySchemes"] == {
        "HTTPBearer": {"type": "http", "scheme": "bearer"}
    }
    assert list(put["responses"]) == ["200", "401", "422"]
    assert put["responses"]["401"] == {
        "description": "Unauthorized",
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/ErrorDetail"}}
        },
    }
    assert "security" not in schema["paths"]["/api/items/{item_id}"]["get"]
    ref = {"$ref": "#/components/schemas/Item"}
    assert put["requestBody"]["content"]["application/json"]["schema"] == ref
    assert put["responses"]["200"]["content"]["application/json"]["schema"] == ref
    properties = schema["components"]["schemas"]["Item"]["properties"]
    assert properties["price"] == {"type": "number", "exclusiveMinimum": 0}
    verbose = schema["paths"]["/api/items/{item_id}"]["get"]["parameters"][1]
    assert verbose == {
        "name": "verbose",
        "in": "query",
        "required": False,
        "schema": {"type": "boolean"},
    }


# @lat: [[tests#Project config#Defaults and keys]]
def test_project_config_defaults_and_keys(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "x"\n')
    assert load_config(pyproject) == ChanoConfig(
        base_path="", tree_shake=True, include=()
    )

    pyproject.write_text(
        '[tool.chano]\nbase_path = "api/"\ntree_shake = false\ninclude = ["anyio"]\n'
    )
    assert load_config(pyproject) == ChanoConfig(
        base_path="/api", tree_shake=False, include=("anyio",)
    )

    with pytest.raises(ValueError, match="invalid base_path"):
        ChanoConfig(base_path="/a\x00b")
    # functions/svc.func would be read as a function, not a directory.
    with pytest.raises(ValueError, match="invalid base_path"):
        normalize_base_path("/svc.func")
    assert normalize_base_path("/svc.funcs/x.func.d") == "/svc.funcs/x.func.d"


# @lat: [[tests#Project config#Base path normalization]]
@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("", ""),
        ("/", ""),
        ("/api/", "/api"),
        ("/api", "/api"),
        ("/v1/api", "/v1/api"),
        ("/v1+/a-b_c.d~e!,;=@", "/v1+/a-b_c.d~e!,;=@"),
    ],
)
def test_project_config_base_path_normalization(raw, normalized):
    assert ChanoConfig(base_path=raw).base_path == normalized


# @lat: [[tests#Project config#Invalid tool.chano table]]
@pytest.mark.parametrize(
    ("table", "error"),
    [
        ("base_pth = '/api'", "unknown field `base_pth`"),
        ("base_path = 1", "Expected `str`, got `int`"),
        ("base_path = '/a//b'", "invalid base_path"),
        ("base_path = '/../up'", "invalid base_path"),
        ("base_path = '/{x}'", "invalid base_path"),
        ("base_path = '/a/./b'", "invalid base_path"),
        ("base_path = '/a\\u0000b'", "invalid base_path"),
        ("base_path = '/a\\nb'", "invalid base_path"),
        ("base_path = '/a\\u007fb'", "invalid base_path"),
        ("base_path = '/a b'", "invalid base_path"),
        ("base_path = '/a%2fb'", "invalid base_path"),
        ("base_path = '/a\"b'", "invalid base_path"),
        ('base_path = "/a\'b"', "invalid base_path"),
        ("base_path = '/a\\\\b'", "invalid base_path"),
        ("base_path = '/<script>'", "invalid base_path"),
        ("base_path = '/a?b'", "invalid base_path"),
        ("base_path = '/a#b'", "invalid base_path"),
        ("base_path = '/$1'", "invalid base_path"),
        ("base_path = '/caf\u00e9'", "invalid base_path"),
        ("base_path = '/svc.func'", "invalid base_path"),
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


# @lat: [[tests#Project config#Invalid tool table]]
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


# @lat: [[tests#Prefixed dev routing]]
def test_prefixed_dev_routing(prefixed_project, isolated_project_imports):
    # base_path comes from [tool.chano] beside app/, as in `chano dev`.
    app = create_app(prefixed_project / "app", public_dir=prefixed_project / "public")
    assert app.base_path == "/api"
    client = make_client(app)

    assert client("GET", "/api").json() == {"route": "root"}
    assert client("GET", "/api/users").json() == {"route": "users"}
    assert client("GET", "/api/users/7").json() == {"id": 7, "path": "/api/users/7"}
    assert client("GET", "/api/hello.txt").text == "prefixed static\n"
    assert raw_get(app, "/api/../pyproject.toml")[0] == 404
    assert raw_get(app, "/api/../../pyproject.toml")[0] == 404

    docs = client("GET", "/api/docs").text
    assert docs == swagger_html("Chano", "/api/openapi.json")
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


# @lat: [[tests#Root path reconstruction#Request path joining]]
@pytest.mark.parametrize(
    ("scope", "full"),
    [
        ({"path": "/", "root_path": ""}, "/"),
        ({"path": "/api/users", "root_path": ""}, "/api/users"),
        ({"path": "/", "root_path": "/api"}, "/api"),
        ({"path": "/", "root_path": "/api/"}, "/api"),
        ({"path": "/users", "root_path": "/api"}, "/api/users"),
        ({"path": "/apiary", "root_path": "/api"}, "/api/apiary"),
        ({"path": "/api/users", "root_path": "/api"}, "/api/api/users"),
        ({"path": "/x"}, "/x"),
    ],
)
def test_request_path_reconstruction(scope, full):
    async def receive():
        return {"type": "http.request"}

    assert Request(scope, receive).path == full


# @lat: [[tests#Root path reconstruction#Routing with root_path]]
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


# @lat: [[tests#Dev routing priority]]
def test_dev_routing_priority(tmp_path, isolated_project_imports):
    project = tmp_path / "catchall"
    write_project(
        project,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"\n',
            "app/[...item]/route.py": (
                "def GET(item: str):\n    return {'item': item}\n"
            ),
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
    assert response.headers["allow"] == "POST"
    # Anything else falls through to the catch-all.
    assert client("GET", "/api/a/b").json() == {"item": "a/b"}
    assert client("POST", "/api/a").headers["allow"] == "GET"

    # Directory-style, looping and traversing paths are not files.
    for path in ["/api/hello.txt/", "/api/loop", "/api/../pyproject.toml"]:
        status, body = raw_get(app, path)
        assert status == 200, path
        assert json.loads(body) == {"item": path.removeprefix("/api/")}

    plain = create_app(project / "app", public_dir=project / "public", base_path="")
    for path in ["/hello.txt/", "/loop", "/../pyproject.toml", "/a\x00b"]:
        assert raw_get(plain, path)[0] == 200, path
    assert raw_get(plain, "/hello.txt")[1] == b"static\n"


# @lat: [[tests#Dev docs precedence]]
def test_dev_docs_precedence(tmp_path, isolated_project_imports):
    project = tmp_path / "docsfiles"
    write_project(
        project,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"\n',
            "app/[...item]/route.py": (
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
    swagger = swagger_html("Chano", "/api/openapi.json")

    # public/docs is found by the filesystem check, before the docs rewrite;
    # the generated docs.html and openapi.json overwrite their public/ copies.
    assert client("GET", "/api/docs").text == "static docs\n"
    assert client("GET", "/api/docs.html").text == swagger
    assert client("GET", "/api/openapi.json").json()["openapi"] == "3.1.0"
    assert client("HEAD", "/api/docs.html").content == b""

    # Method checks run before generating the schema or reading file bytes.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(app, "openapi", lambda: pytest.fail("openapi() called on POST"))
        patch.setattr(
            Path, "read_bytes", lambda self: pytest.fail("read_bytes() called on POST")
        )
        # Files and docs answer other methods with 405, not the catch-all.
        for path in ["/api/docs", "/api/docs.html", "/api/openapi.json"]:
            response = client("POST", path)
            assert response.status_code == 405, path
            assert response.headers["allow"] == "GET, HEAD"
    assert client("POST", "/api/other").json() == {"post": "other"}

    # Without public/docs, /api/docs is the generated Swagger UI.
    bare = make_client(create_app(project / "app"))
    assert bare("GET", "/api/docs").text == swagger
    assert bare("POST", "/api/docs").headers["allow"] == "GET, HEAD"
    assert bare("POST", "/api/a/b").json() == {"post": "a/b"}


# @lat: [[tests#Route load cache]]
def test_route_load_cache(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/route.py": "def GET():\n    return {}\n",
            "app/bad/route.py": "raise RuntimeError('boom')\n",
        },
    )
    plain, prefixed = (
        {r.url_path: r for r in discover_routes(tmp_path / "app", base)}
        for base in ["", "/v1"]
    )
    # One file under two prefixes is one module.
    assert plain["/"].function != prefixed["/v1"].function
    assert plain["/"].load() is prefixed["/v1"].load()

    for _ in range(2):  # retried, not served from a partial cache entry
        with pytest.raises(RuntimeError, match="boom"):
            prefixed["/v1/bad"].load()
        assert "app.bad.route" not in sys.modules


# @lat: [[tests#Route segments]]
def test_route_segments(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            name: "def GET():\n    return {}\n"
            for name in [
                "app/route.py",
                "app/a/b/route.py",
                "app/(admin)/users/route.py",
                "app/items/[id]/route.py",
                "app/files/[...path]/route.py",
            ]
        },
    )
    app = (tmp_path / "app").resolve()
    for base in ["", "/v1"]:
        segments = {
            r.file.relative_to(app).as_posix(): r.segments
            for r in discover_routes(tmp_path / "app", base)
        }
        assert segments == {
            "route.py": (app,),
            "a/b/route.py": (app, app / "a", app / "a" / "b"),
            "(admin)/users/route.py": (app, app / "(admin)", app / "(admin)" / "users"),
            "items/[id]/route.py": (app, app / "items", app / "items" / "[id]"),
            "files/[...path]/route.py": (
                app,
                app / "files",
                app / "files" / "[...path]",
            ),
        }


def logging_segment(log: Path, name: str) -> str:
    """Source for a segment file that appends ``name`` to ``log`` when run."""
    return (
        f"NAME = {name!r}\n"
        f"with open({str(log)!r}, 'a') as f:\n"
        "    f.write(NAME + '\\n')\n"
    )


# @lat: [[tests#Ancestor segment loading]]
def test_route_load_segments(tmp_path, isolated_project_imports):
    log = tmp_path / "runs.log"
    write_project(
        tmp_path,
        {
            "app/segment.py": logging_segment(log, "root"),
            "app/admin/segment.py": logging_segment(log, "admin"),
            "app/admin/users/route.py": "def GET():\n    return {}\n",
            "app/admin/(group)/settings/route.py": "def GET():\n    return {}\n",
            "app/public/segment.py": logging_segment(log, "public"),
            "app/public/route.py": "def GET():\n    return {}\n",
        },
    )
    routes = {r.url_path: r for r in discover_routes(tmp_path / "app")}

    users = routes["/admin/users"].load_segments("segment.py")
    assert [m.NAME for m in users] == ["root", "admin"]  # root to leaf
    assert log.read_text().split() == ["root", "admin"]  # sibling not loaded

    # A route sharing those ancestors reuses their modules.
    settings = routes["/admin/settings"].load_segments("segment.py")
    assert all(a is b for a, b in zip(settings, users, strict=True))
    assert log.read_text().split() == ["root", "admin"]

    public = routes["/public"].load_segments("segment.py")
    assert [m.NAME for m in public] == ["root", "public"]
    assert public[0] is users[0]
    assert log.read_text().split() == ["root", "admin", "public"]

    assert routes["/admin/users"].load_segments("middleware.py") == []


# @lat: [[tests#Segment module loading]]
def test_segment_module_loading(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/segment.py": logging_segment(tmp_path / "runs.log", "root"),
            "app/bad.py": "raise RuntimeError('boom')\n",
            "app/one/route.py": "def GET():\n    return {}\n",
            "app/two/route.py": "def GET():\n    return {}\n",
        },
    )
    app_dir = tmp_path / "app"
    routes = discover_routes(app_dir)
    assert len(routes) == 2
    # Sibling routes share their root segment, so its file loads once.
    modules = {
        load_module(r.segments[0] / "segment.py", app_dir=app_dir) for r in routes
    }
    assert len(modules) == 1
    assert load_module(app_dir / "segment.py", app_dir=app_dir) in modules
    assert (tmp_path / "runs.log").read_text().split() == ["root"]

    # A route file and its module share the cache.
    assert load_module(routes[0].file, app_dir=app_dir) is routes[0].load()

    before = set(sys.modules)
    for _ in range(2):  # retried, not served from a partial cache entry
        with pytest.raises(RuntimeError, match="boom"):
            load_module(routes[0].segments[0] / "bad.py", app_dir=app_dir)
        assert set(sys.modules) == before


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


# @lat: [[tests#List query parameters with unions and aliases]]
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


# @lat: [[tests#Embedded body fields#Malformed or non-object JSON]]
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


# @lat: [[tests#Embedded body fields#Empty body reports missing fields]]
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


# @lat: [[tests#Load-time view type check#Rejects mismatched view parameter type]]
def test_load_time_view_check_rejects_mismatched_view(
    tmp_path, isolated_project_imports
):
    write_project(
        tmp_path,
        {
            "app/items/route.py": (
                "import msgspec\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "class Item(msgspec.Struct):\n"
                "    name: str\n\n"
                "class Other(msgspec.Struct):\n"
                "    code: int\n\n"
                "def render_other(other: Other) -> str:\n"
                "    return str(other.code)\n\n"
                "@represent_html(render_other)\n"
                "async def GET() -> OK[Item]:\n"
                "    return OK(Item(name='x'))\n"
            ),
        },
    )
    route_file = tmp_path / "app" / "items" / "route.py"
    with pytest.raises(TypeError) as exc_info:
        create_app(tmp_path / "app")
    message = str(exc_info.value)
    assert str(route_file) in message
    assert "render_other" in message
    assert "Other" in message
    assert "Item" in message

    with pytest.raises(TypeError) as route_exc_info:
        create_route_app(tmp_path / "app", "items")
    assert str(route_file) in str(route_exc_info.value)


# @lat: [[tests#Load-time view type check#Checks union and generic payloads]]
def test_load_time_view_check_union_annotated_and_generics(
    tmp_path, isolated_project_imports
):
    write_project(
        tmp_path,
        {
            "app/union_bad/route.py": (
                "import msgspec\n"
                "from chano import represent_html\n"
                "from chano.status import OK, Created\n\n"
                "class Item(msgspec.Struct):\n"
                "    name: str\n\n"
                "class Other(msgspec.Struct):\n"
                "    code: int\n\n"
                "def render_item(item: Item) -> str:\n"
                "    return item.name\n\n"
                "@represent_html(render_item)\n"
                "async def GET() -> OK[Item] | Created[Other]:\n"
                "    return OK(Item(name='x'))\n"
            ),
        },
    )
    with pytest.raises(TypeError) as exc_info:
        create_app(tmp_path / "app")
    msg = str(exc_info.value)
    assert "union_bad/route.py" in msg
    assert "render_item" in msg
    assert "Item" in msg
    assert "Other" in msg

    annotated_dir = tmp_path / "annotated_case"
    write_project(
        annotated_dir,
        {
            "app/ann/route.py": (
                "from typing import Annotated\n"
                "import msgspec\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "class Item(msgspec.Struct):\n"
                "    name: str\n\n"
                "class Other(msgspec.Struct):\n"
                "    code: int\n\n"
                "def render_other(other: Annotated[Other, 'tag']) -> str:\n"
                "    return str(other.code)\n\n"
                "@represent_html(render_other)\n"
                "async def GET() -> Annotated[OK[Annotated[Item, 'meta']], 'outer']:\n"
                "    return OK(Item(name='x'))\n"
            ),
        },
    )
    with pytest.raises(TypeError) as ann_exc:
        create_app(annotated_dir / "app")
    assert "render_other" in str(ann_exc.value)
    assert "Other" in str(ann_exc.value)
    assert "Item" in str(ann_exc.value)

    generic_dir = tmp_path / "generic_case"
    write_project(
        generic_dir,
        {
            "app/gen/route.py": (
                "import msgspec\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "class Item(msgspec.Struct):\n"
                "    name: str\n\n"
                "class Other(msgspec.Struct):\n"
                "    code: int\n\n"
                "def render_items(items: list[Item]) -> str:\n"
                "    return str(len(items))\n\n"
                "@represent_html(render_items)\n"
                "async def GET() -> OK[list[Other]]:\n"
                "    return OK([Other(code=1)])\n"
            ),
        },
    )
    with pytest.raises(TypeError) as gen_exc:
        create_app(generic_dir / "app")
    assert "render_items" in str(gen_exc.value)
    assert "list[Item]" in str(gen_exc.value)
    assert "list[Other]" in str(gen_exc.value)


# @lat: [[tests#Load-time view type check#Allows compatible and Any types]]
def test_load_time_view_check_allows_compatible_any_and_unannotated(
    tmp_path, isolated_project_imports
):
    write_project(
        tmp_path,
        {
            "app/ok/route.py": (
                "from collections.abc import Sequence\n"
                "from typing import Any\n"
                "import msgspec\n"
                "from chano import represent_html, represent_json\n"
                "from chano.status import (\n"
                "    OK, Created, NoContent, NotFound, SeeOther\n"
                ")\n\n"
                "class Item(msgspec.Struct):\n"
                "    name: str\n\n"
                "class SubItem(Item):\n"
                "    extra: int = 1\n\n"
                "class Other(msgspec.Struct):\n"
                "    code: int\n\n"
                "def render_item(item: Item) -> str:\n"
                "    return item.name\n\n"
                "def render_union(value: Item | Other) -> str:\n"
                "    return str(value)\n\n"
                "def render_seq(items: Sequence[Item]) -> str:\n"
                "    return str(len(items))\n\n"
                "def render_any(value: Any) -> str:\n"
                "    return str(value)\n\n"
                "def render_unannotated(value) -> str:\n"
                "    return str(value)\n\n"
                "@represent_html(render_item)\n"
                "@represent_json\n"
                "async def GET() -> OK[SubItem] | NoContent | SeeOther | NotFound:\n"
                "    return OK(SubItem(name='a'))\n\n"
                "@represent_html(render_union)\n"
                "async def POST() -> OK[Item] | Created[Other] | NotFound:\n"
                "    return OK(Item(name='a'))\n\n"
                "@represent_html(render_seq)\n"
                "async def PUT() -> OK[list[SubItem]]:\n"
                "    return OK([SubItem(name='a')])\n\n"
                "@represent_html(render_item)\n"
                "async def PATCH() -> OK[Any]:\n"
                "    return OK(Item(name='a'))\n\n"
                "@represent_html(render_any)\n"
                "async def DELETE() -> OK[Item]:\n"
                "    return OK(Item(name='a'))\n"
            ),
            "app/unannotated/route.py": (
                "import msgspec\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "class Item(msgspec.Struct):\n"
                "    name: str\n\n"
                "def render_item(item: Item) -> str:\n"
                "    return item.name\n\n"
                "def render_unannotated(value):\n"
                "    return str(value)\n\n"
                "@represent_html(render_item)\n"
                "async def GET():\n"
                "    return OK(Item(name='a'))\n\n"
                "@represent_html(render_unannotated)\n"
                "async def POST() -> OK[Item]:\n"
                "    return OK(Item(name='a'))\n"
            ),
        },
    )
    app = create_app(tmp_path / "app")
    assert len(app.routes) == 2


# @lat: [[tests#Load-time view type check#Handles recursive type aliases]]
def test_load_time_view_check_recursive_type_alias(tmp_path, isolated_project_imports):
    ok_dir = tmp_path / "ok_case"
    write_project(
        ok_dir,
        {
            "app/nodes/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "type Node = list[Node] | int\n\n"
                "def render_node(node: Node) -> str:\n"
                "    return str(node)\n\n"
                "@represent_html(render_node)\n"
                "async def GET() -> OK[Node]:\n"
                "    return OK(1)\n"
            ),
        },
    )
    app = create_app(ok_dir / "app")
    assert len(app.routes) == 1

    bad_dir = tmp_path / "bad_case"
    write_project(
        bad_dir,
        {
            "app/nodes/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "type Node = list[Node] | int\n\n"
                "def render_str(value: str) -> str:\n"
                "    return value\n\n"
                "@represent_html(render_str)\n"
                "async def GET() -> OK[Node]:\n"
                "    return OK(1)\n"
            ),
        },
    )
    with pytest.raises(TypeError) as exc_info:
        create_app(bad_dir / "app")
    msg = str(exc_info.value)
    assert "nodes/route.py" in msg
    assert "render_str" in msg
    assert "str" in msg
    assert "Node" in msg

    param_ok_dir = tmp_path / "param_ok_case"
    write_project(
        param_ok_dir,
        {
            "app/nodes/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "type Node[T] = list[Node[T]] | T\n\n"
                "def render_node(node: Node[int]) -> str:\n"
                "    return str(node)\n\n"
                "@represent_html(render_node)\n"
                "async def GET() -> OK[Node[int]]:\n"
                "    return OK(1)\n"
            ),
        },
    )
    param_app = create_app(param_ok_dir / "app")
    assert len(param_app.routes) == 1

    param_bad_dir = tmp_path / "param_bad_case"
    write_project(
        param_bad_dir,
        {
            "app/nodes/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "type Node[T] = list[Node[T]] | T\n\n"
                "def render_str_node(node: Node[str]) -> str:\n"
                "    return str(node)\n\n"
                "@represent_html(render_str_node)\n"
                "async def GET() -> OK[Node[int]]:\n"
                "    return OK(1)\n"
            ),
        },
    )
    with pytest.raises(TypeError) as param_exc:
        create_app(param_bad_dir / "app")
    param_msg = str(param_exc.value)
    assert "render_str_node" in param_msg
    assert "Node[str]" in param_msg
    assert "Node[int]" in param_msg


# @lat: [[tests#Load-time view type check#Checks tuple against Sequence]]
def test_load_time_view_check_tuple_against_sequence(
    tmp_path, isolated_project_imports
):
    ok_dir = tmp_path / "ok_tuple"
    write_project(
        ok_dir,
        {
            "app/items/route.py": (
                "from collections.abc import Sequence\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "def render_strs(items: Sequence[str]) -> str:\n"
                "    return ','.join(items)\n\n"
                "@represent_html(render_strs)\n"
                "async def GET() -> OK[tuple[str, ...]]:\n"
                "    return OK(('a', 'b'))\n\n"
                "@represent_html(render_strs)\n"
                "async def POST() -> OK[tuple[str, str]]:\n"
                "    return OK(('a', 'b'))\n"
            ),
        },
    )
    app = create_app(ok_dir / "app")
    assert len(app.routes) == 1

    bad_dir = tmp_path / "bad_tuple"
    write_project(
        bad_dir,
        {
            "app/items/route.py": (
                "from collections.abc import Sequence\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "def render_strs(items: Sequence[str]) -> str:\n"
                "    return ','.join(items)\n\n"
                "@represent_html(render_strs)\n"
                "async def GET() -> OK[tuple[int, ...]]:\n"
                "    return OK((1, 2))\n"
            ),
        },
    )
    with pytest.raises(TypeError) as exc_info:
        create_app(bad_dir / "app")
    msg = str(exc_info.value)
    assert "render_strs" in msg
    assert "Sequence[str]" in msg
    assert "tuple[int, ...]" in msg

    bad_hetero_dir = tmp_path / "bad_hetero"
    write_project(
        bad_hetero_dir,
        {
            "app/items/route.py": (
                "from collections.abc import Sequence\n"
                "from chano import represent_html\n"
                "from chano.status import OK\n\n"
                "def render_strs(items: Sequence[str]) -> str:\n"
                "    return ','.join(items)\n\n"
                "@represent_html(render_strs)\n"
                "async def GET() -> OK[tuple[str, int]]:\n"
                "    return OK(('a', 1))\n"
            ),
        },
    )
    with pytest.raises(TypeError) as hetero_exc:
        create_app(bad_hetero_dir / "app")
    assert "tuple[str, int]" in str(hetero_exc.value)


# @lat: [[tests#Opt-in bundling#Bundle and Boundary validation]]
def test_bundle_and_boundary_validation():
    from chano import Boundary, Bundle

    default = Bundle()
    assert default.max_duration is None
    assert default.memory is None
    assert default.regions is None

    configured = Bundle(max_duration=30, memory=1024, regions=["iad1", "sfo1"])
    assert configured.max_duration == 30
    assert configured.memory == 1024
    assert configured.regions == ("iad1", "sfo1")

    with pytest.raises(TypeError, match="regions"):
        Bundle(regions="iad1")

    assert Boundary().bundle is None
    assert Boundary(bundle=True).bundle is True
    assert Boundary(bundle=False).bundle is False
    assert Boundary(bundle=configured).bundle == configured

    with pytest.raises(TypeError, match="bundle"):
        Boundary(bundle="yes")  # ty: ignore[invalid-argument-type]


# @lat: [[tests#Opt-in bundling#Bundle app factory]]
def test_create_bundle_app(tmp_path: Path, isolated_project_imports: None):
    from chano import CrossOrigin, create_bundle_app
    from chano.responses import ASSET_MANIFEST_FILE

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
            "app/(console)/boundary.py": (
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
            "app/(console)/items/new/route.py": (
                "from chano import static_url\n"
                "def GET():\n"
                "    return {'route': 'new', 'css': static_url('app.css')}\n"
            ),
            "app/(console)/items/[item_id]/route.py": (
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


# @lat: [[tests#Colocated imports#Relative imports and shared identity]]
def test_colocated_relative_imports(tmp_path, isolated_project_imports):
    import asyncio

    write_project(
        tmp_path,
        {
            "app/incidents/views.py": (
                "SHARED = object()\n\n"
                "def badge(label: str) -> str:\n"
                '    return f"badge:{label}"\n\n'
                "def format_incident(name: str) -> str:\n"
                '    return f"incident:{name}"\n'
            ),
            "app/incidents/boundary.py": (
                "from chano import Boundary\n"
                "from .views import badge\n\n"
                "async def add_badge(request, call_next):\n"
                "    resp = await call_next(request)\n"
                '    resp.headers["x-badge"] = badge("incidents")\n'
                "    return resp\n\n"
                "boundary = Boundary(wrap=[add_badge])\n"
            ),
            "app/incidents/route.py": (
                "from .views import SHARED, format_incident\n\n"
                "def GET():\n"
                "    return {\n"
                '        "text": format_incident("outage"),\n'
                '        "shared_id": id(SHARED),\n'
                "    }\n"
            ),
            "app/incidents/detail/helper.py": (
                "from ..views import SHARED, format_incident\n\n"
                "def render_detail():\n"
                "    return {\n"
                '        "text": format_incident("detail"),\n'
                '        "helper_id": id(SHARED),\n'
                "    }\n"
            ),
            "app/incidents/detail/route.py": (
                "from ..views import SHARED\n"
                "from .helper import render_detail\n\n"
                "def GET():\n"
                '    return {**render_detail(), "direct_id": id(SHARED)}\n'
            ),
            "app/queues/notify/helpers.py": (
                'def tag(msg: str) -> str:\n    return f"q:{msg}"\n'
            ),
            "app/queues/notify/queue.py": (
                "from .helpers import tag\n\n"
                'topic = "alerts"\n\n'
                "def CONSUME(payload: dict):\n"
                '    return {"tagged": tag(payload["msg"])}\n'
            ),
            "app/schedules/daily/helpers.py": (
                'def summary() -> str:\n    return "daily-ok"\n'
            ),
            "app/schedules/daily/schedule.py": (
                "from .helpers import summary\n\n"
                'schedule = "0 9 * * *"\n\n'
                "def RUN():\n"
                '    return {"summary": summary()}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    client = make_client(app)

    r_list = client("GET", "/incidents")
    assert r_list.status_code == 200
    assert r_list.headers["x-badge"] == "badge:incidents"
    list_body = r_list.json()
    assert list_body["text"] == "incident:outage"

    r_detail = client("GET", "/incidents/detail")
    assert r_detail.status_code == 200
    assert r_detail.headers["x-badge"] == "badge:incidents"
    detail_body = r_detail.json()
    assert detail_body["text"] == "incident:detail"

    # Both routes and the colocated helper share one views module object.
    assert list_body["shared_id"] == detail_body["helper_id"]
    assert list_body["shared_id"] == detail_body["direct_id"]

    assert asyncio.run(app.dispatch_queue("alerts", {"msg": "hi"})) == {
        "tagged": "q:hi"
    }
    assert asyncio.run(app.run_schedule("schedules-daily")) == {"summary": "daily-ok"}


# @lat: [[tests#Colocated imports#Direct import after app loads]]
def test_colocated_import_after_app_loads(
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

    app = create_app(project / "app")
    client = make_client(app)
    assert client("GET", "/incidents").json() == {"title": "original"}

    views = importlib.import_module("app.incidents.views")
    monkeypatch.setattr(views, "LABEL", "patched-after")
    assert client("GET", "/incidents").json() == {"title": "patched-after"}


# @lat: [[tests#Colocated imports#Direct import before app loads]]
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
    assert sys.modules["app.incidents.views"] is views
    assert client("GET", "/incidents").json() == {"title": "original"}

    monkeypatch.setattr(views, "LABEL", "patched-before")
    assert client("GET", "/incidents").json() == {"title": "patched-before"}


# @lat: [[tests#Colocated imports#User init files execute]]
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


# @lat: [[tests#Colocated imports#Second app evicts first]]
def test_colocated_second_app_evicts_first(tmp_path, isolated_project_imports):
    proj1 = tmp_path / "proj1"
    proj2 = tmp_path / "proj2"
    write_project(
        proj1,
        {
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
            "app/route.py": (
                'from .views import VERSION\n\ndef GET():\n    return {"v": VERSION}\n'
            ),
        },
    )

    app1 = create_app(proj1 / "app")
    client1 = make_client(app1)
    assert client1("GET", "/").json() == {"v": "one"}
    assert sys.modules["app.views"].VERSION == "one"

    app2 = create_app(proj2 / "app")
    client2 = make_client(app2)
    assert client2("GET", "/").json() == {"v": "two"}
    assert sys.modules["app.views"].VERSION == "two"
    # The already-created first app keeps serving requests.
    assert client1("GET", "/").json() == {"v": "one"}


# @lat: [[tests#Colocated imports#Failed colocated import retries]]
def test_colocated_failed_import_retries(tmp_path, isolated_project_imports):
    log = tmp_path / "attempts.log"
    flag = tmp_path / "allow"
    write_project(
        tmp_path,
        {
            "app/flaky/route.py": (
                "from pathlib import Path\n\n"
                f"with Path({str(log)!r}).open('a') as f:\n"
                "    f.write('attempt\\n')\n"
                f"if not Path({str(flag)!r}).exists():\n"
                "    raise RuntimeError('flaky boom')\n\n"
                'def GET():\n    return {"ok": True}\n'
            ),
        },
    )

    for expected_attempts in (1, 2):
        with pytest.raises(RuntimeError, match="flaky boom"):
            create_app(tmp_path / "app")
        assert "app.flaky.route" not in sys.modules
        assert len(log.read_text().splitlines()) == expected_attempts

    flag.write_text("go")
    app = create_app(tmp_path / "app")
    assert make_client(app)("GET", "/flaky").json() == {"ok": True}
    assert "app.flaky.route" in sys.modules
    assert len(log.read_text().splitlines()) == 3


# @lat: [[tests#Colocated imports#Module directory collision fallback]]
def test_colocated_module_dir_collision_falls_back(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/items.py": 'TAG = "module"\n',
            "app/items/route.py": 'def GET():\n    return {"route": "items"}\n',
            "app/items/sub/route.py": 'def GET():\n    return {"route": "sub"}\n',
            "app/other/views.py": 'TITLE = "other"\n',
            "app/other/route.py": (
                'from .views import TITLE\n\ndef GET():\n    return {"title": TITLE}\n'
            ),
        },
    )

    app = create_app(tmp_path / "app")
    client = make_client(app)
    assert client("GET", "/items").json() == {"route": "items"}
    assert client("GET", "/items/sub").json() == {"route": "sub"}
    assert client("GET", "/other").json() == {"title": "other"}


# @lat: [[tests#Colocated imports#Bracket fallback evicts stale app]]
def test_colocated_bracket_fallback_evicts_stale_app(
    tmp_path, isolated_project_imports
):
    proj1 = tmp_path / "proj1"
    proj2 = tmp_path / "proj2"
    write_project(
        proj1,
        {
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
            "app/[key]/route.py": (
                "from app.views import VERSION\n\n"
                'def GET(key: str):\n    return {"key": key, "v": VERSION}\n'
            ),
        },
    )

    app1 = create_app(proj1 / "app")
    assert make_client(app1)("GET", "/").json() == {"v": "one"}

    app2 = create_app(proj2 / "app")
    assert make_client(app2)("GET", "/abc").json() == {"key": "abc", "v": "two"}


# @lat: [[tests#Colocated imports#File stem directory collision fallback]]
def test_colocated_stem_dir_collision_falls_back(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/route.py": 'def GET():\n    return {"route": "root"}\n',
            "app/route/__init__.py": "",
            "app/route/route.py": 'def GET():\n    return {"route": "nested"}\n',
        },
    )

    app = create_app(tmp_path / "app")
    client = make_client(app)
    assert client("GET", "/").json() == {"route": "root"}
    assert client("GET", "/route").json() == {"route": "nested"}


# @lat: [[tests#Colocated imports#Non-package sibling directory keeps relative imports]]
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


# @lat: [[tests#Build-resolved entrypoints#Resolved app parity with discovery]]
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
            "app/(console)/boundary.py": (
                "from chano import Boundary\n"
                "async def add_console(request, call_next):\n"
                "    resp = await call_next(request)\n"
                '    resp.headers["x-console"] = "1"\n'
                "    return resp\n"
                "boundary = Boundary(wrap=[add_console], bundle=True)\n"
            ),
            "app/(console)/items/new/route.py": (
                "from chano import static_url\n"
                "def GET():\n"
                '    return {"route": "new", "css": static_url("app.css")}\n'
            ),
            "app/(console)/items/[item_id]/route.py": (
                "def GET(item_id: str):\n"
                '    return {"item_id": item_id}\n'
                "def POST(item_id: str):\n"
                '    return {"updated": item_id}\n'
            ),
            "app/(console)/files/[...path]/route.py": (
                'def GET(path: str):\n    return {"path": path}\n'
            ),
            "app/outside/route.py": 'def GET():\n    return {"outside": True}\n',
        },
    )

    app_dir = project / "app"

    def route_signature(app: Chano) -> list[tuple[str, frozenset[str]]]:
        return [(path, frozenset(endpoints)) for path, _, endpoints in app.routes]

    # Single-route parity
    discovered_single = create_route_app(app_dir, "v1/items/[item_id]")
    resolved_single = create_resolved_app(
        app_dir,
        routes=[
            {
                "url_path": "/v1/items/{item_id}",
                "function": "v1/items/[item_id]",
                "file": "(console)/items/[item_id]/route.py",
                "boundaries": ["boundary.py", "(console)/boundary.py"],
            }
        ],
        base_path="/v1",
    )
    assert route_signature(resolved_single) == route_signature(discovered_single)
    single_client = make_client(resolved_single)
    r_item = single_client("GET", "/v1/items/42")
    assert r_item.status_code == 200
    assert r_item.headers["x-root"] == "1"
    assert r_item.headers["x-console"] == "1"
    assert r_item.json() == {"item_id": "42"}
    assert single_client("GET", "/v1/outside").status_code == 404

    # Bundle parity (same routes in exact discover_routes order)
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
                "file": "(console)/items/new/route.py",
                "boundaries": ["boundary.py", "(console)/boundary.py"],
            },
            {
                "url_path": "/v1/items/{item_id}",
                "function": "v1/items/[item_id]",
                "file": "(console)/items/[item_id]/route.py",
                "boundaries": ["boundary.py", "(console)/boundary.py"],
            },
            {
                "url_path": "/v1/files/{path:path}",
                "function": "v1/files/[...path]",
                "file": "(console)/files/[...path]/route.py",
                "boundaries": ["boundary.py", "(console)/boundary.py"],
            },
        ],
        base_path="/v1",
    )
    assert route_signature(resolved_bundle) == route_signature(discovered_bundle)
    bundle_client = make_client(resolved_bundle)
    r_new = bundle_client("GET", "/v1/items/new")
    assert r_new.status_code == 200
    assert r_new.json() == {"route": "new", "css": "/app.css?v=deadbeef"}
    assert bundle_client("GET", "/v1/items/99").json() == {"item_id": "99"}
    assert bundle_client("GET", "/v1/files/a/b/c").json() == {"path": "a/b/c"}
    assert bundle_client("GET", "/v1/outside").status_code == 404


# @lat: [[tests#Build-resolved entrypoints#Resolved app skips discovery and siblings]]
def test_create_resolved_app_skips_discovery_and_sibling_boundaries(
    tmp_path: Path, isolated_project_imports: None, monkeypatch: pytest.MonkeyPatch
):
    import chano.routing as routing_module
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

    def fail_discover(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("discover_routes must not be called")

    monkeypatch.setattr(routing_module, "discover_routes", fail_discover)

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
    assert "app.broken.boundary" not in sys.modules


# @lat: [[tests#Build-resolved entrypoints#Resolved app allows POSIX backslashes]]
def test_create_resolved_app_allows_posix_backslash_path(
    tmp_path: Path, isolated_project_imports: None
):
    from chano.routing import create_resolved_app

    write_project(
        tmp_path,
        {
            "app/legacy\\path/route.py": 'def GET():\n    return {"ok": True}\n',
        },
    )

    app = create_resolved_app(
        tmp_path / "app",
        routes=[
            {
                "url_path": "/legacy\\path",
                "function": "legacy\\path",
                "file": "legacy\\path/route.py",
                "boundaries": [],
            }
        ],
        base_path="",
    )
    assert make_client(app)("GET", "/legacy\\path").json() == {"ok": True}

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


# @lat: [[tests#Build-resolved entrypoints#Resolved app symlink manifest]]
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


# @lat: [[tests#Colocated imports#Bracket fallback binds current app]]
def test_colocated_bracket_fallback_binds_app_over_prior_regular_package(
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
            "app/[key]/route.py": (
                "from app.views import VERSION\n\n"
                'def GET(key: str):\n    return {"key": key, "v": VERSION}\n'
            ),
        },
    )

    app1 = create_app(proj1 / "app")
    assert make_client(app1)("GET", "/").json() == {"v": "one"}

    app2 = create_app(proj2 / "app")
    assert make_client(app2)("GET", "/abc").json() == {"key": "abc", "v": "two"}
