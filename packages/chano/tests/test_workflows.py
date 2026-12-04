"""Workflows: serving the SDK's registries locally, deployed, and in builds."""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from chano import (
    create_app,
    load_config,
)
from chano.build import build, plan_build
from chano.requests import Message
from chano.workflows import (
    create_workflow_app,
    workflow_flow_trigger,
    workflow_step_trigger,
)
from tests.helpers import (
    make_client,
    make_dist,
    simulate_missing_packages,
    stub_importable_module,
    write_project,
)


def test_deployed_workflow_worker_answers_queue_probe(
    tmp_path, isolated_project_imports, monkeypatch, worker_broker, workflow_data_dir
):
    from vercel import workflow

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


@pytest.mark.slow
def test_workflow_real_sdk_runs_to_completion_under_app_lifespan(
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    workflow_data_dir: Path,
):
    from vercel import workflow

    monkeypatch.setenv("WORKFLOW_PUBLIC_MANIFEST", "1")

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


@pytest.mark.parametrize(
    ("source_root", "step_import"),
    [("", "from wf_test_pkg import steps"), ("src/", "from . import steps")],
    ids=["root-absolute", "src-relative"],
)
def test_build_emits_a_flow_trigger_matching_the_sdk_subscription(
    source_root: str,
    step_import: str,
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    offline_build: Any,
    workflow_data_dir: Path,
):
    """Build introspects real vercel-workflow subscriptions, emits flow.func
    matching actual SDK subscriptions (no unbacked step.func), traces step
    imports, and reflects WORKFLOW_SEQUENTIAL_REPLAYS=1."""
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
    stub_importable_module(monkeypatch, "wf_step_dep")
    offline = offline_build(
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

    out = build(project, platform=None, **offline)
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


@pytest.mark.parametrize(
    ("kind", "namespaces", "topics", "expected_values"),
    [
        pytest.param(
            "flow",
            (None, "billing"),
            {"__wkf_workflow_*": "default", "__billing_wkf_workflow_*": "billing"},
            (60, 5, 0),
            id="flow",
        ),
        pytest.param(
            "step",
            ("stepother", "stepbilling"),
            {"__stepbilling_wkf_step_*": "stepbilling"},
            ("max", 13, 9),
            id="step",
        ),
    ],
)
def test_emitted_workflows_route_flow_and_owned_step_by_namespace(
    tmp_path: Path,
    isolated_project_imports,
    offline_build,
    workflow_data_dir,
    kind: str,
    namespaces: tuple[str | None, str],
    topics: dict[str, str],
    expected_values: tuple[int | str, int, int],
):
    first_namespace, billing_namespace = namespaces
    project = write_project(
        tmp_path / "project",
        {
            "app/route.py": 'def GET(): return "ok"',
            "pyproject.toml": (
                '[[tool.vercel.workflows]]\nentrypoint = "registries:default"\n'
                '[[tool.vercel.workflows]]\nentrypoint = "registries:billing"\n'
            ),
            "registries.py": (
                f"first_namespace = {first_namespace!r}\n"
                f"billing_namespace = {billing_namespace!r}\n"
                """from vercel import workflow
from vercel.queue import get_subscriptions, subscribe

class Registry(workflow.Workflows):
    async def http_handler(self, request):
        body = b''.join([chunk async for chunk in request.aiter_bytes(chunk_size=3)])
        headers = {'x-registry': self.namespace or 'default'}
        return workflow.HTTPResponse(202, body, headers)

default = Registry(namespace=first_namespace)
billing = Registry(namespace=billing_namespace)
flow_topic = f'__{billing_namespace}_wkf_workflow_*'
flow = next(s for s in get_subscriptions() if s.topic == flow_topic)
step = subscribe(
    topic=f'__{billing_namespace}_wkf_step_*', retry_after=13, initial_delay=9
)(flow.func)
"""
            ),
        },
    )
    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-workflow", "vercel/workflow"),
            **make_dist("vercel-queue", "vercel/queue"),
        }
    )
    out = build(project, platform=None, output=tmp_path / "out", **offline)
    functions = out / "functions/.well-known/workflow/v1"
    shutil.rmtree(project)
    function = functions / f"{kind}.func"
    config = json.loads((function / ".vc-config.json").read_text())
    assert {t["topic"] for t in config["experimentalTriggers"]} == set(topics)
    for trigger in config["experimentalTriggers"]:
        assert (
            config["maxDuration"],
            trigger["retryAfterSeconds"],
            trigger["initialDelaySeconds"],
        ) == expected_values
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


def test_build_only_emits_workflow_registries_that_can_serve_deliveries(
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
    simulate_missing_packages(monkeypatch, "vercel.queue", "vercel.workflow")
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

    simulate_missing_packages(monkeypatch, "vercel", "vercel.workflow", "vercel.queue")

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
    tmp_path: Path, isolated_project_imports: Any, workflow_data_dir: Path
):
    """Real-SDK regression test: an unrelated @vercel.queue.subscribe on
    `__review_wkf_step_*` must NOT be attributed to Workflows(namespace="review")."""
    import vercel.queue as vq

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


@pytest.mark.parametrize(
    "build_trigger",
    [workflow_flow_trigger, workflow_step_trigger],
    ids=["flow", "step"],
)
def test_workflow_trigger_distinguishes_omitted_and_zero_duration(build_trigger):
    assert build_trigger(initial_delay=timedelta()) == build_trigger(initial_delay=0)
    assert build_trigger(retry_after=timedelta(seconds=5)) == build_trigger()
    assert build_trigger()["initialDelaySeconds"] == 0
    assert "initialDelaySeconds" not in build_trigger(initial_delay=None)
    assert "retryAfterSeconds" not in build_trigger(retry_after=None)
