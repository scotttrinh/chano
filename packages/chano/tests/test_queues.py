"""Queue consumers: local dispatch, deployed delivery, and built triggers."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from chano import (
    RequestValidationError,
    create_app,
    invoke_queue,
)
from chano.build import build, emit_build, plan_build
from chano.queues import QueueNotFoundError, create_queue_app, discover_queues
from chano.status import ServiceUnavailable
from tests.helpers import (
    make_client,
    make_dist,
    simulate_missing_packages,
    stub_importable_module,
    write_project,
)


def test_deployed_queue_worker_retries_the_same_cloudevent(
    tmp_path, isolated_project_imports, worker_broker
):
    write_project(
        tmp_path,
        {
            "app/orders/queue.py": """from chano import Request
from chano.status import ServiceUnavailable

from chano import QueueConfig

queue = QueueConfig(topic='worker-orders')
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


@pytest.mark.parametrize(
    ("topic", "retry_source", "delay_source", "retry_seconds", "delay_seconds"),
    [
        pytest.param("orders-numeric-zero", "20", "0", 20, 0, id="numeric-zero-delay"),
        pytest.param(
            "orders-timedelta-zero",
            "timedelta(seconds=20)",
            "timedelta(0)",
            20,
            0,
            id="timedelta-zero-delay",
        ),
        pytest.param(
            "orders-numeric-day", "86400", "86400", 86_400, 86_400, id="numeric-one-day"
        ),
        pytest.param(
            "orders-timedelta-day",
            "timedelta(days=1)",
            "timedelta(days=1)",
            86_400,
            86_400,
            id="timedelta-one-day",
        ),
    ],
)
def test_built_trigger_matches_the_subscription_the_sdk_delivers_to(
    tmp_path: Path,
    isolated_project_imports: Any,
    monkeypatch: pytest.MonkeyPatch,
    offline_build,
    topic: str,
    retry_source: str,
    delay_source: str,
    retry_seconds: int,
    delay_seconds: int,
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
                "from datetime import timedelta\n"
                "import msgspec\n"
                "from chano import QueueConfig, Request, Response\n"
                "from chano.status import ServiceUnavailable\n"
                "queue = QueueConfig(\n"
                f"    topic={topic!r},\n"
                '    consumer="order_worker.v1",\n'
                f"    retry_after={retry_source},\n"
                f"    initial_delay={delay_source},\n"
                "    max_concurrency=4,\n"
                ")\n"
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

    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
            **make_dist("vercel-queue", "vercel/queue"),
        }
    )
    out = build(project, platform=None, **offline)
    config = json.loads(
        (out / "functions/_queues/orders.func/.vc-config.json").read_text()
    )
    [emitted_trigger] = config["experimentalTriggers"]
    assert emitted_trigger == {
        "type": "queue/v2beta",
        "topic": topic,
        "consumer": "order__worker_Dv1",
        "retryAfterSeconds": retry_seconds,
        "initialDelaySeconds": delay_seconds,
        "maxConcurrency": 4,
    }

    simulate_missing_packages(monkeypatch, "vercel_runtime.workers")
    app = create_queue_app(project / "app", "_queues/orders")
    subs = [s for s in vq.get_subscriptions() if s.topic == topic]
    assert len(subs) == 1
    assert subs[0].consumer_group == emitted_trigger["consumer"]
    assert subs[0].retry_after_seconds == emitted_trigger["retryAfterSeconds"]
    assert subs[0].initial_delay_seconds == emitted_trigger["initialDelaySeconds"]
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
        async with embedded_queue_service(manual_clock=True) as svc:
            svc.server.shift(delay_seconds)
            client = svc.get_async_client()
            msg_id = await client.send(topic, {"id": "ord-99"})
            mod = discover_queues(project / "app")[0].load()
            for _ in range(100):
                if mod.seen:
                    break
                await asyncio.sleep(0.02)
            return msg_id, list(mod.seen)

    msg_id, seen = asyncio.run(deliver())
    assert seen == [("ord-99", msg_id, "order__worker_Dv1", "1")]


def test_build_emits_a_queue_function_with_only_its_own_dependencies(
    tmp_path: Path,
    monkeypatch: Any,
    isolated_project_imports: Any,
    offline_build: Any,
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qbuild"\nversion = "0.1.0"\n',
            "app/route.py": 'def GET():\n    return {"ok": True}\n',
            "app/orders/queue.py": (
                "import queue_only_pkg\n"
                "from chano import QueueConfig\n"
                "queue = QueueConfig(\n"
                '    topic="orders",\n'
                '    consumer="fulfillment",\n'
                "    retry_after=30,\n"
                "    initial_delay=5,\n"
                "    max_concurrency=4,\n"
                "    max_duration=120,\n"
                "    memory=1024,\n"
                '    regions=["iad1"],\n'
                '    include=["extra-queue-pkg"],\n'
                ")\n"
                "def CONSUME(payload: dict):\n"
                "    return queue_only_pkg.VALUE\n"
            ),
        },
    )

    stub_importable_module(monkeypatch, "queue_only_pkg")
    offline = offline_build(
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

    out = build(project, platform=None, **offline)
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
                        "from chano import QueueConfig\n"
                        f'queue = QueueConfig(topic="jobs", consumer={group!r})\n'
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


def test_consumer_receives_validated_payload_with_delivery_headers(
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
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders")\n'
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
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="sync-events")\n'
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
    assert importlib.import_module("app.orders.queue").after_events == ["123"]

    sync_result = asyncio.run(
        invoke_queue(project / "app", "sync-events", {"a": 2, "b": 3})
    )
    assert sync_result == {"total": 5}

    with pytest.raises(RequestValidationError) as exc_info:
        asyncio.run(app.dispatch_queue("orders", {"order_id": "123", "amount": -5}))
    assert exc_info.value.errors[0]["loc"] == ["body", "amount"]


def test_one_consumer_of_a_shared_topic_can_be_triggered_locally_or_deployed(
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
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders", consumer="billing")\n'
                "def CONSUME(payload: dict):\n"
                '    if payload.get("boom"):\n'
                '        raise RuntimeError("retry me")\n'
                '    return {"billed": payload["id"]}\n'
            ),
            "app/analytics/queue.py": (
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders", consumer="analytics")\n'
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
    simulate_missing_packages(monkeypatch, "vercel.queue")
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


def test_wildcard_topic_delivers_to_every_matching_consumer_by_exact_name(
    tmp_path: Path, isolated_project_imports: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qwild"\nversion = "0.1.0"\n',
            "app/wild/queue.py": (
                "from chano import Request\n"
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders-*", consumer="order.worker")\n'
                "def CONSUME(payload: dict, request: Request):\n"
                "    return {\n"
                '        "which": "dot",\n'
                '        "topic": request.headers["ce-vqsqueuename"],\n'
                '        "id": payload["id"],\n'
                "    }\n"
            ),
            "app/escaped/queue.py": (
                "from chano import Request\n"
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders-*", consumer="order_Dworker")\n'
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
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders", consumer=" default ")\n'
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
            "app/a/queue.py": (
                'from chano import QueueConfig\nqueue = QueueConfig(topic="orders")\n'
                "def CONSUME():\n    return 1\n"
            ),
            "app/b/queue.py": (
                'from chano import QueueConfig\nqueue = QueueConfig(topic="orders")\n'
                "def CONSUME():\n    return 2\n"
            ),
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
            "app/wild/queue.py": (
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders-*")\ndef CONSUME(): pass\n'
            ),
            "app/other/queue.py": (
                "from chano import QueueConfig\n"
                f"queue = QueueConfig(topic={other_topic!r})\ndef CONSUME(): pass\n"
            ),
        },
    )
    with pytest.raises(ValueError, match="overlapping queue topics"):
        plan_build(tmp_path)


def test_queue_build_fails_when_vercel_queue_missing_from_store(
    tmp_path: Path, isolated_project_imports: Any, offline_build: Any
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "qmissing"\nversion = "0.1.0"\n',
            "app/orders/queue.py": (
                "from chano import QueueConfig\n"
                'queue = QueueConfig(topic="orders")\n'
                'def CONSUME(payload: dict):\n    return {"ok": payload}\n'
            ),
        },
    )

    offline = offline_build(
        {
            **make_dist("chano", "chano"),
            **make_dist("vercel-runtime", "vercel_runtime"),
        }
    )

    plan = plan_build(project, python="3.12", platform=None, **offline)
    with pytest.raises(RuntimeError, match="requires 'vercel-queue'"):
        emit_build(plan)


@pytest.mark.parametrize(
    ("declaration", "field"),
    [
        ('topic="bad topic!"', "topic"),
        ('topic="t", consumer=""', "consumer"),
        ('topic="t", retry_after=0', "retry_after"),
        ('topic="t", retry_after=86401', "retry_after"),
        ('topic="t", retry_after=True', "retry_after"),
        (
            'topic="t", retry_after=timedelta(milliseconds=1500)',
            "retry_after",
        ),
        ('topic="t", initial_delay=-1', "initial_delay"),
        ('topic="t", initial_delay=86401', "initial_delay"),
        ('topic="t", max_concurrency=0', "max_concurrency"),
    ],
)
def test_build_rejects_invalid_queue_trigger(
    tmp_path, isolated_project_imports, declaration, field
):
    write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/job/queue.py": (
                "from datetime import timedelta\nfrom chano import QueueConfig\n"
                f"queue = QueueConfig({declaration})\ndef CONSUME(): pass\n"
            ),
        },
    )
    with pytest.raises(ValueError, match=f"invalid `{field}`"):
        plan_build(tmp_path)
