import pytest

from chano import Chano, JSONResponse, RedirectResponse, Response
from tests.helpers import make_client


@pytest.mark.parametrize(
    ("response_type", "payload"), [(Response, "abc"), (JSONResponse, {"x": 1})]
)
@pytest.mark.parametrize("status", [103, 204, 304])
def test_buffered_bodyless_status(response_type, payload, status):
    app = Chano()
    app.add_route("/", lambda: response_type(payload, status_code=status), ["GET"])
    response = make_client(app)("GET", "/")
    assert (response.status_code, response.content) == (status, b"")
    assert "content-length" not in response.headers
    assert "content-type" not in response.headers


def test_no_content_preserves_explicit_headers_except_content_length():
    app = Chano()
    headers = {
        "Content-Type": "application/example",
        "Content-Length": "5",
        "ETag": '"v1"',
    }
    app.add_route(
        "/", lambda: JSONResponse("old", status_code=204, headers=headers), ["GET"]
    )
    response = make_client(app)("GET", "/")
    assert (response.status_code, response.content) == (204, b"")
    assert response.headers["content-type"] == "application/example"
    assert response.headers["etag"] == '"v1"'
    assert "content-length" not in response.headers


def test_redirect_encodes_location_and_preserves_headers():
    app = Chano()
    app.add_route(
        "/",
        lambda: RedirectResponse(
            "/snowman/☃?next=a%2Fb&value=x y#here",
            headers={"Cache-Control": "no-store"},
        ),
        ["GET"],
    )
    response = make_client(app)("GET", "/")
    assert response.status_code == 307
    assert (
        response.headers["location"] == "/snowman/%E2%98%83?next=a%2Fb&value=x%20y#here"
    )
    assert response.headers["cache-control"] == "no-store"
