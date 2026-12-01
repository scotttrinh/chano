import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from chano.build import build
from tests.helpers import AUTH, EXAMPLE, HOST_PYTHON, invoke


def exercise_item_api(request: Callable[..., httpx.Response]) -> None:
    path = "/api/items/42"
    item = {"name": "notebook", "price": 3.5}
    fetched = request("GET", f"{path}?verbose=true")
    assert fetched.status_code == 200
    assert fetched.json() == {"item_id": 42, "verbose": True}

    invalid_path = request("GET", "/api/items/nope")
    assert invalid_path.status_code == 422
    assert invalid_path.json()["detail"][0]["loc"] == ["path", "item_id"]

    challenge = request("PUT", path, json=item)
    assert challenge.status_code == 401
    assert challenge.headers["www-authenticate"] == "Bearer"
    refused = request("PUT", path, json=item, headers={"Authorization": "Bearer wrong"})
    assert refused.status_code == 401
    assert refused.json() == {"detail": "Not authenticated"}

    invalid = request("PUT", path, json={**item, "price": -1}, headers=AUTH)
    assert invalid.status_code == 422
    assert invalid.json()["detail"][0]["loc"] == ["body", "price"]

    accepted = request("PUT", path, json=item, headers=AUTH)
    assert accepted.status_code == 200
    assert accepted.json() == item


def test_local_item_api(client):
    exercise_item_api(client)


@pytest.mark.slow
def test_deployed_item_api(tmp_path: Path, isolated_project_imports):
    output = build(EXAMPLE, python=HOST_PYTHON, platform=None, output=tmp_path / "out")

    item = json.loads(
        (output / "functions/api/items/[item_id].func/.vc-config.json").read_text()
    )
    root = json.loads((output / "functions/index.func/.vc-config.json").read_text())
    assert item["runtime"] == f"python{HOST_PYTHON}"
    assert item["supportsResponseStreaming"] is True
    assert item["maxDuration"] == 10
    assert "maxDuration" not in root

    def send(request: httpx.Request) -> httpx.Response:
        result = invoke(
            output,
            "api/items/[item_id]",
            request.url.raw_path.decode(),
            method=request.method,
            headers=dict(request.headers),
            body=request.content.decode(),
        )
        return httpx.Response(
            result["statusCode"],
            headers=[(k, v) for k, values in result["headers"].items() for v in values],
            content=result["body"],
        )

    with httpx.Client(transport=httpx.MockTransport(send), base_url="http://test") as c:
        exercise_item_api(c.request)
