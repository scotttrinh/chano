import dataclasses
import functools
import sys
from typing import Annotated, Any

import msgspec
import pytest

from chano import (
    Body,
    Boundary,
    Chano,
    Depends,
    Header,
    create_app,
    create_route_app,
)
from chano.status import Forbidden
from tests.helpers import (
    bearer,
    make_client,
    write_project,
)

CHECKS = """\
from chano import Depends, HTTPBearer
from chano.status import Forbidden

calls = []
def user(token: str = Depends(HTTPBearer()), tenant: str = 'main') -> str:
    calls.append('user')
    return f'{token}@{tenant}'

def admin_scope():
    calls.append('admin-scope')

def admin(identity: str = Depends(user)) -> str | Forbidden:
    calls.append('admin')
    if not identity.startswith('admin@'):
        return Forbidden('Admins only')
    return identity
"""


@pytest.fixture
def protected_project(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/checks.py": CHECKS,
            "app/_staff/boundary.py": """\
from app.checks import user
from chano import Boundary, JSONResponse
from chano.status import Forbidden

def deny(request, exc: Forbidden):
    return JSONResponse({'detail': 'Staff only'}, status_code=403)

boundary = Boundary(guards=[user], recover=[deny])
""",
            "app/_staff/admin/boundary.py": """\
from chano import Boundary
from app.checks import admin, admin_scope
boundary = Boundary(guards=[admin_scope, admin])
""",
            "app/_staff/admin/route.py": """\
from chano import Depends
from app.checks import admin, calls

def GET(identity: str = Depends(admin), tenant: str = 'main'):
    calls.append('handler')
    return {'identity': identity, 'tenant': tenant}
""",
            "app/_staff/admin/reports/route.py": "def GET(): return ['q1']",
            "app/public/route.py": "def GET(): return 'public'",
        },
    )
    return tmp_path / "app"


def test_staff_route_inherits_guards_and_reuses_identity(protected_project):
    client = make_client(create_app(protected_project))
    calls = sys.modules["app.checks"].calls
    assert client("GET", "/public").json() == "public"
    missing = client("GET", "/admin/reports")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert client("DELETE", "/admin").status_code == 405
    assert client("GET", "/admin/missing").status_code == 404
    assert calls == []
    denied = client("GET", "/admin", headers=bearer("member"))
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Staff only"}
    assert calls == ["user", "admin-scope", "admin"]
    calls.clear()
    response = client("GET", "/admin?tenant=west", headers=bearer("admin"))
    assert response.json() == {"identity": "admin@west", "tenant": "west"}
    assert calls == ["user", "admin-scope", "admin", "handler"]


def test_new_route_inherits_auth_in_single_function(protected_project):
    client = make_client(create_route_app(protected_project, "admin/reports"))
    assert client("GET", "/admin/reports", headers=bearer("member")).status_code == 403
    assert client("GET", "/admin/reports", headers=bearer("admin")).json() == ["q1"]


def test_docs_describe_inherited_auth_without_running_it(protected_project):
    operations = make_client(create_app(protected_project))(
        "GET", "/openapi.json"
    ).json()["paths"]
    assert sys.modules["app.checks"].calls == []
    for path in ["/admin", "/admin/reports"]:
        op = operations[path]["get"]
        assert op["security"] == [{"HTTPBearer": []}]
        assert {"401", "403"} <= op["responses"].keys()
        assert [(p["name"], p["in"]) for p in op["parameters"]] == [("tenant", "query")]
    assert "security" not in operations["/public"]["get"]


def test_inherited_dependency_validation_stops_handler():
    calls: list[str] = []

    def check(n: int) -> int:
        calls.append("check")
        return n

    def handler(m: int = 0) -> int:
        calls.append("handler")
        return m

    app = Chano(docs=False)
    app.add_route("/", handler, methods=["GET"], boundaries=[Boundary(guards=[check])])
    response = make_client(app)("GET", "/?n=x&m=1")
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [["query", "n"]]
    assert calls == []
    assert make_client(app)("GET", "/?n=1&m=2").json() == 2
    assert calls == ["check", "handler"]


def test_docs_use_the_most_local_explanation_for_a_shared_failure():
    class Root(Forbidden):
        """Staff only"""

    class Leaf(Forbidden):
        """Admin area"""

    class Direct(Forbidden):
        """Token expired"""

    class Operation(Forbidden):
        """Not the owner"""

    def staff() -> None | Root: ...
    def admin() -> None | Leaf: ...
    def token() -> None | Direct: ...
    def implicit(): ...
    def direct(value: None = Depends(token)): ...
    def operation(value: None = Depends(token)) -> None | Operation: ...

    app = Chano()
    chain = [Boundary(guards=[staff]), Boundary(guards=[admin, token])]
    app.add_route("/implicit", implicit, ["GET"], boundaries=chain)
    app.add_route("/direct", direct, ["GET"], boundaries=chain)
    app.add_route("/operation", operation, ["GET"], boundaries=chain)
    paths = make_client(app)("GET", "/openapi.json").json()["paths"]
    assert paths["/implicit"]["get"]["responses"]["403"]["description"] == "Admin area"
    assert paths["/direct"]["get"]["responses"]["403"]["description"] == "Token expired"
    assert (
        paths["/operation"]["get"]["responses"]["403"]["description"] == "Not the owner"
    )


def test_async_callable_checks_block_the_handler():
    calls: list[str] = []

    class Deny:
        async def __call__(self) -> None:
            calls.append("deny")
            raise Forbidden("denied")

    class Value:
        async def __call__(self) -> int:
            return 5

    async def deny_later() -> None:
        calls.append("later")
        raise Forbidden("later")

    def handler(value: int = Depends(Value())) -> int:
        calls.append("handler")
        return value

    for check in (Deny(), lambda: deny_later()):
        app = Chano(docs=False)
        app.add_route(
            "/", handler, methods=["GET"], boundaries=[Boundary(guards=[check])]
        )
        calls.clear()
        response = make_client(app)("GET", "/")
        assert response.status_code == 403
        assert "handler" not in calls

    app = Chano(docs=False)
    app.add_route("/", handler, methods=["GET"])
    assert make_client(app)("GET", "/").json() == 5


def test_unhashable_guard_reused_by_handler():
    @dataclasses.dataclass
    class Role:
        calls: int = 0

        def __call__(self, x_role: Annotated[str, Header()]) -> str | Forbidden:
            self.calls += 1
            return x_role if x_role == "admin" else Forbidden("wrong role")

    role = Role()

    def handler(identity: str = Depends(role)):
        return identity

    app = Chano()
    app.add_route("/", handler, ["GET"], boundaries=[Boundary(guards=[role])])
    client = make_client(app)
    assert client("GET", "/", headers={"x-role": "admin"}).json() == "admin"
    assert role.calls == 1
    assert client("GET", "/", headers={"x-role": "member"}).status_code == 403


def test_shared_input_required_by_any_consumer():
    def check(q: str = "a") -> str:
        return q

    def handler(q: str) -> str:
        return q

    app = Chano()
    app.add_route("/", handler, methods=["GET"], boundaries=[Boundary(guards=[check])])
    client = make_client(app)
    (parameter,) = client("GET", "/openapi.json").json()["paths"]["/"]["get"][
        "parameters"
    ]
    assert (parameter["name"], parameter["required"]) == ("q", True)
    assert client("GET", "/").status_code == 422
    assert client("GET", "/?q=b").json() == "b"


class WholeA(msgspec.Struct):
    x: int


class WholeB(msgspec.Struct):
    y: int


def test_body_consumers_across_checks():
    def whole_check(a: WholeA) -> int:
        return a.x

    def embedded_check(x: Annotated[int, Body()], y: Annotated[int, Body()]) -> int:
        return x + y

    def handler(b: WholeB, x: int = Depends(whole_check)) -> list[int]:
        return [x, b.y]

    app = Chano()
    app.add_route(
        "/", handler, methods=["POST"], boundaries=[Boundary(guards=[embedded_check])]
    )
    client = make_client(app)
    schema = client("GET", "/openapi.json").json()
    body = schema["paths"]["/"]["post"]["requestBody"]
    assert body["required"] is True
    requirements = body["content"]["application/json"]["schema"]["allOf"]
    assert {r["$ref"] for r in requirements if "$ref" in r} == {
        "#/components/schemas/WholeA",
        "#/components/schemas/WholeB",
    }
    assert any(set(r.get("required", [])) == {"x", "y"} for r in requirements)
    assert client("POST", "/", json={"x": 1, "y": 2}).json() == [1, 2]
    assert client("POST", "/", json={"x": 1}).status_code == 422


def test_distinct_equal_callables_each_run():
    calls: list[str] = []

    @dataclasses.dataclass(frozen=True)
    class Gate:
        name: str
        block: bool = dataclasses.field(default=False, compare=False)

        def __call__(self) -> None:
            calls.append(f"{self.name}:{self.block}")
            if self.block:
                raise Forbidden("blocked")

    first, second = Gate("gate"), Gate("gate", block=True)

    def handler() -> str:
        calls.append("handler")
        return "ok"

    app = Chano(docs=False)
    app.add_route(
        "/",
        handler,
        methods=["GET"],
        boundaries=[Boundary(guards=[first]), Boundary(guards=[second])],
    )
    response = make_client(app)("GET", "/")
    assert response.status_code == 403
    assert calls == ["gate:False", "gate:True"]


def test_bound_method_check_runs_once():
    class Guard:
        def __init__(self) -> None:
            self.calls = 0

        def check(self) -> int:
            self.calls += 1
            return self.calls

    guard = Guard()

    # guard.check makes a new bound-method object on each access.
    def handler(value: int = Depends(guard.check)) -> int:
        return value

    app = Chano(docs=False)
    app.add_route(
        "/", handler, methods=["GET"], boundaries=[Boundary(guards=[guard.check])]
    )
    assert make_client(app)("GET", "/").json() == 1
    assert make_client(app)("GET", "/").json() == 2


def test_shared_inputs_keep_every_constraint():
    def check(
        n: Annotated[int, msgspec.Meta(ge=0)],
        x: Annotated[int, msgspec.Meta(ge=0), Body()],
        y: Annotated[int, Body()],
    ) -> None:
        return None

    def handler(
        n: Annotated[int, msgspec.Meta(le=10)],
        x: Annotated[int, msgspec.Meta(le=10), Body()],
        z: Annotated[int, Body()],
    ) -> list[int]:
        return [n, x]

    app = Chano()
    app.add_route(
        "/",
        handler,
        methods=["POST"],
        boundaries=[Boundary(guards=[check])],
    )
    client = make_client(app)
    operation = client("GET", "/openapi.json").json()["paths"]["/"]["post"]
    parameters = {p["name"]: p for p in operation["parameters"]}
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    for combined in (parameters["n"]["schema"], schema["properties"]["x"]):
        assert any(part.get("minimum") == 0 for part in combined["allOf"])
        assert any(part.get("maximum") == 10 for part in combined["allOf"])
    assert set(schema["required"]) == {"x", "y", "z"}

    def post(n: int, x: int) -> int:
        return client("POST", f"/?n={n}", json={"x": x, "y": 0, "z": 0}).status_code

    assert post(5, 5) == 200
    assert post(-1, 5) == post(11, 5) == 422
    assert post(5, -1) == post(5, 11) == 422


def sync_gen_check():
    yield


async def async_gen_check():
    yield


class GeneratorCall:
    def __call__(self):
        yield


class AsyncGeneratorCall:
    async def __call__(self):
        yield


GENERATOR_CHECKS = [
    pytest.param(sync_gen_check, id="sync"),
    pytest.param(async_gen_check, id="async"),
    pytest.param(GeneratorCall(), id="sync-instance"),
    pytest.param(AsyncGeneratorCall(), id="async-instance"),
]


@pytest.mark.parametrize("check", GENERATOR_CHECKS)
def test_generator_checks_are_rejected(check):
    def handler() -> str:
        return "ok"

    with pytest.raises(TypeError, match="generator"):
        Chano().add_route(
            "/", handler, methods=["GET"], boundaries=[Boundary(guards=[check])]
        )


def test_mixed_list_and_scalar_query_inputs_are_rejected():
    def check(q: list[int]) -> None:
        return None

    def handler(q: int = 0) -> int:
        return q

    app = Chano()
    app.add_route("/", handler, methods=["GET"], boundaries=[Boundary(guards=[check])])
    with pytest.raises(ValueError, match="'q'"):
        app.openapi()


def test_header_inputs_merge_case_insensitively():
    def check(key: Annotated[str, Header(alias="X-Key")]) -> str:
        return key

    def handler(
        key: Annotated[str, msgspec.Meta(min_length=2), Header(alias="x-key")] = "",
    ) -> str:
        return key

    app = Chano()
    app.add_route("/", handler, methods=["GET"], boundaries=[Boundary(guards=[check])])
    client = make_client(app)
    (parameter,) = client("GET", "/openapi.json").json()["paths"]["/"]["get"][
        "parameters"
    ]
    assert (parameter["name"], parameter["in"]) == ("X-Key", "header")
    assert parameter["required"] is True
    assert parameter["schema"] == {
        "allOf": [{"type": "string"}, {"type": "string", "minLength": 2}]
    }
    assert client("GET", "/").status_code == 422
    assert client("GET", "/", headers={"x-key": "a"}).status_code == 422
    assert client("GET", "/", headers={"X-KEY": "ab"}).json() == "ab"


def test_keyed_body_list_and_any_consumers():
    def check(value: Annotated[Any, Body()], tag: Annotated[str, Body()] = "") -> None:
        return None

    def handler(
        value: Annotated[list[int], Body()], note: Annotated[str, Body()] = ""
    ) -> list[int]:
        return value

    app = Chano()
    app.add_route("/", handler, methods=["POST"], boundaries=[Boundary(guards=[check])])
    client = make_client(app)
    operation = client("GET", "/openapi.json").json()["paths"]["/"]["post"]
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body["properties"]["value"] == {
        "allOf": [{}, {"type": "array", "items": {"type": "integer"}}]
    }
    assert client("POST", "/", json={"value": [1, 2]}).json() == [1, 2]
    assert client("POST", "/", json={"value": 1}).status_code == 422


def test_checks_returning_generators_fail_closed():
    calls: list[str] = []

    def gen():
        calls.append("gen")
        yield

    async def agen():
        calls.append("agen")
        yield

    @functools.wraps(gen)
    def wrapped():
        return gen()

    @functools.wraps(agen)
    def awrapped():
        return agen()

    def needs_wrapped(value: Any = Depends(wrapped)) -> None:
        return None  # a Depends may take a generator as an ordinary value

    def handler() -> str:
        calls.append("handler")
        return "ok"

    cases = [
        [[wrapped]],
        [[awrapped]],
        # The earlier check's Depends puts the generator in the shared cache.
        [[needs_wrapped], [wrapped]],
    ]
    for guards_groups in cases:
        app = Chano(docs=False)
        app.add_route(
            "/",
            handler,
            methods=["GET"],
            boundaries=[Boundary(guards=g) for g in guards_groups],
        )
        calls.clear()
        response = make_client(app)("GET", "/")
        assert response.status_code == 500
        assert "handler" not in calls


def bool_guard() -> bool:
    return False


async def optional_bool_guard() -> bool | None:
    return False


@pytest.mark.parametrize("guard", [bool_guard, optional_bool_guard])
def test_guards_annotated_to_return_bool_are_rejected(guard):
    def handler() -> str:
        return "ok"

    with pytest.raises(TypeError, match=r"guard .*bool.*never blocks.*Forbidden"):
        Chano().add_route(
            "/", handler, methods=["GET"], boundaries=[Boundary(guards=[guard])]
        )


def test_only_a_response_from_a_guard_blocks_the_request():
    def falsy():
        return False

    def blocking(deny: bool = False) -> None | Forbidden:
        return Forbidden("denied") if deny else None

    def handler(seen: bool = Depends(falsy)) -> dict[str, bool]:
        return {"seen": seen}

    app = Chano()
    boundary = Boundary(guards=[falsy, blocking])
    app.add_route("/", handler, methods=["GET"], boundaries=[boundary])
    client = make_client(app)

    allowed = client("GET", "/")
    assert (allowed.status_code, allowed.json()) == (200, {"seen": False})
    assert client("GET", "/?deny=1").status_code == 403
