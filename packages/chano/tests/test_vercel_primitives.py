"""Tests for native Vercel Queues, Schedules, and Workflows in Chano."""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chano import (
    RequestValidationError,
    create_app,
    create_queue_app,
    create_schedule_app,
    create_workflow_app,
    invoke_queue,
    invoke_schedule,
    load_config,
)
from chano.build import build, emit_build, plan_build
from chano.cli import main as cli_main
from chano.queues import QueueNotFoundError, discover_queues
from chano.requests import Message
from chano.schedules import ScheduleNotFoundError
from chano.status import ServiceUnavailable
from tests.helpers import make_client, make_dist, write_project


@pytest.fixture
def worker_broker(monkeypatch: pytest.MonkeyPatch):
    import vercel.queue as vq
    from vercel.queue.embedded import create_embedded_queue_app

    broker = create_embedded_queue_app(manual_clock=True)
    # The runtime has no broker argument; point its real accept/ack client in-process.
    monkeypatch.setattr(
        vq, "accept_and_handle", broker.get_async_client().accept_and_handle
    )
    return broker


def test_deployed_queue_worker_retries_the_same_cloudevent(
    tmp_path, isolated_project_imports, worker_broker
):
    write_project(
        tmp_path,
        {
            "app/orders/queue.py": """from chano import Request
from chano.status import ServiceUnavailable

topic = 'worker-orders'
seen = []

def CONSUME(order: dict, request: Request):
    attempt = int(request.headers['ce-vqsdeliverycount'])
    seen.append((order['id'], request.headers['ce-vqsmessageid'], attempt))
    if attempt == 1:
        return ServiceUnavailable('try again')
"""
        },
    )
    client = make_client(create_queue_app(tmp_path / "app", "_queues/orders"))
    message_id = asyncio.run(
        worker_broker.get_async_client().send("worker-orders", {"id": "order-42"})
    )

    def deliver():
        push = next(
            worker_broker.iter_push_deliveries(
                "worker-orders", "default", lease_seconds=1
            )
        )
        return client(
            "POST", "/_queues/orders", content=push.body, headers=push.headers
        )

    assert deliver().status_code == 500
    worker_broker.server.shift(3600)
    assert deliver().status_code == 204
    module = discover_queues(tmp_path / "app")[0].load()
    assert module.seen == [("order-42", message_id, 1), ("order-42", message_id, 2)]
    worker_broker.server.shift(3600)
    assert (
        next(worker_broker.iter_push_deliveries("worker-orders", "default"), None)
        is None
    )


def test_deployed_workflow_worker_answers_queue_probe(
    tmp_path, isolated_project_imports, monkeypatch, worker_broker
):
    from vercel import workflow

    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(tmp_path / "workflow-data"))
    monkeypatch.syspath_prepend(tmp_path)
    write_project(
        tmp_path,
        {
            "worker_flow.py": (
                "from vercel import workflow\n"
                'wf = workflow.Workflows(namespace="workerflow")\n'
            )
        },
    )
    client = make_client(create_workflow_app(["worker_flow:wf"]))
    topic = "__workerflow_wkf_workflow_probe"

    def deliver(payload):
        asyncio.run(worker_broker.get_async_client().send(topic, payload))
        push = next(worker_broker.iter_push_deliveries(topic, "default"))
        return client(
            "POST",
            "/.well-known/workflow/v1/flow",
            headers=push.headers,
            content=push.body,
        )

    assert (
        deliver(
            {
                "queueName": topic,
                "payload": {"__healthCheck": True, "correlationId": "worker-probe"},
            }
        ).status_code
        == 204
    )
    assert "__health_check__worker-probe" in asyncio.run(
        workflow.get_run("wrun_hc_worker-probe").list_streams()
    )
    assert deliver({"queueName": topic}).status_code == 400


def test_queue_real_sdk_registration_sanitization_and_delivery(
    tmp_path: Path, isolated_project_imports: Any, monkeypatch: pytest.MonkeyPatch
):
    """End-to-end test with the real vercel-queue SDK: Message[bytes] metadata,
    SanitizedName consumer normalization matching .vc-config.json, and real
    embedded queue delivery."""
    import vercel.queue as vq
    from vercel.queue.embedded import embedded_queue_service

    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "realq"\nversion = "0.1.0"\n',
            "app/orders/queue.py": (
                "import msgspec\n"
                "from chano import Request, Response\n"
                "from chano.status import ServiceUnavailable\n"
                'topic = "real-sdk-orders"\n'
                'consumer = "order_worker.v1"\n'
                "retry_after = 20\n"
                "initial_delay = 0\n"
                "max_concurrency = 4\n"
                "seen = []\n"
                "class Order(msgspec.Struct):\n"
                "    id: str\n"
                "async def CONSUME(order: Order, request: Request):\n"
                '    if order.id == "raised": raise ServiceUnavailable("busy")\n'
                '    if order.id == "returned": return ServiceUnavailable("busy")\n'
                '    if order.id == "unavailable": return Response(status_code=503)\n'
                "    seen.append(\n"
                "        (\n"
                "            order.id,\n"
                '            request.headers.get("ce-vqsmessageid"),\n'
                '            request.headers.get("ce-vqsconsumergroup"),\n'
                '            request.headers.get("ce-vqsdeliverycount"),\n'
                "        )\n"
                "    )\n"
            ),
        },
    )

    plan = plan_build(project, python="3.12", platform=None)
    q_spec = next(f for f in plan.functions if f.name == "_queues/orders")
    triggers = q_spec.vc_config["experimentalTriggers"]
    assert isinstance(triggers, list)
    emitted_trigger = triggers[0]
    assert emitted_trigger == {
        "type": "queue/v2beta",
        "topic": "real-sdk-orders",
        "consumer": "order__worker_Dv1",
        "retryAfterSeconds": 20,
        "initialDelaySeconds": 0,
        "maxConcurrency": 4,
    }

    monkeypatch.setitem(sys.modules, "vercel_runtime.workers", None)
    app = create_queue_app(project / "app", "_queues/orders")
    subs = [s for s in vq.get_subscriptions() if s.topic == "real-sdk-orders"]
    assert len(subs) == 1
    assert subs[0].consumer_group == emitted_trigger["consumer"]
    assert subs[0].retry_after_seconds == 20
    assert subs[0].initial_delay_seconds == 0
    assert subs[0].max_concurrency == 4

    with pytest.raises(RequestValidationError):
        asyncio.run(subs[0].func(b'{"other": true}'))

    for mode in ("raised", "returned"):
        with pytest.raises(ServiceUnavailable):
            asyncio.run(subs[0].func(json.dumps({"id": mode}).encode()))
    with pytest.raises(RuntimeError, match="503"):
        asyncio.run(subs[0].func(b'{"id": "unavailable"}'))

    client = make_client(app)
    assert client("POST", "/_queues/orders", json={}).status_code == 400
    assert client("GET", "/_queues/orders").status_code == 405

    async def deliver() -> tuple[str | None, list[Any]]:
        async with embedded_queue_service() as svc:
            client = svc.get_async_client()
            msg_id = await client.send("real-sdk-orders", {"id": "ord-99"})
            mod = discover_queues(project / "app")[0].load()
            for _ in range(100):
                if mod.seen:
                    break
                await asyncio.sleep(0.02)
            return msg_id, list(mod.seen)

    msg_id, seen = asyncio.run(deliver())
    assert seen == [("ord-99", msg_id, "order__worker_Dv1", "1")]


@pytest.mark.slow
def test_workflow_real_sdk_runs_to_completion_under_app_lifespan(
    tmp_path: Path, monkeypatch: Any, isolated_project_imports: Any
):
    from vercel import workflow

    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(tmp_path / ".workflow-data"))
    monkeypatch.setenv("WORKFLOW_PUBLIC_MANIFEST", "1")
    monkeypatch.delenv("WORKFLOW_SEQUENTIAL_REPLAYS", raising=False)

    project = write_project(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "wfe2e"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_e2e:wf"\n'
            ),
            "app/route.py": 'def GET():\n    return {"app": "ok"}\n',
            "wf_test_e2e.py": (
                "from vercel import workflow\n"
                'wf = workflow.Workflows(namespace="e2e")\n'
                "@wf.step\n"
                "async def double(n: int) -> int:\n"
                "    return n * 2\n"
                "@wf.workflow\n"
                "async def pipeline(n: int) -> int:\n"
                "    return (await double(n)) + 1\n"
            ),
        },
    )

    app = create_app(project / "app")

    async def run_end_to_end() -> tuple[Any, Any, Any, Any]:
        in_q: asyncio.Queue[Message] = asyncio.Queue()
        out_q: asyncio.Queue[Message] = asyncio.Queue()
        lifespan_task = asyncio.create_task(
            app({"type": "lifespan"}, in_q.get, out_q.put)
        )
        await in_q.put({"type": "lifespan.startup"})
        assert (await out_q.get())["type"] == "lifespan.startup.complete"
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as http:
                health = await http.post("/.well-known/workflow/v1/flow?__health")
                manifest = await http.get("/.well-known/workflow/v1/manifest.json")
                schema = await http.get("/openapi.json")

            wf_mod = importlib.import_module("wf_test_e2e")
            run = await workflow.start(wf_mod.pipeline, 20)
            result = await run.return_value()
            status = await run.status()
            return health, manifest, schema, (result, status)
        finally:
            await in_q.put({"type": "lifespan.shutdown"})
            assert (await out_q.get())["type"] == "lifespan.shutdown.complete"
            await lifespan_task

    health, manifest, schema, (result, status) = asyncio.run(run_end_to_end())
    assert health.status_code == 200
    assert health.json()["healthy"] is True
    assert manifest.status_code == 200
    assert "wf_test_e2e.py" in manifest.json()["workflows"]
    assert list(schema.json()["paths"]) == ["/"]
    assert result == 41
    assert status == "completed"


def test_queue_cli_list_and_send(
    tmp_path: Path, monkeypatch: Any, capsys: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qcli"\nversion = "0.1.0"\n',
            "app/jobs/queue.py": (
                "import msgspec\n"
                'topic = "jobs"\n'
                'consumer = "worker"\n'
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


def test_schedule_dev_trigger_and_cli(
    tmp_path: Path, capsys: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "scli"\nversion = "0.1.0"\n',
            "app/cleanup/schedule.py": (
                'schedule = "0 * * * *"\n'
                'timezone = "UTC"\n'
                "def RUN():\n"
                '    return {"job": "cleanup"}\n'
            ),
            "app/reports/daily/schedule.py": (
                'schedule = "0 8 * * *"\n'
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


def test_queue_build_output_and_tree_shaking(
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    stub_build_install: Any,
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qbuild"\nversion = "0.1.0"\n',
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "app/orders/queue.py": (
                "import queue_only_pkg\n"
                'topic = "orders"\n'
                'consumer = "fulfillment"\n'
                "retry_after = 30\n"
                "initial_delay = 5\n"
                "max_concurrency = 4\n"
                "max_duration = 120\n"
                "memory = 1024\n"
                'regions = ["iad1"]\n'
                'include = ["extra-queue-pkg"]\n'
                "def CONSUME(payload: dict):\n"
                "    return queue_only_pkg.VALUE\n"
            ),
        },
    )

    monkeypatch.setitem(
        sys.modules, "queue_only_pkg", types.ModuleType("queue_only_pkg")
    )
    stub_build_install(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-queue", "vercel/queue"),
            **make_dist(
                "queue-only-pkg",
                "queue_only_pkg",
                extra_files={"queue_only_pkg/__init__.py": "VALUE = 1\n"},
            ),
            **make_dist("extra-queue-pkg", "extra_queue_pkg"),
        }
    )

    out = build(project, platform=None)
    functions = out / "functions"
    queue = functions / "_queues/orders.func"
    config = json.loads((queue / ".vc-config.json").read_text())
    assert config["experimentalTriggers"] == [
        {
            "type": "queue/v2beta",
            "topic": "orders",
            "consumer": "fulfillment",
            "retryAfterSeconds": 30,
            "initialDelaySeconds": 5,
            "maxConcurrency": 4,
        }
    ]
    assert (config["maxDuration"], config["memory"], config["regions"]) == (
        120,
        1024,
        ["iad1"],
    )
    for package in ("queue_only_pkg", "extra_queue_pkg"):
        assert (queue / "_vendor" / package).is_dir()
        assert not (functions / "index.func/_vendor" / package).exists()


def test_schedule_build_output_and_tree_shaking(
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    stub_build_install: Any,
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
            "app/job/queue.py": 'topic = "tasks"\ndef CONSUME(): return "received"\n',
            "app/health/route.py": ('def GET():\n    return {"ok": True}\n'),
            "app/cleanup/schedule.py": (
                "import sched_only_pkg\n"
                'schedule = "*/30 * * * *"\n'
                'timezone = "America/New_York"\n'
                "max_duration = 60\n"
                "memory = 512\n"
                'regions = ["sfo1"]\n'
                'include = ["extra-sched-pkg"]\n'
                "def RUN():\n"
                "    return sched_only_pkg.OK\n"
            ),
            "app/reports/nightly/schedule.py": (
                'schedule = "0 0 1,15 * *"\ndef RUN():\n    return None\n'
            ),
            "app/custom/schedule.py": (
                'name = "custom.job_1"\n'
                'schedule = "0 0 * * 0,7"\n'
                "def RUN():\n"
                "    return None\n"
            ),
        },
    )

    monkeypatch.setitem(
        sys.modules, "boundary_only_pkg", types.ModuleType("boundary_only_pkg")
    )
    monkeypatch.setitem(
        sys.modules, "sched_only_pkg", types.ModuleType("sched_only_pkg")
    )
    stub_build_install(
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

    app = create_app(project / "app")
    assert make_client(app)("GET", "/v1/health").status_code == 403
    assert asyncio.run(app.dispatch_queue("tasks", {})) == "received"
    assert asyncio.run(app.run_schedule("reports-nightly")) is None
    out = build(project, platform=None)
    functions = out / "functions"
    config = json.loads((out / "config.json").read_text())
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
    assert (functions / "v1/health.func/_vendor/boundary_only_pkg").is_dir()
    assert not (functions / "_queues/job.func/_vendor/boundary_only_pkg").exists()
    assert not (
        functions / "_schedules/cleanup.func/_vendor/boundary_only_pkg"
    ).exists()
    for package in ("sched_only_pkg", "extra_sched_pkg"):
        assert (functions / "_schedules/cleanup.func/_vendor" / package).is_dir()
        assert not (functions / "v1/health.func/_vendor" / package).exists()


@pytest.mark.parametrize(
    ("source_root", "step_import"),
    [("", "from wf_test_pkg import steps"), ("src/", "from . import steps")],
    ids=["root-absolute", "src-relative"],
)
def test_workflow_build_output_and_sequential_replays(
    source_root: str,
    step_import: str,
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    stub_build_install: Any,
):
    """Build introspects real vercel-workflow subscriptions, emits flow.func
    matching actual SDK subscriptions (no unbacked step.func), traces step
    imports, and reflects WORKFLOW_SEQUENTIAL_REPLAYS=1."""
    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(tmp_path / ".wf-data"))
    namespace = "wfbuildsrc" if source_root else "wfbuild"
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "wfbuild"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_pkg.workflows:wf"\n'
            ),
            "app/route.py": 'def GET():\n    return {"hello": "world"}\n',
            f"{source_root}wf_test_pkg/__init__.py": "",
            f"{source_root}wf_test_pkg/workflows.py": (
                "from vercel import workflow\n"
                f"{step_import}\n"
                f"wf = workflow.Workflows(namespace={namespace!r})\n"
            ),
            f"{source_root}wf_test_pkg/steps.py": "import wf_step_dep\n",
        },
    )

    if source_root:
        monkeypatch.syspath_prepend(project / source_root)
    monkeypatch.setitem(sys.modules, "wf_step_dep", types.ModuleType("wf_step_dep"))
    stub_build_install(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-workflow", "vercel/workflow"),
            **make_dist("vercel-queue", "vercel/queue"),
            **make_dist(
                "wf-step-dep",
                "wf_step_dep",
                extra_files={"wf_step_dep/__init__.py": "X = 1\n"},
            ),
        }
    )

    monkeypatch.delenv("WORKFLOW_SEQUENTIAL_REPLAYS", raising=False)

    out = build(project, platform=None)
    funcs = out / "functions"
    flow = funcs / ".well-known/workflow/v1/flow.func"
    assert not (flow.parent / "step.func").exists()
    (trigger,) = json.loads((flow / ".vc-config.json").read_text())[
        "experimentalTriggers"
    ]
    assert trigger == {
        "type": "queue/v2beta",
        "topic": f"__{namespace}_wkf_workflow_*",
        "consumer": "default",
        "retryAfterSeconds": 5,
        "initialDelaySeconds": 0,
    }
    for package in ("wf_step_dep", "vercel/workflow", "vercel/queue"):
        assert (flow / "_vendor" / package).is_dir()
        assert not (funcs / "index.func/_vendor" / package).exists()
    monkeypatch.setenv("WORKFLOW_SEQUENTIAL_REPLAYS", "1")
    plan = plan_build(project)
    spec = next(f for f in plan.functions if f.name == ".well-known/workflow/v1/flow")
    assert spec.vc_config["experimentalTriggers"] == [{**trigger, "maxConcurrency": 1}]


def test_emitted_workflows_route_flow_and_owned_step_by_namespace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_project_imports,
    stub_build_install,
):
    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(tmp_path / "workflow-data"))
    project = write_project(
        tmp_path / "project",
        {
            "app/route.py": 'def GET(): return "ok"',
            "pyproject.toml": (
                '[[tool.vercel.workflows]]\nentrypoint = "registries:default"\n'
                '[[tool.vercel.workflows]]\nentrypoint = "registries:billing"\n'
            ),
            "registries.py": """from vercel import workflow
from vercel.queue import get_subscriptions, subscribe

class Registry(workflow.Workflows):
    async def http_handler(self, request):
        body = b''.join([chunk async for chunk in request.aiter_bytes(chunk_size=3)])
        headers = {'x-registry': self.namespace or 'default'}
        return workflow.HTTPResponse(202, body, headers)

default = Registry()
billing = Registry(namespace='billing')
flow = next(s for s in get_subscriptions() if s.topic == '__billing_wkf_workflow_*')
step = subscribe(topic='__billing_wkf_step_*')(flow.func)
""",
        },
    )
    stub_build_install(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-workflow", "vercel/workflow"),
            **make_dist("vercel-queue", "vercel/queue"),
        }
    )
    out = build(project, platform=None, output=tmp_path / "out")
    functions = out / "functions/.well-known/workflow/v1"
    shutil.rmtree(project)
    for kind, topics in (
        (
            "flow",
            {"__wkf_workflow_*": "default", "__billing_wkf_workflow_*": "billing"},
        ),
        ("step", {"__billing_wkf_step_*": "billing"}),
    ):
        function = functions / f"{kind}.func"
        config = json.loads((function / ".vc-config.json").read_text())
        assert {t["topic"] for t in config["experimentalTriggers"]} == set(topics)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                """import asyncio, sys, httpx
sys.modules['vercel_runtime.workers'] = None
from _chano_entrypoint import app
async def deliver():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        for topic in sys.argv[2:]:
            headers = {'x-vqs-queue-name': topic.rstrip('*') + '1'}
            r = await client.post(sys.argv[1], headers=headers, content=b'payload')
            assert r.status_code == 202 and r.content == b'payload'
            print(r.headers['x-registry'])
asyncio.run(deliver())
""",
                f"/.well-known/workflow/v1/{kind}",
                *topics,
            ],
            cwd=function,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines() == list(topics.values())


def test_queue_and_schedule_stay_separate_from_their_http_bundle(
    tmp_path: Path,
    isolated_project_imports: None,
    stub_build_install: Any,
    monkeypatch: pytest.MonkeyPatch,
):

    stub_build_install(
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
                'topic = "orders"\n\n'
                'def CONSUME(payload: dict):\n    return {"order": payload["id"]}\n'
            ),
            "app/cleanup/schedule.py": (
                'schedule = "0 * * * *"\n\ndef RUN():\n    return {"cleaned": True}\n'
            ),
        },
    )

    out = build(project, platform=None, output=tmp_path / "out")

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
    monkeypatch.setitem(sys.modules, "vercel.queue", None)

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


def test_dispatch_delivers_the_same_group_id_as_the_sdk(
    tmp_path, isolated_project_imports
):
    from vercel.queue import sanitize_name

    @settings(max_examples=30)
    @given(st.text(alphabet="abcXYZ019-_./:é日", min_size=1, max_size=24))
    def dispatch(group: str):
        with TemporaryDirectory(dir=tmp_path) as directory:
            project = write_project(
                Path(directory),
                {
                    "app/jobs/queue.py": (
                        f'topic = "jobs"\nconsumer = {group!r}\n'
                        "from chano import Request\n"
                        "def CONSUME(request: Request):\n"
                        '    return request.headers["ce-vqsconsumergroup"]\n'
                    ),
                },
            )
            assert asyncio.run(
                invoke_queue(project / "app", "jobs", {}, consumer=group)
            ) == sanitize_name(group)

    dispatch()


def test_queue_consume_sync_async_validation_and_depends(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qval"\nversion = "0.1.0"\n',
            "app/orders/queue.py": (
                "from typing import Annotated\n"
                "import msgspec\n"
                "from chano import Depends, Request, after\n"
                "\n"
                'topic = "orders"\n'
                "after_events = []\n"
                "\n"
                "class OrderEvent(msgspec.Struct):\n"
                "    order_id: str\n"
                "    amount: Annotated[int, msgspec.Meta(gt=0)]\n"
                "\n"
                "def get_prefix() -> str:\n"
                '    return "ord"\n'
                "\n"
                "async def CONSUME(\n"
                "    event: OrderEvent,\n"
                "    request: Request,\n"
                "    prefix: str = Depends(get_prefix),\n"
                "):\n"
                "    after(lambda oid: after_events.append(oid), event.order_id)\n"
                "    return {\n"
                '        "key": f"{prefix}:{event.order_id}",\n'
                '        "amount": event.amount,\n'
                '        "topic_header": request.headers.get("ce-vqsqueuename"),\n'
                '        "consumer_header": request.headers.get(\n'
                '            "ce-vqsconsumergroup"\n'
                "        ),\n"
                "    }\n"
            ),
            "app/sync_job/queue.py": (
                'topic = "sync-events"\n'
                "def CONSUME(item: dict[str, int]):\n"
                '    return {"total": sum(item.values())}\n'
            ),
        },
    )

    app = create_app(project / "app")
    result = asyncio.run(
        app.dispatch_queue("orders", {"order_id": "123", "amount": 50})
    )
    assert result == {
        "key": "ord:123",
        "amount": 50,
        "topic_header": "orders",
        "consumer_header": "default",
    }
    orders_queue = next(q for q in app.queues if q.trigger.topic == "orders")
    assert orders_queue.module.after_events == ["123"]

    sync_result = asyncio.run(
        invoke_queue(project / "app", "sync-events", {"a": 2, "b": 3})
    )
    assert sync_result == {"total": 5}

    with pytest.raises(RequestValidationError) as exc_info:
        asyncio.run(app.dispatch_queue("orders", {"order_id": "123", "amount": -5}))
    assert exc_info.value.errors[0]["loc"] == ["body", "amount"]


def test_queue_multi_consumer_dev_trigger_and_asgi_app(
    tmp_path: Path, monkeypatch: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qmulti"\nversion = "0.1.0"\n',
            "app/boundary.py": (
                "from chano import Boundary, JSONResponse, Request\n"
                "def handle_runtime(request: Request, exc: RuntimeError):\n"
                '    return JSONResponse({"handled": str(exc)}, status_code=503)\n'
                "boundary = Boundary(recover=[handle_runtime])\n"
            ),
            "app/billing/queue.py": (
                'topic = "orders"\n'
                'consumer = "billing"\n'
                "def CONSUME(payload: dict):\n"
                '    if payload.get("boom"):\n'
                '        raise RuntimeError("retry me")\n'
                '    return {"billed": payload["id"]}\n'
            ),
            "app/analytics/queue.py": (
                'topic = "orders"\n'
                'consumer = "analytics"\n'
                "async def CONSUME(payload: dict):\n"
                '    return {"tracked": payload["id"]}\n'
            ),
        },
    )
    app = create_app(project / "app")
    dev_client = make_client(app)
    assert dev_client("GET", "/openapi.json").json()["paths"] == {}
    resp = dev_client(
        "POST", "/_chano/queues/orders?consumer=analytics", json={"id": "o3"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"tracked": "o3"}
    assert dev_client("POST", "/_chano/queues/unknown", json={}).status_code == 404
    with pytest.raises(QueueNotFoundError):
        asyncio.run(app.dispatch_queue("unknown", {}))

    # KeyError inside CONSUME must NOT become 404!
    assert (
        dev_client(
            "POST", "/_chano/queues/orders?consumer=billing", json={}
        ).status_code
        == 500
    )
    with pytest.raises(KeyError, match="'id'"):
        asyncio.run(app.dispatch_queue("orders", {}, consumer="billing"))

    # Deployed single-consumer ASGI app (simulating vercel-queue absent):
    # plain local POST works, but platform CloudEvent delivery refuses to fake 200.
    monkeypatch.setitem(sys.modules, "vercel.queue", None)
    q_app = create_queue_app(project / "app", "_queues/billing")
    q_client = make_client(q_app)
    assert q_client("POST", "/_queues/billing", json={"id": "o4"}).json() == {
        "billed": "o4"
    }
    assert q_client("GET", "/_queues/billing").status_code == 405
    assert (
        q_client(
            "POST",
            "/_queues/billing",
            content=b"{bad",
            headers={"content-type": "application/json"},
        ).status_code
        == 422
    )
    boom = q_client("POST", "/_queues/billing", json={"boom": True})
    assert boom.status_code == 500
    ce_without_sdk = q_client(
        "POST",
        "/_queues/billing",
        json={"id": "o5"},
        headers={
            "ce-type": "com.vercel.queue.v2beta",
            "ce-vqsmessageid": "msg_1",
            "ce-vqsreceipthandle": "rcpt_1",
        },
    )
    assert ce_without_sdk.status_code == 500
    assert "vercel-queue" in ce_without_sdk.text


def test_queue_wildcard_dispatch_and_deterministic_consumer_matching(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qwild"\nversion = "0.1.0"\n',
            "app/wild/queue.py": (
                "from chano import Request\n"
                'topic = "orders-*"\n'
                'consumer = "order.worker"\n'
                "def CONSUME(payload: dict, request: Request):\n"
                "    return {\n"
                '        "which": "dot",\n'
                '        "topic": request.headers["ce-vqsqueuename"],\n'
                '        "id": payload["id"],\n'
                "    }\n"
            ),
            "app/escaped/queue.py": (
                "from chano import Request\n"
                'topic = "orders-*"\n'
                'consumer = "order_Dworker"\n'
                "def CONSUME(payload: dict, request: Request):\n"
                "    return {\n"
                '        "which": "literal_underscore_D",\n'
                '        "topic": request.headers["ce-vqsqueuename"],\n'
                '        "id": payload["id"],\n'
                "    }\n"
            ),
        },
    )

    app = create_app(project / "app")
    # Wildcard pattern `orders-*` matches concrete topic `orders-placed` locally
    # and delivers concrete `ce-vqsqueuename: orders-placed`.
    all_res = asyncio.run(app.dispatch_queue("orders-placed", {"id": "o1"}))
    assert all_res == {
        "order_Dworker": {"which": "dot", "topic": "orders-placed", "id": "o1"},
        "order__Dworker": {
            "which": "literal_underscore_D",
            "topic": "orders-placed",
            "id": "o1",
        },
    }

    # Deterministic consumer matching: `order_Dworker` matches ONLY the literal
    # `order_Dworker` consumer (normalized `order__Dworker`), NEVER `order.worker`!
    only_dot = asyncio.run(
        app.dispatch_queue("orders-placed", {"id": "o2"}, consumer="order.worker")
    )
    assert only_dot == {"which": "dot", "topic": "orders-placed", "id": "o2"}

    only_literal = asyncio.run(
        app.dispatch_queue("orders-placed", {"id": "o3"}, consumer="order_Dworker")
    )
    assert only_literal == {
        "which": "literal_underscore_D",
        "topic": "orders-placed",
        "id": "o3",
    }
    assert (
        make_client(app)("POST", "/_chano/queues/emails-sent", json={}).status_code
        == 404
    )


def test_queue_consumer_lookup_strips_whitespace(tmp_path: Path):
    project = write_project(
        tmp_path,
        {
            "app/orders/queue.py": (
                'topic = "orders"\n'
                'consumer = " default "\n'
                'def CONSUME(item_id: int):\n    return {"item_id": item_id}\n'
            ),
        },
    )
    result = asyncio.run(
        invoke_queue(project / "app", "orders", 7, consumer=" default ")
    )
    assert result == {"item_id": 7}
    assert asyncio.run(
        invoke_queue(project / "app", "orders", 8, consumer="default")
    ) == {"item_id": 8}


def test_queue_duplicate_topic_consumer_rejected(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qdup"\nversion = "0.1.0"\n',
            "app/a/queue.py": 'topic = "orders"\ndef CONSUME():\n    return 1\n',
            "app/b/queue.py": 'topic = "orders"\ndef CONSUME():\n    return 2\n',
        },
    )
    with pytest.raises(ValueError, match="duplicate queue consumer"):
        plan_build(project)


@pytest.mark.parametrize("other_topic", ["orders-placed", "orders-v1-*"])
def test_overlapping_topics_cannot_deliver_twice_to_one_group(
    tmp_path, isolated_project_imports, other_topic
):
    write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/wild/queue.py": 'topic = "orders-*"\ndef CONSUME(): pass\n',
            "app/other/queue.py": f"topic = {other_topic!r}\ndef CONSUME(): pass\n",
        },
    )
    with pytest.raises(ValueError, match="overlapping queue topics"):
        plan_build(tmp_path)


def test_schedule_run_sync_async_depends_and_asgi(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "srun"\nversion = "0.1.0"\n',
            "app/cleanup/schedule.py": (
                "from typing import Annotated\n"
                "from chano import Depends, Request, after\n"
                'schedule = "*/15 * * * *"\n'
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
                'schedule = "0 0 * * *"\ndef RUN():\n    return {"sync": True}\n'
            ),
        },
    )

    app = create_app(project / "app")
    res = asyncio.run(app.run_schedule("cleanup"))
    assert res == {"deleted": 25, "method": "POST"}
    cleanup_job = next(s for s in app.schedules if s.spec.name == "cleanup")
    assert cleanup_job.module.after_log == [25]

    sync_res = asyncio.run(invoke_schedule(project / "app", "_schedules/sync_job"))
    assert sync_res == {"sync": True}

    # Deployed single-schedule ASGI app accepts POST and GET, rejects DELETE.
    s_app = create_schedule_app(project / "app", "_schedules/cleanup")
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
                'schedule = "0 * * * *"\n'
                "calls = 0\n"
                "def RUN():\n"
                "    global calls\n"
                "    calls += 1\n"
                '    return {}["missing"]\n'
            ),
        },
    )

    app = create_app(project / "app")
    job = app.schedules[0]
    client = make_client(app)

    assert client("POST", "/_chano/schedules/nope").status_code == 404
    with pytest.raises(ScheduleNotFoundError):
        asyncio.run(app.run_schedule("nope"))

    resp = client("POST", "/_chano/schedules/buggy")
    assert resp.status_code == 500
    assert job.module.calls == 1

    with pytest.raises(KeyError, match="'missing'"):
        asyncio.run(app.run_schedule("buggy"))
    assert job.module.calls == 2


def test_queue_build_fails_when_vercel_queue_missing_from_store(
    tmp_path: Path, isolated_project_imports: Any, stub_build_install: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qmissing"\nversion = "0.1.0"\n',
            "app/orders/queue.py": (
                'topic = "orders"\n'
                'def CONSUME(payload: dict):\n    return {"ok": payload}\n'
            ),
        },
    )

    stub_build_install(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
        }
    )

    plan = plan_build(project, python="3.12", platform=None)
    with pytest.raises(RuntimeError, match="requires 'vercel-queue'"):
        emit_build(plan)


@pytest.mark.parametrize(
    ("declaration", "field"),
    [
        ("", "topic"),
        ('topic = "bad topic!"', "topic"),
        ('topic = "t"\nconsumer = ""', "consumer"),
        ('topic = "t"\nretry_after = 0', "retry_after"),
        ('topic = "t"\nretry_after = 86401', "retry_after"),
        ('topic = "t"\nretry_after = True', "retry_after"),
        ('topic = "t"\ninitial_delay = -1', "initial_delay"),
        ('topic = "t"\ninitial_delay = 86401', "initial_delay"),
        ('topic = "t"\nmax_concurrency = 0', "max_concurrency"),
    ],
)
def test_build_rejects_invalid_queue_trigger(
    tmp_path, isolated_project_imports, declaration, field
):
    write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/job/queue.py": declaration + "\ndef CONSUME(): pass\n",
        },
    )
    with pytest.raises(ValueError, match=f"invalid `{field}`"):
        plan_build(tmp_path)


@pytest.mark.parametrize(
    ("declaration", "reason"),
    [
        ("", "invalid `schedule`"),
        ('schedule = "* * *"', "5-field cron"),
        ('schedule = "60 0 * * *"', "out of bounds"),
        ('schedule = "*/0 * * * *"', "step must be >= 1"),
        ('schedule = "5-2 * * * *"', "out of bounds"),
        ('schedule = "0 9 * * MON"', "invalid day-of-week field"),
        ('schedule = "0 0 1 * 1"', "cannot constrain both day-of-month"),
        ('schedule = "1,,2 * * * *"', "empty item"),
        ('schedule = "0 * * * *"\ntimezone = "Mars/Olympus"', "unknown IANA timezone"),
        ('schedule = "0 * * * *"\nname = "-bad"', "invalid schedule name"),
    ],
)
def test_build_rejects_invalid_schedule(
    tmp_path, isolated_project_imports, declaration, reason
):
    write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/job/schedule.py": declaration + "\ndef RUN(): pass\n",
        },
    )
    with pytest.raises(ValueError, match=reason):
        plan_build(tmp_path)


@pytest.mark.parametrize(
    ("file", "source", "reason"),
    [
        ("queue.py", 'topic = "jobs"', "invalid `CONSUME`"),
        ("schedule.py", 'schedule = "0 * * * *"', "invalid `RUN`"),
        ("queue.py", 'topic = "jobs"\ndef CONSUME(): yield 1', "generator functions"),
        (
            "schedule.py",
            'schedule = "0 * * * *"\ndef RUN(): yield 1',
            "generator functions",
        ),
    ],
)
def test_build_requires_callable_job_handlers(
    tmp_path, isolated_project_imports, file, source, reason
):
    write_project(tmp_path, {"pyproject.toml": "", f"app/job/{file}": source})
    with pytest.raises(TypeError, match=reason):
        plan_build(tmp_path)


def test_schedule_name_collision_rejected(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "scollide"\nversion = "0.1.0"\n',
            "app/a/b/schedule.py": 'schedule = "0 * * * *"\ndef RUN():\n    return 1\n',
            "app/other/schedule.py": (
                'name = "a-b"\nschedule = "0 * * * *"\ndef RUN():\n    return 2\n'
            ),
        },
    )
    with pytest.raises(ValueError, match="duplicate schedule name 'a-b'"):
        plan_build(project)


@pytest.mark.parametrize(
    ("toml_text", "match"),
    [
        (
            '[[tool.vercel.workflows]]\nentrypoint = "no_colon"\n',
            "invalid workflow entrypoint",
        ),
        (
            '[[tool.vercel.workflows]]\nentrypoint = "app.wf:a:b"\n',
            "invalid workflow entrypoint",
        ),
        (
            '[[tool.vercel.workflows]]\nentrypoint = "1bad:wf"\n',
            "invalid workflow entrypoint",
        ),
        (
            "[[tool.vercel.workflows]]\n"
            'entrypoint = "app.wf:wf"\n'
            "[[tool.vercel.workflows]]\n"
            'entrypoint = "app.wf:wf"\n',
            "duplicate",
        ),
        (
            '[tool.vercel]\nworkflows = "not-a-list"\n',
            "expected an array of tables",
        ),
        (
            "[tool.chano]\nworkflows = []\n",
            "invalid \\[tool.chano\\]",
        ),
    ],
)
def test_workflow_config_validation_errors(tmp_path: Path, toml_text: str, match: str):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(toml_text)
    with pytest.raises(ValueError, match=match):
        load_config(pyproject)


@pytest.mark.parametrize(
    ("module", "error", "reason"),
    [
        (
            "import missing_app_dependency",
            ModuleNotFoundError,
            "missing_app_dependency",
        ),
        ("other = object()", AttributeError, "attribute 'wf' not found"),
        (
            "class Registry:\n    namespace = 'not-valid'\n"
            "    async def http_handler(self, req): pass\nwf = Registry()",
            ValueError,
            "Invalid queue namespace",
        ),
    ],
)
def test_workflow_build_reports_registry_configuration_errors(
    tmp_path, isolated_project_imports, module, error, reason
):
    write_project(
        tmp_path,
        {
            "app/route.py": "def GET(): return 1",
            "pyproject.toml": (
                '[[tool.vercel.workflows]]\nentrypoint = "invalid_registry:wf"\n'
            ),
            "invalid_registry.py": module,
        },
    )
    with pytest.raises(error, match=reason):
        plan_build(tmp_path)


def test_workflow_build_fails_without_sdk_or_subscriptions(
    tmp_path: Path, monkeypatch: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "wfnosdkbuild"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_nosdk_b:wf"\n'
            ),
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "wf_test_nosdk_b.py": (
                "from vercel import workflow\n"
                'wf = workflow.Workflows(namespace="computed")\n'
            ),
        },
    )

    # Without vercel-workflow / vercel-queue in build env, fail loudly (no fallback).
    monkeypatch.setitem(sys.modules, "vercel.queue", None)
    monkeypatch.setitem(sys.modules, "vercel.workflow", None)
    with pytest.raises(
        RuntimeError, match="must be installed in the build environment"
    ):
        plan_build(project, python="3.12", platform=None)

    # Restore SDK; non-serving registry (as_vercel_job=False) fails even when
    # another serving registry exists in the same module with the same namespace.
    monkeypatch.undo()
    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(tmp_path / ".wf-own"))
    shared_mod = (
        "from vercel import workflow\n"
        'serving = workflow.Workflows(namespace="shared")\n'
        'non_serving = workflow.Workflows(namespace="shared", as_vercel_job=False)\n'
        'unconfigured = workflow.Workflows(namespace="other")\n'
    )
    unbacked = write_project(
        tmp_path / "unbacked",
        {
            "pyproject.toml": (
                '[project]\nname = "wfunbacked"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_ownership:non_serving"\n'
            ),
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "wf_test_ownership.py": shared_mod,
        },
    )
    with pytest.raises(RuntimeError, match="does not serve queue deliveries"):
        plan_build(unbacked, python="3.12", platform=None)

    # Configuring only `serving` emits ONLY `__shared_wkf_workflow_*` and does
    # NOT emit `unconfigured`'s `__other_wkf_workflow_*` subscription.
    configured = write_project(
        tmp_path / "configured",
        {
            "pyproject.toml": (
                '[project]\nname = "wfconfigured"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_ownership:serving"\n'
            ),
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "wf_test_ownership.py": shared_mod,
        },
    )
    monkeypatch.delenv("WORKFLOW_SEQUENTIAL_REPLAYS", raising=False)
    plan = plan_build(configured, python="3.12", platform=None)
    by_name = {f.name: f for f in plan.functions}
    assert by_name[".well-known/workflow/v1/flow"].vc_config[
        "experimentalTriggers"
    ] == [
        {
            "type": "queue/v2beta",
            "topic": "__shared_wkf_workflow_*",
            "consumer": "default",
            "retryAfterSeconds": 5,
            "initialDelaySeconds": 0,
        }
    ]


def test_workflow_local_dev_without_sdk_is_graceful(
    tmp_path: Path, monkeypatch: Any, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "wfnosdk"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_nosdk:wf"\n'
            ),
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "wf_test_nosdk.py": (
                "from vercel import workflow\nwf = workflow.Workflows()\n"
            ),
        },
    )

    monkeypatch.setitem(sys.modules, "vercel", None)
    monkeypatch.setitem(sys.modules, "vercel.workflow", None)
    monkeypatch.setitem(sys.modules, "vercel.queue", None)

    app = create_app(project / "app")
    client = make_client(app)
    assert client("GET", "/").json() == {"ok": True}
    assert client("POST", "/.well-known/workflow/v1/flow").status_code == 404

    write_project(project, {"wf_test_plain.py": "wf = object()\n"})
    sys.path.insert(0, str(project))
    with pytest.raises(RuntimeError, match="vercel-workflow is required"):
        create_workflow_app(["wf_test_plain:wf"])


def test_workflow_app_falls_back_on_partial_vercel_sdk(
    tmp_path: Path, monkeypatch: Any, isolated_project_imports: Any
):
    project = tmp_path / "wf-partial-sdk"
    write_project(
        project,
        {
            "wf_test_partial.py": (
                "from types import SimpleNamespace\n\n"
                "class _Registry:\n"
                "    namespace = None\n\n"
                "    async def http_handler(self, req):\n"
                "        return SimpleNamespace(\n"
                "            status=200,\n"
                '            headers={"content-type": "application/json"},\n'
                "            body=b'{\"fallback\": true}',\n"
                "        )\n\n"
                "wf = _Registry()\n"
            ),
            "vercel_runtime/__init__.py": "",
            "vercel_runtime/workers.py": "import vercel_workflow.dependencies\n",
            "vercel_workflow/__init__.py": "",
        },
    )
    sys.path.insert(0, str(project))

    fake_vr = types.ModuleType("vercel_runtime")
    fake_vr.__path__ = [str(project / "vercel_runtime")]
    monkeypatch.setitem(sys.modules, "vercel_runtime", fake_vr)
    monkeypatch.delitem(sys.modules, "vercel_runtime.workers", raising=False)
    monkeypatch.delitem(sys.modules, "vercel_workflow", raising=False)
    monkeypatch.delitem(sys.modules, "vercel_workflow.dependencies", raising=False)

    app = create_workflow_app(["wf_test_partial:wf"])
    client = make_client(app)
    resp = client("POST", "/.well-known/workflow/v1/flow", json={"ok": True})
    assert resp.status_code == 200
    assert resp.json() == {"fallback": True}


def test_workflow_ignores_unrelated_queue_subscriber_on_step_topic(
    tmp_path: Path, monkeypatch: Any, isolated_project_imports: Any
):
    """Real-SDK regression test: an unrelated @vercel.queue.subscribe on
    `__review_wkf_step_*` must NOT be attributed to Workflows(namespace="review")."""
    import vercel.queue as vq

    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(tmp_path / ".wf-review"))
    monkeypatch.delenv("WORKFLOW_SEQUENTIAL_REPLAYS", raising=False)

    project = write_project(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "wfreview"\nversion = "0.1.0"\n'
                "[[tool.vercel.workflows]]\n"
                'entrypoint = "wf_test_review:wf"\n'
            ),
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "wf_test_review.py": (
                "from vercel import workflow\n"
                "from vercel.queue import subscribe\n"
                'wf = workflow.Workflows(namespace="review")\n'
                '@subscribe(topic="__review_wkf_step_*", consumer_group="unrelated")\n'
                "async def unrelated_subscriber(payload: bytes) -> None:\n"
                "    return None\n"
            ),
        },
    )

    plan = plan_build(project, python="3.12", platform=None)
    by_name = {f.name: f for f in plan.functions}
    assert set(by_name) == {"index", ".well-known/workflow/v1/flow"}
    assert by_name[".well-known/workflow/v1/flow"].vc_config[
        "experimentalTriggers"
    ] == [
        {
            "type": "queue/v2beta",
            "topic": "__review_wkf_workflow_*",
            "consumer": "default",
            "retryAfterSeconds": 5,
            "initialDelaySeconds": 0,
        }
    ]
    # Confirm the unrelated subscriber really was registered in vercel.queue
    # yet ignored by workflow trigger introspection.
    assert any(
        s.topic == "__review_wkf_step_*" and s.consumer_group == "unrelated"
        for s in vq.get_subscriptions()
    )
