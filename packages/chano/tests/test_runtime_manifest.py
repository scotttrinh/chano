import json
from pathlib import Path

import msgspec
import pytest

from chano._runtime import load
from tests.helpers import make_client, project, simulate_missing_packages


def write_manifest(root: Path, **data: object) -> Path:
    path = root / "_chano_function.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_routes_manifest_loads_listed_routes_and_boundaries(
    tmp_path, isolated_project_imports
):
    project(
        tmp_path,
        {
            "src/site/hello/route.py": 'def GET(): return "hello"',
            "src/site/ignored/route.py": 'raise RuntimeError("unlisted route")',
            "src/site/boundary.py": """
                from chano import Boundary

                async def wrap(request, call_next):
                    response = await call_next(request)
                    response.headers['x-boundary'] = 'yes'
                    return response

                boundary = Boundary(wrap=[wrap])
            """,
        },
    )
    path = write_manifest(
        tmp_path,
        kind="routes",
        app_path="src/site",
        base_path="/api",
        routes=[
            {
                "url_path": "/api/hello",
                "function": "api/hello",
                "file": "hello/route.py",
                "boundaries": [{"file": "boundary.py"}],
            }
        ],
    )
    client = make_client(load(str(path)))
    response = client("GET", "/api/hello")
    assert response.status_code == 200
    assert response.json() == "hello"
    assert response.headers["x-boundary"] == "yes"
    assert client("GET", "/api/ignored").status_code == 404


def test_queue_manifest_dispatches_consumer(
    tmp_path, isolated_project_imports, monkeypatch
):
    simulate_missing_packages(monkeypatch, "vercel.queue")
    project(
        tmp_path,
        {
            "app/orders/queue.py": """
                from chano import QueueConfig

                queue = QueueConfig(topic="orders")

                def CONSUME(order: dict):
                    return {"received": order["id"]}
            """,
        },
    )
    path = write_manifest(
        tmp_path,
        kind="queue",
        app_path="app",
        function="_queues/orders",
        file="orders/queue.py",
    )
    response = make_client(load(path))("POST", "/_queues/orders", json={"id": 42})
    assert response.status_code == 200
    assert response.json() == {"received": 42}


def test_schedule_manifest_dispatches_named_job(tmp_path, isolated_project_imports):
    project(
        tmp_path,
        {
            "app/cleanup/schedule.py": """
                from chano import ScheduleConfig

                schedule = ScheduleConfig(cron="0 * * * *")

                def RUN():
                    return {"cleaned": True}
            """,
        },
    )
    path = write_manifest(
        tmp_path,
        kind="schedule",
        app_path="app",
        function="_schedules/cleanup",
        file="cleanup/schedule.py",
        name="cleanup",
    )
    response = make_client(load(path))("GET", "/_schedules/cleanup")
    assert response.status_code == 200
    assert response.json() == {"cleaned": True}


def test_snapshot_manifest_serves_binary_body_relative_to_manifest(tmp_path):
    body = b"\x00\xff\r\n"
    path = write_manifest(
        tmp_path,
        kind="snapshot",
        pages={
            "/download": {
                "media_type": "application/octet-stream",
                "content_type": "application/octet-stream",
                "body_file": "_chano_snapshots/download.body",
            }
        },
    )
    body_path = tmp_path / "_chano_snapshots/download.body"
    body_path.parent.mkdir()
    body_path.write_bytes(body)

    client = make_client(load(path))
    response = client("GET", "/download", headers={"accept": "application/*"})
    assert response.status_code == 200
    assert response.content == body
    assert response.headers["content-type"] == "application/octet-stream"
    assert (
        client("GET", "/download", headers={"accept": "text/html"}).status_code == 406
    )


def test_function_manifest_rejects_unknown_kind(tmp_path):
    with pytest.raises(msgspec.ValidationError, match="kind"):
        load(write_manifest(tmp_path, kind="unknown"))
