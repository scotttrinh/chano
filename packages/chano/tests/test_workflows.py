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
from chano._runtime import load
from chano.build import build
from chano.requests import Message
from chano.workflows import (
    create_workflow_app,
    workflow_flow_trigger,
    workflow_step_trigger,
)
from tests.helpers import (
    asgi,
    body_messages,
    make_client,
    make_dist,
    simulate_missing_packages,
    stub_importable_module,
    write_project,
)


@pytest.fixture(autouse=True)
def isolated_workflow_subscriptions():
    from vercel.queue.testing import clear_subscriptions

    clear_subscriptions()
    yield
    clear_subscriptions()


@pytest.fixture
def offline_workflow_build(offline_build):
    return offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-workflow", "vercel/workflow"),
            **make_dist("vercel-queue", "vercel/queue"),
        }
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
    manifest = tmp_path / "_chano_function.json"
    manifest.write_text(
        json.dumps(
            {
                "kind": "workflow",
                "modules": ["worker_flow"],
                "entrypoints": ["worker_flow:wf"],
            }
        )
    )
    client = make_client(load(manifest))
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
    ("replay_environment", "concurrency_setting"),
    [
        pytest.param({}, {}, id="default"),
        pytest.param(
            {"WORKFLOW_SEQUENTIAL_REPLAYS": "1"},
            {"maxConcurrency": 1},
            id="sequential",
        ),
    ],
)
@pytest.mark.parametrize(
    ("source_root", "step_import", "namespace", "extra_import_roots"),
    [
        pytest.param(
            "", "from wf_test_pkg import steps", "wfbuild", (), id="root-absolute"
        ),
        pytest.param(
            "src/", "from . import steps", "wfbuildsrc", ("src",), id="src-relative"
        ),
    ],
)
def test_build_emits_a_flow_trigger_matching_the_sdk_subscription(
    source_root: str,
    step_import: str,
    namespace: str,
    extra_import_roots: tuple[str, ...],
    replay_environment: dict[str, str],
    concurrency_setting: dict[str, int],
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    offline_build,
    workflow_data_dir: Path,
):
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

    for root in extra_import_roots:
        monkeypatch.syspath_prepend(project / root)
    stub_importable_module(monkeypatch, "wf_step_dep")
    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-workflow", "vercel/workflow"),
            **make_dist("vercel-queue", "vercel/queue"),
            **make_dist("wf-step-dep", "wf_step_dep"),
        }
    )
    for name, value in replay_environment.items():
        monkeypatch.setenv(name, value)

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
        **concurrency_setting,
    }
    for package in ("wf_step_dep", "vercel/workflow", "vercel/queue"):
        assert (flow / "_vendor" / package).is_dir()
        assert not (funcs / "index.func/_vendor" / package).exists()


@pytest.fixture
def built_workflow_registries(
    request,
    tmp_path,
    isolated_project_imports,
    offline_workflow_build,
    workflow_data_dir,
):
    kind, first_namespace, billing_namespace = request.param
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
    out = build(
        project, platform=None, output=tmp_path / "out", **offline_workflow_build
    )
    function = out / f"functions/.well-known/workflow/v1/{kind}.func"
    return kind, function, project


@pytest.mark.parametrize(
    ("built_workflow_registries", "topics", "expected_values"),
    [
        pytest.param(
            ("flow", None, "billing"),
            {"__wkf_workflow_*", "__billing_wkf_workflow_*"},
            (60, 5, 0),
            id="flow",
        ),
        pytest.param(
            ("step", "stepother", "stepbilling"),
            {"__stepbilling_wkf_step_*"},
            ("max", 13, 9),
            id="step",
        ),
    ],
    indirect=["built_workflow_registries"],
)
def test_build_emits_namespace_triggers_with_owned_step_settings(
    built_workflow_registries, topics, expected_values
):
    _, function, _ = built_workflow_registries
    config = json.loads((function / ".vc-config.json").read_text())
    assert {t["topic"] for t in config["experimentalTriggers"]} == topics
    for trigger in config["experimentalTriggers"]:
        assert (
            config["maxDuration"],
            trigger["retryAfterSeconds"],
            trigger["initialDelaySeconds"],
        ) == expected_values


@pytest.mark.parametrize(
    ("built_workflow_registries", "topics"),
    [
        pytest.param(
            ("flow", None, "billing"),
            {"__wkf_workflow_1": "default", "__billing_wkf_workflow_1": "billing"},
            id="flow",
        ),
        pytest.param(
            ("step", "stepother", "stepbilling"),
            {"__stepbilling_wkf_step_1": "stepbilling"},
            id="step",
        ),
    ],
    indirect=["built_workflow_registries"],
)
def test_built_workflows_deliver_to_the_correct_namespace(
    built_workflow_registries, topics
):
    kind, function, project = built_workflow_registries
    shutil.rmtree(project)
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
            headers = {'x-vqs-queue-name': topic}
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
    tmp_path, isolated_project_imports, offline_build, module, error, reason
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
    offline = offline_build()
    with pytest.raises(error, match=reason):
        build(tmp_path, platform=None, **offline)


def _workflow_project(root: Path, entrypoint: str, source: str) -> Path:
    return write_project(
        root,
        {
            "pyproject.toml": (
                "[[tool.vercel.workflows]]\n"
                f'entrypoint = "workflow_registry:{entrypoint}"\n'
            ),
            "app/route.py": 'def GET(): return {"ok": True}',
            "workflow_registry.py": source,
        },
    )


_SHARED_REGISTRIES = (
    "from vercel import workflow\n"
    'serving = workflow.Workflows(namespace="shared")\n'
    'non_serving = workflow.Workflows(namespace="shared", as_vercel_job=False)\n'
    'unconfigured = workflow.Workflows(namespace="other")\n'
)


def test_build_requires_workflow_sdk_in_build_environment(
    tmp_path, monkeypatch, isolated_project_imports, offline_workflow_build
):
    project = _workflow_project(tmp_path, "serving", _SHARED_REGISTRIES)
    simulate_missing_packages(monkeypatch, "vercel.queue", "vercel.workflow")
    with pytest.raises(
        RuntimeError, match="must be installed in the build environment"
    ):
        build(project, platform=None, **offline_workflow_build)


def test_build_rejects_non_serving_workflow_registry(
    tmp_path, isolated_project_imports, workflow_data_dir, offline_workflow_build
):
    project = _workflow_project(tmp_path, "non_serving", _SHARED_REGISTRIES)
    with pytest.raises(RuntimeError, match="does not serve queue deliveries"):
        build(project, platform=None, **offline_workflow_build)


def test_build_only_emits_triggers_for_configured_workflow_registry(
    tmp_path,
    monkeypatch,
    isolated_project_imports,
    workflow_data_dir,
    offline_workflow_build,
):
    project = _workflow_project(tmp_path, "serving", _SHARED_REGISTRIES)
    monkeypatch.delenv("WORKFLOW_SEQUENTIAL_REPLAYS", raising=False)
    out = build(project, platform=None, **offline_workflow_build)
    flow = out / "functions/.well-known/workflow/v1/flow.func/.vc-config.json"
    assert json.loads(flow.read_text())["experimentalTriggers"] == [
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


def test_workflow_registry_stream_ends_when_client_disconnects_mid_upload(
    tmp_path, isolated_project_imports, monkeypatch, workflow_data_dir
):
    monkeypatch.syspath_prepend(tmp_path)
    simulate_missing_packages(monkeypatch, "vercel_runtime.workers")
    write_project(
        tmp_path,
        {
            "workflow_upload.py": (
                "from vercel import workflow\n"
                "class Registry(workflow.Workflows):\n"
                "    async def http_handler(self, request):\n"
                "        chunks = [chunk async for chunk in request.aiter_bytes()]\n"
                "        body = b''.join(chunks)\n"
                "        return workflow.HTTPResponse(200, body, {})\n"
                'wf = Registry(namespace="upload")\n'
            ),
        },
    )
    messages = iter(
        [
            {"type": "http.request", "body": b"partial upload", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )

    async def receive():
        return next(messages)

    client = asgi(create_workflow_app(["workflow_upload:wf"]))
    sent = client.post("/.well-known/workflow/v1/flow", receive=receive)
    assert sent[0]["status"] == 200
    assert [message["body"] for message in body_messages(sent)] == [b"partial upload"]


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
    tmp_path: Path,
    isolated_project_imports: Any,
    workflow_data_dir: Path,
    offline_workflow_build,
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

    out = build(project, platform=None, **offline_workflow_build)
    functions = out / "functions"
    assert {
        config.relative_to(functions).parent.as_posix()
        for config in functions.rglob(".vc-config.json")
    } == {"index.func", ".well-known/workflow/v1/flow.func"}
    flow = functions / ".well-known/workflow/v1/flow.func/.vc-config.json"
    assert json.loads(flow.read_text())["experimentalTriggers"] == [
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
