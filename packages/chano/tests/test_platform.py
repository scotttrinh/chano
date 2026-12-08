import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from chano import (
    Request,
    create_app,
)
from tests.helpers import (
    http_scope,
    make_client,
    wait_for_disconnect,
    write_project,
)


def platform_request(headers: dict[str, str], client=("10.0.0.9", 5000)) -> Request:
    scope = http_scope(
        "GET", "/s", headers=[(k.encode(), v.encode()) for k, v in headers.items()]
    )
    if client is not None:
        scope["client"] = client
    return Request(scope, wait_for_disconnect)


VERCEL_HEADERS = {
    "x-vercel-id": "iad1::abc12-1700000000000-deadbeef",
    "x-real-ip": "203.0.113.7",
    "x-forwarded-for": "198.51.100.1, 10.0.0.1",
    "x-vercel-ip-country": "US",
    "x-vercel-ip-country-region": "CA",
    "x-vercel-ip-city": "S%C3%A3o%20Paulo",
    "x-vercel-ip-latitude": "37.7749",
    "x-vercel-ip-longitude": "-122.4194",
    "x-vercel-ip-postal-code": "94103",
}


def test_platform_metadata_through_create_app(tmp_path, isolated_project_imports):
    write_project(
        tmp_path,
        {
            "app/route.py": (
                "import msgspec\n"
                "from chano import Request\n\n"
                "def GET(request: Request):\n"
                "    return {'id': request.id, 'ip': request.ip,\n"
                "            'geo': msgspec.structs.asdict(request.geo)}\n"
            )
        },
    )
    request = make_client(create_app(tmp_path / "app"))
    body = request("GET", "/", headers=VERCEL_HEADERS).json()
    assert body == {
        "id": "iad1::abc12-1700000000000-deadbeef",
        "ip": "203.0.113.7",
        "geo": {
            "country": "US",
            "region": "CA",
            "city": "São Paulo",
            "latitude": "37.7749",
            "longitude": "-122.4194",
            "postal_code": "94103",
        },
    }
    first, second = request("GET", "/").json(), request("GET", "/").json()
    assert re.fullmatch(r"[0-9a-f]{32}", first["id"])
    assert uuid.UUID(hex=first["id"]).version == 4
    assert first["id"] != second["id"]
    assert first["ip"] == "127.0.0.1"
    assert first["geo"] == dict.fromkeys(body["geo"])


@pytest.mark.parametrize(
    ("headers", "client", "expected"),
    [
        (
            {"x-real-ip": "203.0.113.7", "x-forwarded-for": "1.1.1.1"},
            None,
            "203.0.113.7",
        ),
        (
            {"x-forwarded-for": " 198.51.100.1 , 10.0.0.1, 10.0.0.2"},
            None,
            "198.51.100.1",
        ),
        ({"x-forwarded-for": "198.51.100.1"}, ("10.0.0.9", 1), "198.51.100.1"),
        ({}, ("10.0.0.9", 5000), "10.0.0.9"),
        ({}, None, None),
        ({}, (), None),
    ],
)
def test_platform_client_ip_sources(headers, client, expected):
    assert platform_request(headers, client=client).ip == expected


def test_platform_ip_from_repeated_forwarded_headers():
    request = platform_request({}, client=None)
    request.scope["headers"] = [
        (b"X-Forwarded-For", b" 198.51.100.1, 10.0.0.2"),
        (b"x-forwarded-for", b"10.0.0.1"),
    ]
    assert request.ip == "198.51.100.1"
    # Request.headers keeps its last-value-wins behavior.
    assert request.headers["x-forwarded-for"] == "10.0.0.1"


def test_platform_request_id_under_concurrent_reads():
    request = platform_request({})
    barrier = threading.Barrier(8)

    def read(_):
        barrier.wait()
        return request.id

    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(read, range(8)))
    assert len(ids) == 1
