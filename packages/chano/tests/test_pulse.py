import asyncio
import json
import re
import shutil
import subprocess
import sys
import time
from importlib import import_module

import httpx
import pytest

from chano import create_app
from tests.helpers import REPO_ROOT, make_client, make_dist

PULSE = REPO_ROOT / "examples/htmx-incidents"
PROBLEM = "application/problem+json"
ENVELOPE = "application/vnd.pulse+json"
JSON_HEADERS = {"Accept": "application/json"}


def test_pulse_unmatched_and_built_404(tmp_path, pulse_app, offline_build):
    root = tmp_path / "pulse"
    root.mkdir()
    for name in ("app", "ui", "styles"):
        shutil.copytree(PULSE / name, root / name)
    for name in (
        "auth.py",
        "models.py",
        "store.py",
        "package.json",
        "package-lock.json",
    ):
        shutil.copyfile(PULSE / name, root / name)
    for suffix in ("", "-wal", "-shm"):
        (root / f"pulse.db{suffix}").touch()
    # Simulate an already compiled stylesheet so the build needs neither Node nor uv.
    (root / "public").mkdir()
    stylesheet = b"body{color:black}"
    (root / "public/app.css").write_bytes(stylesheet)
    config = (PULSE / "pyproject.toml").read_text()
    (root / "pyproject.toml").write_text(config.split("[[tool.chano.assets]]", 1)[0])

    # A separate process isolates SQLStruct's global table registry.
    options = offline_build(
        make_dist("vercel-queue", "vercel/queue")
        | make_dist("python-multipart", "python_multipart")
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from chano.build import build; "
            "build('.', dependency_store=sys.argv[1], check_imports=False)",
            str(options["dependency_store"]),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    output = root / ".vercel/output"

    client = make_client(pulse_app)
    html = client("GET", "/nowhere", headers={"Accept": "text/html"})
    problem = client("GET", "/nowhere", headers=JSON_HEADERS)

    assert html.status_code == problem.status_code == 404
    assert html.headers["content-type"].startswith("text/html")
    assert html.headers["vary"] == problem.headers["vary"] == "Accept"
    assert "<!doctype html>" in html.text and "alert-error" in html.text
    assert "<title>Error 404 — Pulse</title>" in html.text
    assert problem.headers["content-type"] == PROBLEM
    assert problem.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": 404,
        "detail": "Not Found",
    }
    static_html = (output / "static/404.html").read_text()
    # The copied project has its own stylesheet and therefore its own asset URL.
    css_href = r'href="/app\.css[^"]*"'
    assert re.sub(css_href, "", static_html) == re.sub(css_href, "", html.text)
    assert (output / "static/404.json").read_bytes() == problem.content
    assert (output / "static/app.css").read_bytes() == stylesheet

    routes = json.loads((output / "config.json").read_bytes())["routes"]
    error_routes = routes[routes.index({"handle": "error"}) + 1 :]
    assert [route["dest"] for route in error_routes] == ["/404.json", "/404.html"]
    for route in error_routes:
        assert route["status"] == 404 and route["headers"]["Vary"] == "Accept"
        assert re.fullmatch(route["src"], "/nowhere")
    [selector] = error_routes[0]["has"]
    assert (selector["type"], selector["key"]) == ("header", "accept")
    assert re.search(selector["value"]["re"], "application/json")
    assert not re.search(selector["value"]["re"], "text/html")
    assert "has" not in error_routes[1]

    functions = list((output / "functions").rglob("*.func"))
    assert any(
        (f / "app/_console/incidents/incident_id_/attachments/route.py").is_file()
        for f in functions
    )
    for function in functions:
        assert not list(function.glob("pulse.db*"))
        assert not (function / "styles").exists()
        assert not list(function.glob("package*.json"))


@pytest.fixture(scope="module")
def pulse_app(isolated_module_imports):
    with pytest.MonkeyPatch.context() as env:
        env.delenv("VERCEL_ENV", raising=False)
        env.setenv("PULSE_DATABASE_URL", "sqlite:///:memory:")
        env.setenv("PULSE_SESSION_SECRET", "local-test-secret")
        app = create_app(PULSE / "app")
        store = import_module("store").store
        try:
            yield app
        finally:
            store.engine.dispose()


def test_pulse_login_and_console_navigation(pulse_app):
    hx = {"HX-Request": "true"}
    vary = {
        "accept",
        "hx-request",
        "hx-target",
        "hx-request-type",
        "hx-boosted",
        "hx-history-restore-request",
    }

    async def navigate():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pulse_app),
            base_url="http://test",
            follow_redirects=False,
        ) as client:
            login = await client.post(
                "/login",
                data={"email": "maya@pulse.dev", "password": "pulse"},
                headers=hx,
            )
            console = login.headers["hx-redirect"]
            assert console == "/incidents"
            for headers in (
                {},
                {**hx, "HX-Request-Type": "full"},
                {**hx, "HX-Boosted": "true", "HX-Request-Type": "partial"},
                {**hx, "HX-History-Restore-Request": "true"},
            ):
                page = await client.get("/incidents", headers=headers)
                assert "<html" in page.text and 'id="console-main"' in page.text
                assert {
                    t.strip().lower() for t in page.headers["vary"].split(",")
                } == vary

            for target in ("main#console-main", "#console-main"):
                slot = await client.get(
                    "/incidents", headers={**hx, "HX-Target": target}
                )
                assert "<html" not in slot.text and 'id="console-main"' not in slot.text
                assert (
                    "<title>Incidents" in slot.text
                    and '<hx-partial hx-target="#console-nav"' in slot.text
                )
                assert 'id="incidents-table"' in slot.text
                assert {
                    t.strip().lower() for t in slot.headers["vary"].split(",")
                } == vary

            table = await client.get(
                "/incidents", headers={**hx, "HX-Target": "div#incidents-table"}
            )
            assert 'id="incidents-table"' in table.text
            assert "<html" not in table.text and "<title>" not in table.text
            api = await client.get("/incidents", headers={"Accept": "application/json"})
            assert api.json()["items"][0]["key"] in table.text
            assert api.headers["vary"].lower() == "accept"

    asyncio.run(navigate())


DEMO_LOGIN = {"email": "maya@pulse.dev", "password": "pulse"}


@pytest.mark.parametrize(
    "target", ["//example.com", "/\\example.com", "/invalid\tpath", "relative"]
)
def test_login_rejects_nonlocal_or_malformed_targets(pulse_app, target):
    client = make_client(pulse_app)
    page = client(
        "GET",
        "/login",
        params={"next": target},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert page.json()["next_url"] == "/incidents"
    login = client(
        "POST",
        "/login",
        data={**DEMO_LOGIN, "next_url": target},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert login.headers["hx-redirect"] == "/incidents"


def test_login_preserves_local_paths_and_queries(pulse_app):
    target = "/incidents/inc-101/updates?page=2"
    response = make_client(pulse_app)(
        "GET",
        "/login",
        params={"next": target},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert response.json()["next_url"] == target


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Accept": "text/html"}, 303),
        ({"HX-Request": "true"}, 200),
        ({"Accept": "application/json"}, 401),
    ],
)
def test_console_challenges_are_not_cacheable(pulse_app, headers, status):
    response = make_client(pulse_app)(
        "GET", "/incidents", headers=headers, follow_redirects=False
    )
    assert response.status_code == status
    assert "no-store" in response.headers["cache-control"]


def test_personalized_console_is_not_cacheable(pulse_app):
    client = make_client(pulse_app)
    login = client("POST", "/login", data=DEMO_LOGIN, follow_redirects=False)
    response = client(
        "GET",
        "/incidents",
        headers={"cookie": login.headers["set-cookie"].split(";", 1)[0]},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.parametrize("path", ["/login", "/logout"])
def test_session_cookie_secure_on_https(pulse_app, path):
    response = make_client(pulse_app)(
        "POST", f"https://test{path}", data=DEMO_LOGIN, follow_redirects=False
    )
    cookie = response.headers["set-cookie"].lower().split("; ")
    assert {"secure", "httponly", "samesite=lax"} <= set(cookie)


def test_expired_session_is_refused_even_if_client_sends_cookie(pulse_app, monkeypatch):
    client = make_client(pulse_app)
    login = client("POST", "/login", data=DEMO_LOGIN, follow_redirects=False)
    cookie = login.headers["set-cookie"].split(";", 1)[0]
    future = time.time() + 86401
    monkeypatch.setattr(time, "time", lambda: future)
    response = client(
        "GET",
        "/incidents",
        headers={"cookie": cookie, "Accept": "application/json"},
        follow_redirects=False,
    )
    assert response.status_code == 401


def test_malformed_session_is_refused(pulse_app):
    response = make_client(pulse_app)(
        "GET",
        "/incidents",
        headers={"cookie": "pulse_session=not-a-session", "Accept": "application/json"},
        follow_redirects=False,
    )
    assert response.status_code == 401


def test_full_htmx_request_keeps_incidents_page_controls(pulse_app):
    client = make_client(pulse_app)
    login = client("POST", "/login", data=DEMO_LOGIN, follow_redirects=False)
    cookie = login.headers["set-cookie"].split(";", 1)[0]
    page = client(
        "GET",
        "/incidents",
        headers={
            "cookie": cookie,
            "HX-Request": "true",
            "HX-Request-Type": "full",
            "HX-Target": "div#incidents-table",
        },
        follow_redirects=False,
    )
    assert "<html" in page.text and 'id="incident-stats"' in page.text


@pytest.fixture
def pulse_session(pulse_app):
    client = make_client(pulse_app)
    login = client("POST", "/login", data=DEMO_LOGIN, follow_redirects=False)
    return client, {"Cookie": login.headers["set-cookie"].split(";", 1)[0]}


def test_pulse_problem_recovery(pulse_app, pulse_session):
    client, session = pulse_session
    unauthenticated = make_client(pulse_app)("GET", "/incidents", headers=JSON_HEADERS)
    missing = client("GET", "/incidents/missing", headers={**session, **JSON_HEADERS})
    invalid = client(
        "GET", "/incidents?page=not-an-int", headers={**session, **JSON_HEADERS}
    )
    for response, status, detail in (
        (unauthenticated, 401, "Authentication required"),
        (missing, 404, "Incident 'missing' not found"),
        (invalid, 422, "Correct the invalid request fields and try again."),
    ):
        assert response.status_code == status, response.text
        assert response.headers["content-type"] == PROBLEM
        problem = response.json()
        assert problem["type"] == "about:blank"
        assert problem["title"]
        assert problem["status"] == status
        assert problem["detail"] == detail
        assert ("errors" in problem) == (status == 422)
    assert "no-store" in unauthenticated.headers["cache-control"]
    assert invalid.json()["errors"][0]["loc"] == ["query", "page"]
    assert invalid.json()["errors"][0]["msg"]

    html = client(
        "GET", "/incidents/missing", headers={**session, "Accept": "text/html"}
    )
    assert html.status_code == 404
    assert "<!doctype html>" in html.text and "alert-error" in html.text

    schema = client("GET", "/openapi.json").json()
    responses = schema["paths"]["/incidents/{incident_id}"]["get"]["responses"]
    login_responses = schema["paths"]["/login"]["post"]["responses"]
    for response in (login_responses["401"], responses["404"], responses["422"]):
        assert response["content"][PROBLEM]["schema"] == {
            "$ref": "#/components/schemas/Problem"
        }
    problem = schema["components"]["schemas"]["Problem"]
    assert {"type", "title", "status", "detail", "errors"} == set(problem["properties"])
    assert problem["properties"]["status"]["type"] == "integer"


@pytest.mark.parametrize(
    ("path", "template", "model"),
    [
        ("/incidents", "/incidents", "IncidentListPage"),
        ("/incidents/inc-101", "/incidents/{incident_id}", "IncidentDetail"),
    ],
)
def test_pulse_vendor_json_envelope(pulse_session, path, template, model):
    client, session = pulse_session
    plain = client("GET", path, headers={**session, **JSON_HEADERS})
    wrapped = client(
        "GET", path, headers={**session, "Accept": ENVELOPE, "HX-Request": "true"}
    )
    assert plain.status_code == wrapped.status_code == 200
    assert plain.headers["content-type"] == "application/json"
    assert wrapped.headers["content-type"] == ENVELOPE
    assert wrapped.headers["vary"].lower() == "accept"
    assert wrapped.json() == {"service": "pulse", "data": plain.json()}

    schema = client("GET", "/openapi.json").json()
    content = schema["paths"][template]["get"]["responses"]["200"]["content"]
    assert content["application/json"]["schema"] == {
        "$ref": f"#/components/schemas/{model}"
    }
    envelope_name = content[ENVELOPE]["schema"]["$ref"].removeprefix(
        "#/components/schemas/"
    )
    assert envelope_name.startswith("PulseEnvelope")
    properties = schema["components"]["schemas"][envelope_name]["properties"]
    assert properties["service"] == {"type": "string"}
    assert properties["data"] == {"$ref": f"#/components/schemas/{model}"}


def test_pulse_multipart_attachment(pulse_session):
    client, session = pulse_session
    path = "/incidents/inc-101"
    attachments = f"{path}/attachments"
    html_headers = {**session, "Accept": "text/html"}
    page = client("GET", path, headers=html_headers)
    assert f'hx-post="{attachments}"' in page.text
    assert 'enctype="multipart/form-data"' in page.text
    assert 'type="file" name="file"' in page.text

    hx = client(
        "POST",
        attachments,
        headers={**html_headers, "HX-Request": "true", "HX-Target": "#timeline-list"},
        files={"file": ("<trace>.txt", b"trace", "text/plain")},
        data={"caption": "<script>alert(1)</script>"},
    )
    assert hx.status_code == 201, hx.text
    assert hx.headers["content-type"].startswith("text/html")
    assert hx.text.startswith("<li ") and "<html" not in hx.text
    assert "&lt;trace&gt;.txt (text/plain, 5 bytes)" in hx.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in hx.text
    assert "<script>" not in hx.text

    json_headers = {**session, **JSON_HEADERS}
    api = client(
        "POST",
        attachments,
        headers=json_headers,
        files={"file": ("trace.bin", b"\x00\x01", "application/octet-stream")},
    )
    assert api.status_code == 201, api.text
    entry = api.json()
    assert entry["message"] == "Attached trace.bin (application/octet-stream, 2 bytes)"
    assert entry["author"] == DEMO_LOGIN["email"] and not entry["customer_facing"]
    detail = client("GET", path, headers=json_headers).json()
    assert detail["incident"]["status"] == entry["status"] == "resolved"
    assert entry in detail["updates"]
    assert any(
        "<trace>.txt (text/plain, 5 bytes): <script>" in update["message"]
        for update in detail["updates"]
    )

    plain = client(
        "POST",
        attachments,
        headers=html_headers,
        files={"file": ("notes.txt", b"notes")},
    )
    assert plain.status_code == 303
    assert plain.headers["location"] == path

    invalid = client(
        "POST", attachments, headers=json_headers, files={"caption": (None, "No file")}
    )
    assert invalid.status_code == 422
    assert invalid.headers["content-type"] == PROBLEM
    assert invalid.json()["errors"][0]["loc"] == ["body", "file"]

    schema = client("GET", "/openapi.json").json()
    operation = schema["paths"]["/incidents/{incident_id}/attachments"]["post"]
    body = operation["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert body["properties"]["file"] == {"type": "string", "format": "binary"}
    assert body["required"] == ["file"]
    assert body["properties"]["caption"]["type"] == "string"
