import asyncio
import time
from importlib import import_module

import httpx
import pytest

from chano import create_app
from tests.helpers import REPO_ROOT, make_client


@pytest.fixture(scope="module")
def pulse_app(isolated_module_imports):
    with pytest.MonkeyPatch.context() as env:
        env.delenv("VERCEL_ENV", raising=False)
        env.setenv("PULSE_DATABASE_URL", "sqlite:///:memory:")
        env.setenv("PULSE_SESSION_SECRET", "local-test-secret")
        app = create_app(REPO_ROOT / "examples/htmx-incidents/app")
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
