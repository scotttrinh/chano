"""Rules shared by queue and schedule jobs: exports, isolation, durations."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from chano import (
    create_app,
)
from chano.build import build
from tests.helpers import (
    make_client,
    make_dist,
    simulate_missing_packages,
    write_project,
)


def test_queue_and_schedule_stay_separate_from_their_http_bundle(
    tmp_path: Path,
    isolated_project_imports: None,
    offline_build: Any,
    monkeypatch: pytest.MonkeyPatch,
):

    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-queue", "vercel_queue"),
        }
    )

    project = tmp_path / "resolved-primitives"
    write_project(
        project,
        {
            "pyproject.toml": (
                '[project]\nname = "resolved-primitives"\nversion = "0"\n'
            ),
            "app/boundary.py": (
                "from chano import Boundary\nboundary = Boundary(bundle=True)\n"
            ),
            "app/orders/route.py": 'def GET(): return {"kind": "http"}',
            "app/orders/queue.py": (
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders")\n'
                'def CONSUME(payload: dict):\n    return {"order": payload["id"]}\n'
            ),
            "app/cleanup/schedule.py": (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *")\n\ndef RUN():\n'
                '    return {"cleaned": True}\n'
            ),
        },
    )

    out = build(project, platform=None, output=tmp_path / "out", **offline)

    for directory in ("_queues/orders.func", "_schedules/cleanup.func"):
        app_dir = out / "functions" / directory / "app"
        (app_dir / "boundary.py").unlink(missing_ok=True)
        write_project(
            app_dir,
            {
                "boundary.py": 'raise RuntimeError("HTTP-only boundary imported")',
                "other_/queue.py": 'raise RuntimeError("unrelated consumer imported")',
                "other_/schedule.py": 'raise RuntimeError("wrong schedule")',
            },
        )
    simulate_missing_packages(monkeypatch, "vercel.queue")

    def load_entrypoint(func_rel: str) -> Any:
        entry = out / "functions" / f"{func_rel}.func" / "_chano_entrypoint.py"
        ns: dict[str, Any] = {"__file__": str(entry), "__name__": entry.stem}
        exec(compile(entry.read_text(), str(entry), "exec"), ns)
        return ns["app"]

    http = make_client(load_entrypoint("_bundles"))
    assert http("GET", "/orders").json() == {"kind": "http"}
    assert "experimentalTriggers" not in json.loads(
        (out / "functions/_bundles.func/.vc-config.json").read_text()
    )
    q_app = load_entrypoint("_queues/orders")
    assert make_client(q_app)("POST", "/_queues/orders", json={"id": "7"}).json() == {
        "order": "7"
    }

    s_app = load_entrypoint("_schedules/cleanup")
    assert make_client(s_app)("POST", "/_schedules/cleanup").json() == {"cleaned": True}


@pytest.mark.parametrize(
    ("file", "source", "reason"),
    [
        (
            "queue.py",
            'from chano import QueueConfig\nqueue = QueueConfig(topic="jobs")',
            "invalid `CONSUME`",
        ),
        (
            "schedule.py",
            (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *")'
            ),
            "invalid `RUN`",
        ),
        (
            "queue.py",
            (
                'from chano import QueueConfig\nqueue = QueueConfig(topic="jobs")\n'
                "def CONSUME(): yield 1"
            ),
            "generator functions",
        ),
        (
            "schedule.py",
            (
                "from chano import ScheduleConfig\n"
                'schedule = ScheduleConfig(cron="0 * * * *")\ndef RUN(): yield 1'
            ),
            "generator functions",
        ),
    ],
)
def test_build_requires_callable_job_handlers(
    tmp_path, isolated_project_imports, offline_build, file, source, reason
):
    write_project(tmp_path, {"pyproject.toml": "", f"app/job/{file}": source})
    offline = offline_build()
    with pytest.raises(TypeError, match=reason):
        build(tmp_path, platform=None, **offline)


@pytest.mark.parametrize(
    ("filename", "handler", "config_name"),
    [("queue", "CONSUME", "QueueConfig"), ("schedule", "RUN", "ScheduleConfig")],
)
@pytest.mark.parametrize(
    "declaration", ["", "{export} = {{}}\n"], ids=["missing", "wrong-type"]
)
def test_dev_and_build_require_typed_job_exports(
    tmp_path,
    isolated_project_imports,
    offline_build,
    filename,
    handler,
    config_name,
    declaration,
):
    source = f"def {handler}(): return 1\n{declaration.format(export=filename)}"
    write_project(tmp_path, {"pyproject.toml": "", f"app/job/{filename}.py": source})
    match = rf"{filename}.*{filename}\.py.*{config_name}"
    with pytest.raises(TypeError, match=match):
        create_app(tmp_path / "app")
    offline = offline_build()
    with pytest.raises(TypeError, match=match):
        build(tmp_path, platform=None, **offline)


def test_build_emits_equivalent_duration_forms(
    tmp_path, isolated_project_imports, offline_build
):
    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-queue", "vercel/queue"),
        }
    )

    @settings(max_examples=15, deadline=None)
    @given(
        seconds=st.integers(1, 86_400),
        delay=st.integers(0, 86_400),
        half_seconds=st.integers(1, 172_800),
    )
    @example(seconds=86_400, delay=0, half_seconds=61)
    @example(seconds=1, delay=86_400, half_seconds=1)
    def check(seconds, delay, half_seconds):
        expiration = half_seconds / 2
        with TemporaryDirectory(dir=tmp_path) as directory:
            files = {"pyproject.toml": ""}
            for name, duration, initial, after in [
                ("numeric", repr(seconds), repr(delay), repr(expiration)),
                (
                    "interval",
                    f"timedelta(seconds={seconds})",
                    f"timedelta(seconds={delay})",
                    f"timedelta(seconds={expiration})",
                ),
            ]:
                files[f"app/{name}/route.py"] = (
                    "from datetime import timedelta\n"
                    "from chano import RouteConfig, Revalidate\n"
                    f"route = RouteConfig(max_duration={duration}, "
                    f"cache=Revalidate(after={after}))\n"
                    "def GET(): return 1\n"
                )
                files[f"app/{name}/queue.py"] = (
                    "from datetime import timedelta\nfrom chano import QueueConfig\n"
                    f"queue = QueueConfig(topic={name!r}, max_duration={duration}, "
                    f"retry_after={duration}, initial_delay={initial})\n"
                    "def CONSUME(): return 1\n"
                )
            out = (
                build(
                    write_project(Path(directory), files),
                    platform=None,
                    **offline,
                )
                / "functions"
            )
            for name in ("numeric", "interval"):
                route_config = json.loads(
                    (out / f"{name}.func/.vc-config.json").read_text()
                )
                assert route_config["maxDuration"] == seconds
                assert json.loads(
                    (out / f"{name}.prerender-config.json").read_text()
                ) == {"expiration": expiration}
                queue_config = json.loads(
                    (out / f"_queues/{name}.func/.vc-config.json").read_text()
                )
                assert queue_config["maxDuration"] == seconds
                assert queue_config["experimentalTriggers"] == [
                    {
                        "type": "queue/v2beta",
                        "topic": name,
                        "consumer": "default",
                        "retryAfterSeconds": seconds,
                        "initialDelaySeconds": delay,
                    }
                ]

    check()
