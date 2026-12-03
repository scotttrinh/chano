import asyncio
import time
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Annotated, Any

import httpx
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from chano import (
    Chano,
    Cookie,
    Depends,
    JSONResponse,
    Request,
    Response,
    SSEResponse,
    StreamingResponse,
)
from tests.helpers import (
    make_client,
    stream_app,
)


def test_cookie_parameters():
    app = Chano()

    def current_user(session: Annotated[str, Cookie()]) -> str:
        return f"user:{session}"

    def handler(
        user: str = Depends(current_user),
        count: Annotated[int, Cookie()] = 0,
        theme: Annotated[str | None, Cookie(alias="ui-theme")] = None,
    ):
        return {"user": user, "count": count, "theme": theme}

    app.add_route("/c", handler, ["GET"])
    request = make_client(app)

    response = request("GET", "/c", headers={"cookie": "session=s1"})
    assert response.json() == {"user": "user:s1", "count": 0, "theme": None}

    cookie = "session=s1; count=7; ui-theme=dark; theme=ignored"
    response = request("GET", "/c", headers={"cookie": cookie})
    assert response.json() == {"user": "user:s1", "count": 7, "theme": "dark"}

    response = request("GET", "/c", headers={"cookie": "count=many"})
    assert response.status_code == 422
    locs = [error["loc"] for error in response.json()["detail"]]
    assert locs == [["cookie", "session"], ["cookie", "count"]]

    parameters = app.openapi()["paths"]["/c"]["get"]["parameters"]
    assert [(p["name"], p["in"], p["required"]) for p in parameters] == [
        ("session", "cookie", True),
        ("count", "cookie", False),
        ("ui-theme", "cookie", False),
    ]


@given(
    value=st.text(
        st.characters(codec="latin-1", exclude_categories=("Cc", "Cf")), max_size=64
    )
)
@example(value='é; "x=y"\\z')
def test_cookie_survives_a_client_session(value):
    app = Chano(docs=False)

    def login():
        response = Response()
        response.set_cookie("session", value)
        return response

    def account(session: Annotated[str, Cookie()]):
        return session

    def logout():
        response = Response()
        response.delete_cookie("session")
        return response

    app.add_route("/login", login, ["POST"])
    app.add_route("/account", account, ["GET"])
    app.add_route("/logout", logout, ["POST"])

    async def visit():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test.local"
        ) as client:
            assert (await client.post("/login")).status_code == 200
            assert (await client.get("/account")).json() == value
            await client.post("/logout")
            assert (await client.get("/account")).status_code == 422

    asyncio.run(visit())


def test_cookie_parser_keeps_first_value_across_header_lines():
    app = Chano()

    def echo(request: Request):
        return request.cookies

    app.add_route("/", echo, ["GET"])
    headers = [
        ("Cookie", "session=local; ignored;  theme = dark"),
        ("Cookie", "session=global; token=x=="),
    ]
    assert make_client(app)("GET", "/", headers=headers).json() == {
        "session": "local",
        "theme": "dark",
        "token": "x==",
    }


def test_set_cookie_and_delete_cookie():
    def factory():
        response = Response("ok")
        response.set_cookie("session", "abc")
        response.set_cookie(
            "prefs",
            "a b",
            max_age=3600,
            expires=datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC),
            path="/app",
            domain="example.com",
            secure=False,
            httponly=False,
            samesite="strict",
        )
        response.set_cookie("third", "x", samesite=None)
        response.delete_cookie("old", path="/app", domain="example.com")
        return response

    response = make_client(stream_app(factory))("GET", "/s")
    cookies = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        cookies.load(header)
    assert {k: v for k, v in cookies["session"].items() if v} == {
        "httponly": True,
        "secure": True,
        "path": "/",
        "samesite": "Lax",
    }
    assert {k: v for k, v in cookies["prefs"].items() if v} == {
        "domain": "example.com",
        "expires": "Wed, 02 Jan 2030 03:04:05 GMT",
        "max-age": "3600",
        "path": "/app",
        "samesite": "Strict",
    }
    assert not cookies["third"]["samesite"]
    assert {k: v for k, v in cookies["old"].items() if v} == {
        "domain": "example.com",
        "expires": "Thu, 01 Jan 1970 00:00:00 GMT",
        "httponly": True,
        "max-age": "0",
        "path": "/app",
        "samesite": "Lax",
        "secure": True,
    }

    response = Response()
    with pytest.raises(ValueError, match="samesite"):
        response.set_cookie("bad", samesite="sometimes")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="invalid cookie name"):
        response.set_cookie("bad key", "x")


@pytest.mark.parametrize(
    "make_response",
    [
        lambda: JSONResponse({}),
        lambda: StreamingResponse(iter([b"x"])),
        lambda: SSEResponse(iter(["x"])),
    ],
)
def test_set_cookie_on_every_response_type(make_response):
    def factory():
        response = make_response()
        response.set_cookie("a", "1")
        response.set_cookie("b", "2")
        return response

    a, b = make_client(stream_app(factory))("GET", "/s").headers.get_list("set-cookie")
    assert a.startswith("a=1; ") and b.startswith("b=2; ")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"value": "東京"},
        {"path": "/東京"},
        {"domain": "例え.jp"},
        {"expires": "Wed, 東京"},
        {"path": "/a; Domain=evil.com"},
        {"path": "/a\r\nX-Injected: 1"},
        {"domain": "example.com\n"},
    ],
)
def test_set_cookie_rejects_unencodable_values(kwargs):
    params: dict[str, Any] = {"value": "x", **kwargs}
    with pytest.raises(ValueError, match="cookie"):
        Response().set_cookie("city", **params)

    def handler():
        response = Response("ok")
        response.set_cookie("city", **params)
        return response

    # The error surfaces in the handler, so the client gets a whole 500
    # instead of a crash while sending headers.
    response = make_client(stream_app(handler))("GET", "/s")
    assert (response.status_code, response.text) == (500, "Internal Server Error")


@pytest.mark.parametrize("lifetime", [-1, 0, 1])
def test_relative_cookie_expiry_matches_numeric_seconds(lifetime, monkeypatch):
    now = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    monkeypatch.setattr(time, "time", now.timestamp)

    def headers(duration):
        def handler():
            response = Response("ok")
            response.set_cookie("relative", max_age=duration, expires=duration)
            response.set_cookie("absolute", expires=datetime(1970, 1, 1, tzinfo=UTC))
            return response

        return make_client(stream_app(handler))("GET", "/s").headers.get_list(
            "set-cookie"
        )

    sent = headers(timedelta(seconds=lifetime))
    assert sent == headers(lifetime)
    cookies = SimpleCookie()
    for header in sent:
        cookies.load(header)
    assert cookies["relative"]["max-age"] == str(lifetime)
    assert cookies["relative"]["expires"] == (
        now + timedelta(seconds=lifetime)
    ).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert cookies["absolute"]["expires"] == "Thu, 01 Jan 1970 00:00:00 GMT"


@given(st.integers(min_value=-86_400, max_value=86_400))
def test_cookie_max_age_wire_is_signed_whole_seconds(seconds):
    def handler():
        response = Response("ok")
        response.set_cookie("numeric", max_age=seconds)
        response.set_cookie("duration", max_age=timedelta(seconds=seconds))
        return response

    cookies = SimpleCookie()
    for header in make_client(stream_app(handler))("GET", "/s").headers.get_list(
        "set-cookie"
    ):
        cookies.load(header)
    assert (
        cookies["numeric"]["max-age"] == cookies["duration"]["max-age"] == str(seconds)
    )


@pytest.mark.parametrize("field", ["max_age", "expires"])
@pytest.mark.parametrize("value", [True, 1.5, 10**100, timedelta(microseconds=-1)])
def test_cookie_rejects_invalid_whole_seconds(field, value):
    with pytest.raises(ValueError, match=field):
        Response().set_cookie("session", **{field: value})


def test_cookie_expires_rejects_out_of_range_http_date():
    with pytest.raises(ValueError, match="expires.*HTTP date out of range"):
        Response().set_cookie("session", expires=timedelta(days=999_999_999))
