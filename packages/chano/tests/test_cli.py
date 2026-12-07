from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx
import pytest

from chano.build import build
from chano.cli import main as cli_main
from tests.helpers import EXAMPLE, HOST_PYTHON, invoke, write_project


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


def test_dev_reports_how_to_install_missing_server(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    with pytest.raises(SystemExit) as exit_info:
        cli_main(["dev"])
    assert exit_info.value.code == 1
    assert capsys.readouterr().err == (
        "chano: error: chano dev requires uvicorn\nhint: install chano[dev]\n"
    )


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


def run_chano(project: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["chano", *args],
        cwd=project,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


PROJECT = '[project]\nname = "service"\nversion = "0"\n'
ROUTE = "def GET(): return {'ok': True}"
SCHEDULE = (
    "from chano import ScheduleConfig\n"
    'schedule = ScheduleConfig(cron="0 * * * *")\n'
    "def RUN(): return None\n"
)
QUEUE = (
    "from chano import QueueConfig\n"
    'queue = QueueConfig(topic="orders")\n'
    "def CONSUME(): return None\n"
)


@pytest.fixture
def custom_layout_project(tmp_path: Path) -> Path:
    return write_project(
        tmp_path / "examples/service",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text(),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "src/web/site/catalog/route.py": (
                "from chano import static_url\nfrom .greeting import GREETING\n"
                'ASSET = static_url("hello.txt")\n\n'
                'def GET(): return {"greeting": GREETING, "asset": ASSET}\n'
            ),
            "src/web/site/catalog/greeting.py": 'GREETING = "custom route"\n',
            "assets/site/hello.txt": "custom asset\n",
            "public/hello.txt": "default asset\n",
        },
    )


@pytest.mark.slow
def test_build_lists_included_and_excluded_files_in_text_and_json(
    custom_layout_project,
):
    project = custom_layout_project
    packages = project.parents[1] / "packages"
    packages.mkdir()
    (packages / "chano").symlink_to(EXAMPLE.parents[1] / "packages/chano")
    with (project / "pyproject.toml").open("a") as config:
        config.write(
            "\n[tool.chano]\nexclude = ['debug.txt', '!.env.example']\n"
            "[[tool.chano.assets]]\nbuild = 'echo asset hook'\n"
        )
    (project / "debug.txt").write_text("debug")
    (project / ".env").write_text("PRIVATE=1")
    (project / ".env.example").write_text("PUBLIC=1")
    original = {
        path.relative_to(project).as_posix(): path.stat().st_size
        for path in project.rglob("*")
        if path.is_file()
    }
    reasons = {"debug.txt": "debug.txt", ".env": ".*", "public/hello.txt": "/public/"}
    expected = {
        name: {
            "path": name,
            "included": name not in reasons,
            "rule": reasons.get(
                name, "!.env.example" if name == ".env.example" else "default include"
            ),
            "size": size,
        }
        for name, size in original.items()
    }

    flags = (
        "build",
        "--app",
        "src/web/site",
        "--platform",
        "native",
        "--python",
        HOST_PYTHON,
        "--explain",
        "catalog",
        "--output",
        str(packages.parent / "output"),
    )
    text = run_chano(project, *flags, "--files", PYTHONDONTWRITEBYTECODE="1")
    assert text.returncode == 0, text.stderr
    assert f"Project payload: {len(expected) - len(reasons)} files," in text.stdout
    assert "   .*: 1" in text.stdout
    assert "   debug.txt: 1" in text.stdout
    assert "vercel-runtime==0.26.0 (chano release pin)" in text.stdout
    assert "vercel==0.13.3 (chano release pin)" in text.stdout
    for name, record in expected.items():
        decision = "included" if record["included"] else "excluded"
        assert any(
            line.startswith(f"  {decision}  {name}  ")
            and line.endswith(f"({record['rule']})")
            for line in text.stdout.splitlines()
        )

    for json_flags in [("--json",), ("--files", "--json")]:
        report = run_chano(project, *flags, *json_flags, PYTHONDONTWRITEBYTECODE="1")
        assert report.returncode == 0, report.stderr
        assert "asset hook" in report.stderr
        result = json.loads(report.stdout)
        result_files = {entry["path"]: entry for entry in result["files"]}
        assert result_files == expected
        assert result["summary"] == {
            "included_count": len(expected) - len(reasons),
            "included_bytes": sum(
                original[name] for name in expected if name not in reasons
            ),
            "excluded_by_rule": {".*": 1, "/public/": 1, "debug.txt": 1},
        }


@pytest.mark.slow
@pytest.mark.parametrize("interface", ["cli", "python"])
def test_build_uses_custom_app_and_public_directories(
    tmp_path: Path,
    custom_layout_project: Path,
    interface: str,
    isolated_project_imports,
):
    project = custom_layout_project
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(EXAMPLE.parents[1] / "packages/chano")
    if interface == "cli":
        result = run_chano(
            project,
            "build",
            "--app",
            "src/web/site",
            "--public",
            "assets/site",
            "--platform",
            "native",
            "--python",
            HOST_PYTHON,
        )
        assert result.returncode == 0, result.stderr
        output = project / ".vercel/output"
    else:
        output = build(
            project,
            app_dir=Path("src/web/site"),
            public_dir=Path("assets/site"),
            platform=None,
            python=HOST_PYTHON,
        )

    response = invoke(output, "catalog", "/catalog")
    assert response["statusCode"] == 200
    asset = (output / "static/hello.txt").read_bytes()
    assert asset == b"custom asset\n"
    assert json.loads(response["body"]) == {
        "greeting": "custom route",
        "asset": f"/hello.txt?v={hashlib.sha256(asset).hexdigest()[:8]}",
    }
    assert not (output / "functions/catalog.func/assets/site").exists()


@pytest.mark.parametrize(
    ("public", "output", "error"),
    [
        pytest.param(
            "assets/missing", "dist", "public directory not found", id="missing-public"
        ),
        pytest.param(
            "assets/site",
            "src/web",
            "output directory cannot overlap",
            id="output-contains-app",
        ),
        pytest.param(
            "assets/site",
            "assets/site/out",
            "output directory cannot overlap",
            id="output-inside-public",
        ),
    ],
)
def test_cli_build_rejects_invalid_custom_layout(
    custom_layout_project: Path, public: str, output: str, error: str
):
    project = custom_layout_project
    result = run_chano(
        project,
        "build",
        "--app-dir",
        "src/web/site",
        "--public-dir",
        public,
        "--output",
        output,
    )
    assert result.returncode == 1
    assert result.stderr.startswith(f"chano: error: {error}"), result.stderr
    assert not (project / output / "config.json").exists()
    assert (project / "src/web/site/catalog/route.py").is_file()
    assert (project / "assets/site/hello.txt").read_text() == "custom asset\n"


@pytest.mark.parametrize(
    ("files", "command", "error", "hint"),
    [
        pytest.param(
            {"app/route.py": ROUTE},
            ["build"],
            "no pyproject.toml in ",
            "run `chano build` from the project root",
            id="build-without-pyproject",
        ),
        pytest.param(
            {"pyproject.toml": PROJECT},
            ["build"],
            "app directory not found: ",
            "routes live under app/",
            id="build-without-app",
        ),
        pytest.param(
            {"pyproject.toml": PROJECT},
            ["routes"],
            "app directory not found: app",
            "pass --app PATH",
            id="routes-without-app",
        ),
        pytest.param(
            {"app/nightly/schedule.py": SCHEDULE},
            ["schedule", "run", "weekly"],
            "no schedule registered matching 'weekly'",
            "available schedules: nightly",
            id="unknown-schedule",
        ),
        pytest.param(
            {"app/orders/queue.py": QUEUE},
            ["queue", "send", "refunds"],
            "no queue consumer registered for topic 'refunds'",
            "registered topics: orders",
            id="unknown-queue-topic",
        ),
        pytest.param(
            {"pyproject.toml": PROJECT, "app/route.py": ROUTE},
            ["build", "--python", "banana"],
            "invalid Python version 'banana'",
            "pass --python as MAJOR.MINOR",
            id="bad-python",
        ),
        pytest.param(
            {
                "pyproject.toml": PROJECT + "[tool.chano]\nbogus = 1\n",
                "app/route.py": ROUTE,
            },
            ["build"],
            "invalid [tool.chano] in ",
            None,
            id="invalid-config",
        ),
        pytest.param(
            {"pyproject.toml": "[project\n", "app/route.py": ROUTE},
            ["routes"],
            "invalid TOML in ",
            None,
            id="malformed-pyproject",
        ),
        pytest.param(
            {
                "pyproject.toml": PROJECT,
                "app/items/id_/route.py": (
                    "from chano import Prerender, RouteConfig\n"
                    "route = RouteConfig(cache=Prerender())\n"
                    "def GET(id: str): return id\n"
                ),
            },
            ["build"],
            "requires a static route with a GET handler",
            None,
            id="build-validation",
        ),
        pytest.param(
            {
                "pyproject.toml": PROJECT,
                "app/route.py": (
                    "from chano import RouteConfig\n"
                    "route = RouteConfig(memory=-1)\n" + ROUTE
                ),
            },
            ["build"],
            "app/route.py: invalid `memory`",
            None,
            id="invalid-route-setting",
        ),
    ],
)
def test_user_errors_print_one_line_and_a_hint_without_a_traceback(
    tmp_path, files, command, error, hint
):
    project = write_project(tmp_path, files)
    result = run_chano(project, *command)
    assert result.returncode == 1
    lines = result.stderr.splitlines()
    assert lines[0].startswith("chano: error: ") and error in lines[0], result.stderr
    if hint is None:
        assert len(lines) == 1, result.stderr
    else:
        assert lines[1].startswith("hint: ") and hint in lines[1], result.stderr
        assert len(lines) == 2, result.stderr
    assert not (project / ".vercel").exists()

    debugged = run_chano(project, *command, CHANO_DEBUG="1")
    assert debugged.returncode == 1
    assert "Traceback (most recent call last)" in debugged.stderr
    assert error in debugged.stderr


def test_unexpected_errors_keep_their_traceback(tmp_path):
    project = write_project(
        tmp_path,
        {
            "app/job/schedule.py": SCHEDULE.replace(
                "return None", "raise RuntimeError('job exploded')"
            )
        },
    )
    result = run_chano(project, "schedule", "run", "job")
    assert result.returncode == 1
    assert "Traceback (most recent call last)" in result.stderr
    assert "RuntimeError: job exploded" in result.stderr
    assert "chano: error:" not in result.stderr


def test_version_and_help_describe_the_command_and_its_flags(tmp_path):
    version = run_chano(tmp_path, "--version")
    assert version.stdout == f"chano {metadata.version('chano')}\n"

    def help_for(*command: str) -> str:
        return " ".join(run_chano(tmp_path, *command, "--help").stdout.split())

    top = help_for()
    assert "Develop a Chano project locally and build it for Vercel" in top
    assert "CHANO_DEBUG=1" in top
    dev = help_for("dev")
    assert "--host HOST address to bind (default: 127.0.0.1)" in dev
    assert "--port PORT port to bind; 0 picks a free port (default: 8000)" in dev
    build = help_for("build")
    assert "--python VERSION target Python as MAJOR.MINOR[.PATCH]" in build
    assert "--platform PLATFORM uv --python-platform" in build
    assert "--app-dir APP" in build
    assert "--public-dir PUBLIC" in build
