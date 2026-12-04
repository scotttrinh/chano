import json

import pytest

from chano import (
    Chano,
    Depends,
    HTTPBearer,
    create_app,
    openapi,
)
from chano.build import build
from chano.routing import create_route_app
from chano.status import (
    Forbidden,
    NotFound,
    Unauthorized,
)
from tests.helpers import (
    make_client,
    write_project,
)

SCHEMA_MODELS = """\
import msgspec


class Shared(msgspec.Struct):
    name: str


class Secret(msgspec.Struct):
    token: str


class SecretReply(msgspec.Struct):
    ok: bool
"""


def test_include_in_schema_false(tmp_path, isolated_project_imports, offline_build):
    project = tmp_path / "hiding"
    write_project(
        project,
        {
            "pyproject.toml": '[project]\nname = "hiding"\nversion = "0"\n',
            "schema_models.py": SCHEMA_MODELS,
            "app/items/route.py": (
                "from chano import openapi\n"
                "from schema_models import Secret, Shared\n\n"
                "@openapi(include_in_schema=True)\n"
                "def POST(item: Shared) -> Shared:\n    return item\n\n"
                "@openapi(include_in_schema=False)\n"
                "def DELETE(secret: Secret) -> dict[str, bool]:\n"
                "    return {'deleted': bool(secret.token)}\n"
            ),
            "app/internal/key_/route.py": (
                "from chano import openapi\n"
                "from schema_models import Secret, SecretReply, Shared\n\n"
                "@openapi(include_in_schema=False)\n"
                "def GET(key: str, verbose: bool = False) -> Shared:\n"
                "    return Shared(name=key)\n\n"
                "@openapi(include_in_schema=False)\n"
                "def POST(key: str, secret: Secret) -> SecretReply:\n"
                "    return SecretReply(ok=secret.token == key)\n"
            ),
        },
    )
    app = create_app(project / "app")
    client = make_client(app)

    schema = client("GET", "/openapi.json").json()
    assert list(schema["paths"]) == ["/items"]
    assert list(schema["paths"]["/items"]) == ["post"]
    assert set(schema["components"]["schemas"]) == {"Shared", "ValidationErrorDetail"}

    # Hidden is only about documentation: hidden methods still serve requests.
    assert client("DELETE", "/items", json={"token": "x"}).json() == {"deleted": True}
    assert client("GET", "/internal/abc").json() == {"name": "abc"}
    reply = client("POST", "/internal/abc", json={"token": "abc"})
    assert reply.json() == {"ok": True}
    assert client("POST", "/internal/abc", json={}).status_code == 422

    output = build(project, platform=None, **offline_build())
    built = json.loads((output / "static" / "openapi.json").read_text())
    assert (built["paths"], built["components"]) == (
        schema["paths"],
        schema["components"],
    )

    # A deployed hidden function serves its route too.
    route_app = create_route_app(project / "app", "internal/[key]")
    assert make_client(route_app)("GET", "/internal/x").json() == {"name": "x"}


def test_include_in_schema_only_hidden_routes(tmp_path, isolated_project_imports):
    project = tmp_path / "secret"
    write_project(
        project,
        {
            "schema_models.py": SCHEMA_MODELS,
            "app/route.py": (
                "from chano import openapi\n"
                "from schema_models import Secret\n\n"
                "@openapi(include_in_schema=False)\n"
                "def POST(secret: Secret) -> Secret:\n    return secret\n"
            ),
        },
    )
    app = create_app(project / "app")
    schema = app.openapi()
    assert schema["paths"] == {}
    assert "components" not in schema
    assert make_client(app)("POST", "/", json={"token": "t"}).json() == {"token": "t"}


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"include_in_schema": "no"}, "include_in_schema"),
        ({"include_in_schema": 0}, "include_in_schema"),
        ({"deprecated": 1}, "deprecated"),
        ({"summary": 123}, "summary"),
        ({"description": 123}, "description"),
        ({"operation_id": 123}, "operation_id"),
        ({"response_description": 123}, "response_description"),
        ({"tags": "items"}, "tags"),
        ({"tags": [123]}, "tags"),
        ({"openapi_extra": ["x"]}, "openapi_extra"),
        ({"openapi_extra": {1: "x"}}, "openapi_extra"),
    ],
)
def test_openapi_decorator_validation(kwargs, field):
    with pytest.raises(TypeError, match=field):
        openapi(**kwargs)


def test_openapi_decorator_metadata(tmp_path, isolated_project_imports):
    extra = {
        "x-rate-limit": 60,
        "responses": {"200": {"headers": {"X-Trace": {"schema": {"type": "string"}}}}},
    }
    app = Chano()

    @openapi(
        summary="List widgets",
        description="Returns every visible widget.",
        operation_id="listWidgets",
        tags=["widgets", "public"],
        deprecated=True,
        response_description="A list of widgets",
        openapi_extra=extra,
    )
    def list_widgets() -> list[str]:
        """Ignored docstring summary.

        Ignored docstring body.
        """
        return ["a"]

    extra["x-rate-limit"] = 999
    extra["responses"]["200"]["headers"]["X-Mutated"] = {}

    @openapi(tags=["outer"], openapi_extra={"x-a": 1, "nested": {"k": "outer"}})
    @openapi(
        tags=["inner"],
        summary="Stacked summary",
        deprecated=True,
        openapi_extra={"x-b": 2, "nested": {"k": "inner", "keep": True}},
    )
    def stacked() -> dict[str, bool]:
        return {"ok": True}

    app.add_route("/widgets", list_widgets, ["GET"])
    app.add_route("/stacked", stacked, ["GET"])

    schema = app.openapi()

    op = schema["paths"]["/widgets"]["get"]
    assert op["summary"] == "List widgets"
    assert op["description"] == "Returns every visible widget."
    assert op["operationId"] == "listWidgets"
    assert op["tags"] == ["widgets", "public"]
    assert op["deprecated"] is True
    assert op["responses"]["200"]["description"] == "A list of widgets"
    assert op["responses"]["200"]["headers"] == {
        "X-Trace": {"schema": {"type": "string"}}
    }
    assert "content" in op["responses"]["200"]
    assert op["x-rate-limit"] == 60

    stacked_op = schema["paths"]["/stacked"]["get"]
    assert stacked_op["tags"] == ["outer"]
    assert stacked_op["summary"] == "Stacked summary"
    assert stacked_op["deprecated"] is True
    assert stacked_op["x-a"] == 1
    assert stacked_op["x-b"] == 2
    assert stacked_op["nested"] == {"k": "outer", "keep": True}

    # Module-level include_in_schema is no longer special.
    project = tmp_path / "module_var_ignored"
    write_project(
        project,
        {
            "app/route.py": (
                "include_in_schema = False\n\ndef GET() -> int:\n    return 1\n"
            )
        },
    )
    assert "/" in create_app(project / "app").openapi()["paths"]


SECURE_ITEMS = """\
from chano import Depends, HTTPBearer
from chano.status import Forbidden, Unauthorized

bearer = HTTPBearer()


class InvalidToken(Unauthorized):
    \"\"\"Invalid token\"\"\"


class NotAllowed(Forbidden):
    \"\"\"Not allowed\"\"\"


def current_user(token: str = Depends(bearer)) -> str | InvalidToken:
    if token != "secret":
        return InvalidToken("Invalid token")
    return "scott"


def GET() -> list[str]:
    return ["public"]


def POST(name: str, user: str = Depends(current_user)) -> str | NotAllowed:
    return f"{user}:{name}"
"""


def test_explicit_security_and_responses(tmp_path, isolated_project_imports):
    project = tmp_path / "secure"
    write_project(
        project,
        {
            "pyproject.toml": '[project]\nname = "secure"\nversion = "0"\n',
            "app/items/route.py": SECURE_ITEMS,
            "app/broken/route.py": (
                "from chano import Depends, HTTPBearer\n\n"
                "def explode(token: str = Depends(HTTPBearer())) -> str:\n"
                "    raise RuntimeError('called during schema generation')\n\n"
                "def GET(value: str = Depends(explode)) -> str:\n"
                "    return value\n"
            ),
            "app/internal/route.py": (
                "from chano import Depends, HTTPBearer, openapi\n\n"
                "@openapi(include_in_schema=False)\n"
                "def GET(token: str = Depends(HTTPBearer('internal'))) -> str:\n"
                "    return token\n"
            ),
        },
    )
    client = make_client(create_app(project / "app"))
    schema = client("GET", "/openapi.json").json()

    assert schema["components"]["securitySchemes"] == {
        "HTTPBearer": {"type": "http", "scheme": "bearer"}
    }
    items = schema["paths"]["/items"]
    assert "security" not in items["get"]
    assert list(items["get"]["responses"]) == ["200"]

    post = items["post"]
    assert post["security"] == [{"HTTPBearer": []}]
    assert [(p["name"], p["in"]) for p in post["parameters"]] == [("name", "query")]
    assert {code: r["description"] for code, r in post["responses"].items()} == {
        "200": "Successful Response",
        "401": "Invalid token",
        "403": "Not allowed",
        "422": "Validation Error",
    }

    # Declarations are read, not executed: the raising dependency is
    # documented, and HTTPBearer's own 401 is documented without a decorator.
    broken = schema["paths"]["/broken"]["get"]
    assert broken["security"] == [{"HTTPBearer": []}]
    assert list(broken["responses"]) == ["200", "401"]
    assert "internal" not in json.dumps(schema)

    assert client("GET", "/items").json() == ["public"]
    ok = client("POST", "/items?name=x", headers={"Authorization": "Bearer secret"})
    assert ok.json() == "scott:x"
    wrong = client("POST", "/items?name=x", headers={"Authorization": "Bearer no"})
    assert (wrong.status_code, wrong.json()) == (401, {"detail": "Invalid token"})


@pytest.fixture(scope="module")
def protected_route():
    def handler(value: str = Depends(HTTPBearer())) -> str:
        return value

    app = Chano(docs=False)
    app.add_route("/", handler, ["GET"])
    return make_client(app)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearertoken"},
    ],
)
def test_missing_bearer_credentials_challenge(protected_route, headers):
    response = protected_route("GET", "/", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert response.headers["www-authenticate"] == "Bearer"


def test_bearer_scheme_is_case_insensitive(protected_route):
    assert (
        protected_route(
            "GET", "/", headers={"Authorization": "bEaReR  abc.def "}
        ).json()
        == "abc.def"
    )


def declared_descriptions(handler) -> dict[str, str]:
    app = Chano()
    app.add_route("/", handler, methods=["GET"])
    responses = app.openapi()["paths"]["/"]["get"]["responses"]
    return {code: r["description"] for code, r in responses.items()}


def test_declared_response_precedence():
    class Nested401(Unauthorized):
        """nested"""

    class Nested403(Forbidden):
        """nested"""

    class Nested404(NotFound):
        """nested"""

    class Direct401(Unauthorized):
        """direct"""

    class Direct403(Forbidden):
        """direct"""

    class Handler403(Forbidden):
        """handler"""

    def nested() -> None | Nested401 | Nested403 | Nested404:
        return None

    def first(value: None = Depends(nested)) -> None:
        return value

    def second() -> None | Direct401 | Direct403:
        return None

    def handler(
        a: None = Depends(first), b: None = Depends(second)
    ) -> None | Handler403:
        return None

    # The handler beats its dependencies, and a direct dependency beats a
    # nested one even when the nested one is in an earlier parameter.
    assert declared_descriptions(handler) == {
        "200": "Successful Response",
        "401": "direct",
        "403": "handler",
        "404": "nested",
    }


@pytest.mark.parametrize("name", ["", "my bearer", "a/b", "tokén", "a:b"])
def test_rejects_invalid_bearer_scheme_names(name):
    with pytest.raises(ValueError, match="name"):
        HTTPBearer(name)


def test_named_bearer_scheme():
    name = "api.v1-token_2"
    bearer = HTTPBearer(name)

    def handler(token: str = Depends(bearer)) -> str:
        return token

    app = Chano()
    app.add_route("/", handler, methods=["GET"])
    assert list(app.openapi()["components"]["securitySchemes"]) == [name]


def test_same_named_dynamic_paths_share_all_operations():
    app = Chano()

    def read(item: int = 0) -> int:
        return item

    def update() -> str:
        return "updated"

    app.add_route("/items/{item}", read, ["GET"])
    app.add_route("/items/{item:path}", update, ["POST"])
    client = make_client(app)
    assert client("GET", "/items/7").json() == 7
    assert client("POST", "/items/a/b").json() == "updated"
    paths = client("GET", "/openapi.json").json()["paths"]
    assert list(paths) == ["/items/{item}"]
    assert set(paths["/items/{item}"]) == {"get", "post"}
    for method, kind in [("get", "integer"), ("post", "string")]:
        assert paths["/items/{item}"][method]["parameters"] == [
            {"name": "item", "in": "path", "required": True, "schema": {"type": kind}}
        ]


def test_differently_named_single_and_catchall_gets_keep_their_paths_and_parameters(
    tmp_path, isolated_project_imports, offline_build
):
    write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/pages/slug_/route.py": "def GET(slug: str):\n    return slug\n",
            "app/pages/rest__/route.py": "def GET(rest: str):\n    return rest\n",
        },
    )
    client = make_client(create_app(tmp_path / "app"))
    assert client("GET", "/pages/about").json() == "about"
    assert client("GET", "/pages/a/b").json() == "a/b"
    schema = client("GET", "/openapi.json")
    assert schema.status_code == 200
    paths = schema.json()["paths"]
    assert set(paths) == {"/pages/{slug}", "/pages/{rest}"}
    built = build(tmp_path, platform=None, **offline_build())
    assert json.loads((built / "static/openapi.json").read_bytes())["paths"] == paths
    for name in ("slug", "rest"):
        assert paths[f"/pages/{{{name}}}"]["get"]["parameters"] == [
            {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
        ]


def test_openapi_operation_ids_are_unique_and_stable():
    @openapi(operation_id="get__a_b")
    def explicit():
        pass

    routes = [("/a_b", lambda: None), ("/a-b", lambda: None), ("/custom", explicit)]

    def ids(entries):
        app = Chano()
        for path, handler in entries:
            app.add_route(path, handler, ["GET"])
        paths = make_client(app)("GET", "/openapi.json").json()["paths"]
        return {
            path: operations["get"]["operationId"] for path, operations in paths.items()
        }

    result = ids(routes)
    assert result["/custom"] == "get__a_b"
    assert len(set(result.values())) == len(routes)
    assert result == ids(reversed(routes))


def test_openapi_reports_unrepresentable_duplicate_operations():
    app = Chano()
    app.add_route("/items/{item}", lambda: None, ["GET"])
    app.add_route("/items/{item:path}", lambda: None, ["GET"])
    with pytest.raises(ValueError, match=r"GET /items/\{item\}"):
        app.openapi()


def test_openapi_rejects_duplicate_explicit_operation_ids():
    @openapi(operation_id="items")
    def items():
        pass

    app = Chano()
    app.add_route("/items", items, ["GET", "POST"])
    with pytest.raises(ValueError, match="duplicate OpenAPI operationId 'items'"):
        app.openapi()


@pytest.mark.parametrize(
    "pyproject,expected",
    [
        (
            '[project]\nname = "shop-api"\nversion = "2.3.4"\n',
            {"title": "shop-api", "version": "2.3.4"},
        ),
        (
            '[project]\nname = "shop-api"\ndynamic = ["version"]\n',
            {"title": "shop-api", "version": "0.1.0"},
        ),
        ("", {"title": "Chano", "version": "0.1.0"}),
    ],
    ids=["name-and-version", "dynamic-version", "no-project-table"],
)
def test_openapi_info_comes_from_project_metadata(
    tmp_path, isolated_project_imports, pyproject, expected
):
    write_project(
        tmp_path,
        {"pyproject.toml": pyproject, "app/route.py": "def GET(): return 1\n"},
    )
    app_dir = tmp_path / "app"

    served = make_client(create_app(app_dir))("GET", "/openapi.json").json()
    assert served["info"] == expected
    assert create_route_app(app_dir, "index").openapi()["info"] == expected
    assert create_app(app_dir, title="Custom").openapi()["info"] == {
        **expected,
        "title": "Custom",
    }
