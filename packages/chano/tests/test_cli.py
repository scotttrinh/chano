from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from chano.cli import main as cli_main
from tests.helpers import write_project


def test_cli_dev_serves_the_mounted_project(tmp_path: Path):
    write_project(
        tmp_path,
        {
            "pyproject.toml": '[tool.chano]\nbase_path = "/api"',
            "app/route.py": "def GET(): return {'ok': True}",
            "public/hello.txt": "hello dev\n",
        },
    )
    log = tmp_path / "server.log"
    with (
        log.open("w") as stderr,
        subprocess.Popen(
            ["chano", "dev", "--host", "127.0.0.1", "--port", "0"],
            cwd=tmp_path,
            stderr=stderr,
        ) as proc,
    ):
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and proc.poll() is None:
                address = re.search(r"http://127\.0\.0\.1:\d+", log.read_text())
                if address:
                    try:
                        with httpx.Client(base_url=address[0], trust_env=False) as c:
                            assert c.get("/api").json() == {"ok": True}
                            assert c.get("/api/hello.txt").text == "hello dev\n"
                        return
                    except httpx.ConnectError:
                        pass
                time.sleep(0.05)
            pytest.fail(log.read_text())
        finally:
            proc.terminate()
            proc.wait(timeout=10)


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
                "from chano import Response\nfrom pathlib import Path\n"
                'class Opaque:\n    def __str__(self): return "opaque result"\n'
                'schedule = "0 * * * *"\n'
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
