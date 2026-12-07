"""Schedules: local runs, deployed invocation, and built cron entries."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from chano import (
    create_app,
    invoke_schedule,
)
from chano.build import build
from chano.cli import main as cli_main
from chano.schedules import ScheduleNotFoundError, create_schedule_app
from tests.helpers import (
    make_client,
    make_dist,
    stub_importable_module,
    write_project,
)


def test_local_schedule_can_be_run_by_name_or_path(
    tmp_path: Path, capsys: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "scli"\nversion = "0.1.0"\n',
            "app/cleanup/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *", timezone="UTC")\n'
                "def RUN():\n"
                '    return {"job": "cleanup"}\n'
            ),
            "app/reports/daily/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 8 * * *")\n'
                "def RUN():\n"
                '    return {"job": "daily-report"}\n'
            ),
        },
    )
    app = create_app(project / "app")
    client = make_client(app)
    assert client("GET", "/openapi.json").json()["paths"] == {}
    assert client("POST", "/_chano/schedules/cleanup").json() == {"job": "cleanup"}
    assert client("POST", "/_chano/schedules/reports-daily").json() == {
        "job": "daily-report"
    }
    assert client("POST", "/_chano/schedules/reports/daily").json() == {
        "job": "daily-report"
    }
    assert client("POST", "/_chano/schedules/_schedules/reports/daily").json() == {
        "job": "daily-report"
    }
    assert client("POST", "/_chano/schedules/nope").status_code == 404

    app_arg = str(project / "app")
    cli_main(["schedule", "list", "--app", app_arg])
    listed = capsys.readouterr().out
    assert "cleanup\t0 * * * *\ttimezone=UTC" in listed
    assert "reports-daily\t0 8 * * *" in listed

    cli_main(["schedule", "run", "cleanup", "--app", app_arg])
    assert json.loads(capsys.readouterr().out) == {"job": "cleanup"}

    cli_main(["schedule", "run", "reports/daily", "--app", app_arg])
    assert json.loads(capsys.readouterr().out) == {"job": "daily-report"}


@pytest.fixture
def schedule_build_project(
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "sbuild"\nversion = "0.1.0"\n'
                '[tool.chano]\nbase_path = "/v1"\n'
            ),
            "app/boundary.py": (
                "import boundary_only_pkg\nfrom chano import Boundary, Response\n"
                "def deny(): return Response(status_code=403)\n"
                "boundary = Boundary(guards=[deny])\n"
            ),
            "app/job/queue.py": (
                'from chano import QueueConfig\nqueue = QueueConfig(topic="tasks")\n'
                'def CONSUME(): return "received"\n'
            ),
            "app/health/route.py": ('def GET():\n    return {"ok": True}\n'),
            "app/cleanup/schedule.py": (
                "import sched_only_pkg\n"
                "from chano import ScheduleConfig\n"
                "schedule = ScheduleConfig(\n"
                '    cron="*/30 * * * *",\n'
                '    timezone="America/New_York",\n'
                "    max_duration=60,\n"
                "    memory=512,\n"
                '    regions=["sfo1"],\n'
                '    include=["extra-sched-pkg"],\n'
                ")\n"
                "def RUN():\n"
                "    return sched_only_pkg.OK\n"
            ),
            "app/reports/nightly/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 0 1,15 * *")\ndef RUN():\n'
                "    return None\n"
            ),
            "app/custom/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(name="custom.job_1", cron="0 0 * * 0,7")\n'
                "def RUN():\n"
                "    return None\n"
            ),
        },
    )

    stub_importable_module(monkeypatch, "boundary_only_pkg")
    stub_importable_module(monkeypatch, "sched_only_pkg")
    return project


@pytest.fixture
def built_schedules(schedule_build_project, offline_build):
    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist(
                "sched-only-pkg",
                "sched_only_pkg",
                extra_files={"sched_only_pkg/__init__.py": "OK = True\n"},
            ),
            **make_dist("vercel-queue", "vercel/queue"),
            **make_dist("boundary-only-pkg", "boundary_only_pkg"),
            **make_dist("extra-sched-pkg", "extra_sched_pkg"),
        }
    )

    return build(schedule_build_project, platform=None, **offline)


def test_local_schedule_is_separate_from_http_guards_and_queue_dispatch(
    schedule_build_project,
):
    app = create_app(schedule_build_project / "app")
    assert make_client(app)("GET", "/v1/health").status_code == 403
    assert asyncio.run(app.dispatch_queue("tasks", {})) == "received"
    assert asyncio.run(app.run_schedule("reports-nightly")) is None


def test_build_emits_named_schedule_functions_and_triggers(built_schedules):
    functions = built_schedules / "functions"
    config = json.loads((built_schedules / "config.json").read_text())
    assert "crons" not in config
    assert config["schedules"] == {
        "cleanup": {
            "function": "_schedules/cleanup",
            "schedule": "*/30 * * * *",
            "timezone": "America/New_York",
        },
        "custom.job_1": {
            "function": "_schedules/custom",
            "schedule": "0 0 * * 0,7",
        },
        "reports-nightly": {
            "function": "_schedules/reports/nightly",
            "schedule": "0 0 1,15 * *",
        },
    }
    for schedule in config["schedules"].values():
        function = functions / (schedule["function"] + ".func")
        assert json.loads((function / ".vc-config.json").read_text())[
            "experimentalTriggers"
        ] == [{"type": "schedule/v1beta"}]


def test_build_keeps_schedule_and_http_dependencies_separate(built_schedules):
    functions = built_schedules / "functions"
    assert (functions / "v1/health.func/_vendor/boundary_only_pkg").is_dir()
    assert not (functions / "_queues/job.func/_vendor/boundary_only_pkg").exists()
    assert not (
        functions / "_schedules/cleanup.func/_vendor/boundary_only_pkg"
    ).exists()
    for package in ("sched_only_pkg", "extra_sched_pkg"):
        assert (functions / "_schedules/cleanup.func/_vendor" / package).is_dir()
        assert not (functions / "v1/health.func/_vendor" / package).exists()


@pytest.mark.parametrize(
    "file", [None, "cleanup/schedule.py"], ids=["discovery", "file"]
)
def test_schedule_runs_the_same_job_locally_and_as_a_deployed_function(
    tmp_path: Path, isolated_project_imports: Any, file: str | None
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "srun"\nversion = "0.1.0"\n',
            "app/cleanup/schedule.py": (
                "from typing import Annotated\n"
                "from chano import Depends, Request, after\n"
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="*/15 * * * *")\n'
                "after_log = []\n"
                "def get_limit() -> int:\n"
                "    return 25\n"
                "async def RUN(\n"
                "    request: Request,\n"
                "    limit: int = Depends(get_limit),\n"
                "):\n"
                "    after(lambda n: after_log.append(n), limit)\n"
                '    return {"deleted": limit, "method": request.method}\n'
            ),
            "app/sync_job/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 0 * * *")\ndef RUN():\n'
                '    return {"sync": True}\n'
            ),
        },
    )

    app = create_app(project / "app")
    res = asyncio.run(app.run_schedule("cleanup"))
    assert res == {"deleted": 25, "method": "POST"}
    assert importlib.import_module("app.cleanup.schedule").after_log == [25]

    sync_res = asyncio.run(invoke_schedule(project / "app", "_schedules/sync_job"))
    assert sync_res == {"sync": True}

    # Deployed single-schedule ASGI app accepts POST and GET, rejects DELETE.
    s_app = create_schedule_app(project / "app", "_schedules/cleanup", file=file)
    s_client = make_client(s_app)
    assert s_client("POST", "/_schedules/cleanup").json() == {
        "deleted": 25,
        "method": "POST",
    }
    assert s_client("GET", "/_schedules/cleanup").json() == {
        "deleted": 25,
        "method": "GET",
    }
    assert s_client("DELETE", "/_schedules/cleanup").status_code == 405


def test_schedule_handler_keyerror_returns_500_and_runs_once(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "skeyerr"\nversion = "0.1.0"\n',
            "app/buggy/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *")\n'
                "calls = 0\n"
                "def RUN():\n"
                "    global calls\n"
                "    calls += 1\n"
                '    return {}["missing"]\n'
            ),
        },
    )

    app = create_app(project / "app")
    job = importlib.import_module("app.buggy.schedule")
    client = make_client(app)

    assert client("POST", "/_chano/schedules/nope").status_code == 404
    with pytest.raises(ScheduleNotFoundError):
        asyncio.run(app.run_schedule("nope"))

    resp = client("POST", "/_chano/schedules/buggy")
    assert resp.status_code == 500
    assert job.calls == 1

    with pytest.raises(KeyError, match="'missing'"):
        asyncio.run(app.run_schedule("buggy"))
    assert job.calls == 2


@pytest.mark.parametrize(
    ("declaration", "reason"),
    [
        ('cron="* * *"', "5-field cron"),
        ('cron="60 0 * * *"', "out of bounds"),
        ('cron="*/0 * * * *"', "step must be >= 1"),
        ('cron="5-2 * * * *"', "out of bounds"),
        ('cron="0 9 * * MON"', "invalid day-of-week field"),
        ('cron="0 0 1 * 1"', "cannot constrain both day-of-month"),
        ('cron="1,,2 * * * *"', "empty item"),
        ('cron="0 * * * *", timezone="Mars/Olympus"', "unknown IANA timezone"),
        ('cron="0 * * * *", name="-bad"', "invalid schedule name"),
    ],
)
def test_build_rejects_invalid_schedule(
    tmp_path, isolated_project_imports, offline_build, declaration, reason
):
    write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/job/schedule.py": (
                "from chano import ScheduleConfig\n"
                f"schedule = ScheduleConfig({declaration})\ndef RUN(): pass\n"
            ),
        },
    )
    offline = offline_build()
    with pytest.raises(ValueError, match=reason):
        build(tmp_path, platform=None, **offline)


def test_schedule_name_collision_rejected(
    tmp_path: Path, isolated_project_imports: Any, offline_build
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "scollide"\nversion = "0.1.0"\n',
            "app/a/b/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *")\ndef RUN():\n'
                "    return 1\n"
            ),
            "app/other/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *", name="a-b")\n'
                "def RUN():\n    return 2\n"
            ),
        },
    )
    offline = offline_build()
    with pytest.raises(ValueError, match="duplicate schedule name 'a-b'"):
        build(project, platform=None, **offline)
