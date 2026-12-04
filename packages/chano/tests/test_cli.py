from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from chano.cli import main as cli_main
from tests.helpers import write_project


@contextmanager
def dev_server(project: Path, log: Path | None = None):
    log = log or project.parent / f"{project.name}-server.log"
    with (
        log.open("w") as stderr,
        subprocess.Popen(
            ["chano", "dev", "--host", "127.0.0.1", "--port", "0"],
            cwd=project,
            stderr=stderr,
        ) as proc,
    ):
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and proc.poll() is None:
                if address := re.search(r"http://127\.0\.0\.1:\d+", log.read_text()):
                    with httpx.Client(
                        base_url=address[0], timeout=0.5, trust_env=False
                    ) as client:
                        yield client
                    return
                time.sleep(0.05)
            pytest.fail(log.read_text())
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def await_status(client, path, status):
    deadline = time.monotonic() + 6
    last = None
    while time.monotonic() < deadline:
        try:
            last = client.get(path)
        except httpx.TransportError:
            pass
        else:
            if last.status_code == status:
                return last
        time.sleep(0.05)
    pytest.fail(f"GET {path}: expected {status}, last response {last}")


def test_cli_dev_serves_the_mounted_project_and_reloads_changes(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    write_project(
        project,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"',
            "app/route.py": "def GET(): return {'ok': True}",
            "public/hello.txt": "hello dev\n",
        },
    )
    with dev_server(project) as client:
        assert await_status(client, "/api", 200).json() == {"ok": True}
        assert client.get("/api/hello.txt").text == "hello dev\n"
        assert client.get("/api/new").status_code == 404
        write_project(project, {"app/new/route.py": "def GET(): return 'new route'"})
        assert await_status(client, "/api/new", 200).json() == "new route"
        (project / "pyproject.toml").write_text('[tool.chano]\nbase_path = "/v2"')
        assert await_status(client, "/v2/new", 200).json() == "new route"
        assert client.get("/api/new").status_code == 404


@pytest.mark.parametrize(
    ("files", "error"),
    [
        ({}, "app directory not found"),
        ({"app/route.py": "def GET(:"}, "SyntaxError"),
        ({"app/route.py": "raise RuntimeError('broken import')"}, "broken import"),
    ],
)
def test_cli_dev_serves_load_error_and_recovers(tmp_path, files, error):
    project = tmp_path / "project"
    project.mkdir()
    log = tmp_path / "server.log"
    write_project(project, files)
    with dev_server(project, log=log) as client:
        response = await_status(client, "/", 500)
        assert "server log" in response.text
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/other").status_code == 500
        assert error in log.read_text()
        repaired = {"app/route.py": "def GET(): return 'recovered'"}
        if files:
            write_project(project, repaired)
        else:
            # Only the directory move is visible to the project watcher.
            write_project(tmp_path, repaired)
            (tmp_path / "app").rename(project / "app")
        assert await_status(client, "/", 200).json() == "recovered"


def test_cli_routes_lists_prefixed_routes_in_match_order(tmp_path: Path):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"',
            "app/_console/items/new/route.py": "def GET(): return 'new'",
            "app/_console/items/id_/route.py": "def GET(id: str): return id",
        },
    )
    result = subprocess.run(
        ["chano", "routes", "--app", str(project / "app")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == [
        "/api/items/new\tapi/items/new\tapp/_console/items/new/route.py",
        "/api/items/{id}\tapi/items/[id]\tapp/_console/items/id_/route.py",
    ]


def test_dev_reports_how_to_install_missing_server(monkeypatch):
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    with pytest.raises(SystemExit, match=r"install chano\[dev\]"):
        cli_main(["dev"])


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ('Response("plain text")', "plain text\n"),
        ('Response(b"")', ""),
        ("None", ""),
        ("Opaque()", "opaque result\n"),
    ],
)
def test_schedule_run_prints_non_json_results(tmp_path, result, expected):
    project = write_project(
        tmp_path,
        {
            "app/job/schedule.py": (
                "from chano import Response, ScheduleConfig\nfrom pathlib import Path\n"
                'class Opaque:\n    def __str__(self): return "opaque result"\n'
                'schedule = ScheduleConfig(cron="0 * * * *")\n'
                'def RUN():\n    Path("ran").touch()\n'
                f"    return {result}\n"
            )
        },
    )
    command = subprocess.run(
        ["chano", "schedule", "run", "job"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (project / "ran").is_file()
    assert command.stdout == expected


def test_cli_lists_queue_consumers_and_sends_a_local_message(
    tmp_path: Path, monkeypatch: Any, capsys: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qcli"\nversion = "0.1.0"\n',
            "app/jobs/queue.py": (
                "import msgspec\n"
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="jobs", consumer="worker")\n'
                "class Job(msgspec.Struct):\n"
                "    name: str\n"
                "def CONSUME(job: Job):\n"
                '    return {"ran": job.name}\n'
            ),
        },
    )
    app_arg = str(project / "app")
    cli_main(["queue", "list", "--app", app_arg])
    listed = capsys.readouterr().out
    assert "jobs" in listed
    assert "consumer=worker" in listed
    assert "function=_queues/jobs" in listed

    cli_main(["queue", "send", "jobs", '{"name": "alpha"}', "--app", app_arg])
    assert json.loads(capsys.readouterr().out) == {"ran": "alpha"}

    monkeypatch.setattr(sys, "stdin", io.StringIO('{"name": "beta"}'))
    cli_main(["queue", "send", "jobs", "-", "--consumer", "worker", "--app", app_arg])
    assert json.loads(capsys.readouterr().out) == {"ran": "beta"}
