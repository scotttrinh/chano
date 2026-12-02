from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import msgspec

from chano._primitives import handle_noop_lifespan
from chano._pydantic import enc_hook as _pydantic_enc_hook
from chano.build import DEFAULT_PLATFORM, DEFAULT_PYTHON, build
from chano.config import PYPROJECT, ChanoConfig, load_config, project_base_path
from chano.queues import invoke_queue, load_all_queues
from chano.requests import Receive, Scope, Send
from chano.responses import Response
from chano.routing import discover_routes
from chano.schedules import invoke_schedule, load_all_schedules


def dev_app():
    """App factory for ``chano dev``; uvicorn re-imports it on reload."""
    from chano import create_app

    try:
        return create_app("app", public_dir="public")
    except Exception:
        logging.getLogger("uvicorn.error").exception("Could not load the Chano app")
        return _dev_load_error


async def _dev_load_error(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] == "lifespan":
        await handle_noop_lifespan(receive, send)
    elif scope["type"] == "http":
        response = Response(
            "Could not load the Chano app. Check the development server log.\n",
            status_code=500,
            media_type="text/plain",
            headers={"Cache-Control": "no-store"},
        )
        await response(receive, send, include_body=scope["method"] != "HEAD")


def _print_result(result: object) -> None:
    if result is None:
        return
    if isinstance(result, Response):
        if result.body:
            print(result.body.decode("utf-8", errors="replace"))
        return
    try:
        encoded = msgspec.json.encode(result, enc_hook=_pydantic_enc_hook).decode()
    except TypeError:
        print(result)
    else:
        print(json.dumps(json.loads(encoded), indent=2, sort_keys=True))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chano")
    commands = parser.add_subparsers(dest="command", required=True)

    dev = commands.add_parser("dev", help="run the app locally with reload")
    dev.add_argument("--host", default="127.0.0.1")
    dev.add_argument("--port", type=int, default=8000)

    build_cmd = commands.add_parser("build", help="emit .vercel/output")
    build_cmd.add_argument("--python", default=DEFAULT_PYTHON)
    build_cmd.add_argument(
        "--platform",
        default=DEFAULT_PLATFORM,
        help="uv --python-platform for vendored dependencies; "
        "'native' targets this machine",
    )
    build_cmd.add_argument(
        "--output",
        default=None,
        help="output directory (default: .vercel/output)",
    )
    build_cmd.add_argument(
        "--explain",
        default=None,
        metavar="FUNCTION",
        help="explain dependencies by function name or route directory under app/",
    )

    routes_cmd = commands.add_parser(
        "routes", help="list discovered HTTP routes in match order"
    )
    routes_cmd.add_argument(
        "--app",
        "--app-dir",
        dest="app",
        default="app",
        help="path to app directory",
    )

    queue_cmd = commands.add_parser("queue", help="inspect or invoke local queues")
    queue_sub = queue_cmd.add_subparsers(dest="queue_command", required=True)

    queue_list = queue_sub.add_parser("list", help="list discovered queue consumers")
    queue_list.add_argument("--app", default="app", help="path to app directory")

    queue_send = queue_sub.add_parser(
        "send", help="deliver a JSON payload to a local queue consumer"
    )
    queue_send.add_argument("topic", help="queue topic name")
    queue_send.add_argument(
        "payload",
        nargs="?",
        default="{}",
        help="JSON payload string, or '-' to read from stdin (default: '{}')",
    )
    queue_send.add_argument(
        "--consumer",
        default=None,
        help="target a specific consumer group",
    )
    queue_send.add_argument("--app", default="app", help="path to app directory")

    schedule_cmd = commands.add_parser(
        "schedule", help="inspect or run local schedules"
    )
    schedule_sub = schedule_cmd.add_subparsers(dest="schedule_command", required=True)

    schedule_list = schedule_sub.add_parser("list", help="list discovered schedules")
    schedule_list.add_argument("--app", default="app", help="path to app directory")

    schedule_run = schedule_sub.add_parser("run", help="run a local schedule job")
    schedule_run.add_argument(
        "target", help="schedule name, logical path, or function path (e.g. cleanup)"
    )
    schedule_run.add_argument("--app", default="app", help="path to app directory")

    return parser


def _spawn_watcher(command: str, cwd: Path) -> subprocess.Popen[bytes]:
    if os.name != "nt":
        return subprocess.Popen(
            command,
            shell=True,
            cwd=cwd,
            start_new_session=True,
        )
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(
        command,
        shell=True,
        cwd=cwd,
        creationflags=creationflags,
    )


def _stop_watcher(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                return
            proc.wait()
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _cmd_dev(args: argparse.Namespace) -> None:
    try:
        import uvicorn
    except ModuleNotFoundError as exc:
        if exc.name != "uvicorn":
            raise
        raise SystemExit("chano dev requires uvicorn; install chano[dev]") from None

    project_dir = Path.cwd()
    pyproject = project_dir / PYPROJECT
    config = load_config(pyproject) if pyproject.is_file() else ChanoConfig()

    sys.path.insert(0, str(project_dir))
    if find_spec("watchfiles") is None:
        raise SystemExit("chano dev requires watchfiles; install chano[dev]")
    watchers: list[subprocess.Popen[bytes]] = []
    try:
        for asset in config.assets:
            if asset.dev is not None:
                watchers.append(_spawn_watcher(asset.dev, project_dir))
        uvicorn.run(
            "chano.cli:dev_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=[str(project_dir)],
            # A newly populated app directory may emit only a directory event.
            reload_includes=["app", "*.py", PYPROJECT],
            # Start watching before the first request; watchfiles debounces edits.
            reload_delay=0,
        )
    finally:
        for proc in watchers:
            _stop_watcher(proc)


def _cmd_build(args: argparse.Namespace) -> None:
    platform = None if args.platform == "native" else args.platform
    output = build(
        ".",
        python=args.python,
        platform=platform,
        output=args.output,
        explain=args.explain,
    )
    print(f"Build output written to {os.path.relpath(output)}")
    print("Deploy with: vercel deploy --prebuilt")


def _cmd_routes(args: argparse.Namespace) -> None:
    routes = discover_routes(args.app, base_path=project_base_path(args.app))
    if not routes:
        print("(no routes)")
        return
    for route in routes:
        rel_file = route.file.relative_to(route.segments[0].parent).as_posix()
        print(f"{route.url_path}\t{route.function}\t{rel_file}")


def _cmd_queue(args: argparse.Namespace) -> None:
    if args.queue_command == "list":
        queues = load_all_queues(args.app)
        if not queues:
            print("(no queue consumers)")
            return
        for item in queues:
            print(
                f"{item.trigger.topic}\tconsumer={item.trigger.consumer}\t"
                f"function={item.spec.function}"
            )
    elif args.queue_command == "send":
        raw_payload = sys.stdin.read() if args.payload == "-" else args.payload
        result = asyncio.run(
            invoke_queue(
                args.app,
                args.topic,
                raw_payload.encode(),
                consumer=args.consumer,
            )
        )
        _print_result(result)


def _cmd_schedule(args: argparse.Namespace) -> None:
    if args.schedule_command == "list":
        jobs = load_all_schedules(args.app)
        if not jobs:
            print("(no schedules)")
            return
        for job in jobs:
            tz = f"\ttimezone={job.trigger.timezone}" if job.trigger.timezone else ""
            print(f"{job.schedule_name}\t{job.trigger.schedule}{tz}")
    elif args.schedule_command == "run":
        result = asyncio.run(invoke_schedule(args.app, args.target))
        _print_result(result)


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    handlers = {
        "dev": _cmd_dev,
        "build": _cmd_build,
        "routes": _cmd_routes,
        "queue": _cmd_queue,
        "schedule": _cmd_schedule,
    }
    handlers[args.command](args)


if __name__ == "__main__":
    main()
