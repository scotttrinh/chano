from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import timedelta
from importlib import metadata
from pathlib import Path
from socket import socket
from typing import TYPE_CHECKING

import msgspec

if TYPE_CHECKING:
    from watchfiles import Change

from chano._asgi import handle_noop_lifespan
from chano._errors import ProjectNotFoundError, UserError
from chano._pydantic import enc_hook as _pydantic_enc_hook
from chano._report import summarize_payload
from chano.build import DEFAULT_PLATFORM, DEFAULT_PYTHON, emit_build, plan_build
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
    parser = argparse.ArgumentParser(
        prog="chano",
        description=(
            "Develop a Chano project locally and build it for Vercel. "
            "Run from the project root, beside pyproject.toml."
        ),
        epilog="Set CHANO_DEBUG=1 to show a traceback with every error.",
    )
    parser.add_argument(
        "--version", action="version", version=f"chano {metadata.version('chano')}"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    dev = commands.add_parser(
        "dev",
        help="run the app locally with reload",
        description="Serve ./app and ./public locally, reloading on change.",
    )
    dev.add_argument(
        "--host", default="127.0.0.1", help="address to bind (default: %(default)s)"
    )
    dev.add_argument(
        "--port",
        type=int,
        default=8000,
        help="port to bind; 0 picks a free port (default: %(default)s)",
    )

    build_cmd = commands.add_parser(
        "build",
        help="emit .vercel/output",
        description="Build the project in the current directory for Vercel.",
    )
    build_cmd.add_argument(
        "--app",
        "--app-dir",
        dest="app",
        help="app directory (default: app)",
    )
    build_cmd.add_argument(
        "--public",
        "--public-dir",
        dest="public",
        help="public asset directory (default: public, if present)",
    )
    build_cmd.add_argument(
        "--python",
        default=DEFAULT_PYTHON,
        metavar="VERSION",
        help="target Python as MAJOR.MINOR[.PATCH]; selects the function "
        "runtime and dependency wheels (default: %(default)s)",
    )
    build_cmd.add_argument(
        "--platform",
        default=DEFAULT_PLATFORM,
        help="uv --python-platform for vendored dependencies; "
        "'native' targets this machine (default: %(default)s)",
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
        help="explain dependencies by function name or app-relative route directory",
    )
    build_cmd.add_argument(
        "--files",
        action="store_true",
        help="list all project files and their deciding rules",
    )
    build_cmd.add_argument(
        "--json",
        action="store_true",
        help="write the project file listing and summary as JSON",
    )

    routes_cmd = commands.add_parser(
        "routes", help="list discovered HTTP routes in match order"
    )
    routes_cmd.add_argument(
        "--app",
        "--app-dir",
        dest="app",
        default="app",
        help="path to app directory (default: %(default)s)",
    )

    queue_cmd = commands.add_parser(
        "queue",
        help="inspect or invoke local queues",
        description="Inspect or invoke local QueueConfig consumers.",
    )
    queue_sub = queue_cmd.add_subparsers(dest="queue_command", required=True)

    queue_list = queue_sub.add_parser("list", help="list discovered queue consumers")
    queue_list.add_argument(
        "--app", default="app", help="path to app directory (default: %(default)s)"
    )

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
        help="target a specific consumer group (default: every match)",
    )
    queue_send.add_argument(
        "--app", default="app", help="path to app directory (default: %(default)s)"
    )

    schedule_cmd = commands.add_parser(
        "schedule",
        help="inspect or run local schedules",
        description="Inspect or run local ScheduleConfig jobs.",
    )
    schedule_sub = schedule_cmd.add_subparsers(dest="schedule_command", required=True)

    schedule_list = schedule_sub.add_parser("list", help="list discovered schedules")
    schedule_list.add_argument(
        "--app", default="app", help="path to app directory (default: %(default)s)"
    )

    schedule_run = schedule_sub.add_parser("run", help="run a local schedule job")
    schedule_run.add_argument(
        "target", help="schedule name, logical path, or function path (e.g. cleanup)"
    )
    schedule_run.add_argument(
        "--app", default="app", help="path to app directory (default: %(default)s)"
    )

    return parser


_WATCHER_GRACE = timedelta(seconds=5)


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
            proc.wait(timeout=_WATCHER_GRACE.total_seconds())
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                return
            proc.wait()
        return
    proc.terminate()
    try:
        proc.wait(timeout=_WATCHER_GRACE.total_seconds())
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _make_dev_watch_filter(project_dir: Path) -> Callable[[Change, str], bool]:
    from watchfiles import Change, DefaultFilter

    root = project_dir.resolve()
    app_dir = (root / "app").resolve(strict=False)
    pyproject = root / PYPROJECT
    base_filter = DefaultFilter(
        ignore_dirs=(*DefaultFilter.ignore_dirs, ".vercel", ".ruff_cache")
    )

    def should_reload(change: Change, raw_path: str) -> bool:
        path = Path(raw_path).resolve(strict=False)
        try:
            rel = path.relative_to(root)
        except ValueError:
            return False
        if rel != Path(PYPROJECT) and any(part.startswith(".") for part in rel.parts):
            return False
        if not base_filter(change, str(rel)):
            return False
        if path == pyproject or path.suffix == ".py":
            return True
        if path == app_dir or app_dir in path.parents:
            # On Linux inotify, creating a subdirectory and route.py inside it
            # may emit only the directory event before the sub-watch attaches.
            return path.is_dir() or change == Change.deleted
        return False

    return should_reload


def _cmd_dev(args: argparse.Namespace) -> None:
    try:
        import uvicorn  # noqa: F401
        from uvicorn.config import Config
        from uvicorn.server import Server
        from uvicorn.supervisors.watchfilesreload import WatchFilesReload
    except ModuleNotFoundError as exc:
        if exc.name != "uvicorn":
            raise
        raise UserError(
            "chano dev requires uvicorn", hint="install chano[dev]"
        ) from None

    try:
        from watchfiles import watch
    except ModuleNotFoundError as exc:
        if exc.name != "watchfiles":
            raise
        raise UserError(
            "chano dev requires watchfiles", hint="install chano[dev]"
        ) from None

    project_dir = Path.cwd()
    pyproject = project_dir / PYPROJECT
    config = load_config(pyproject) if pyproject.is_file() else ChanoConfig()

    sys.path.insert(0, str(project_dir))
    watch_filter = _make_dev_watch_filter(project_dir)

    class _DevReload(WatchFilesReload):
        def __init__(
            self,
            reload_config: Config,
            target: Callable[[list[socket] | None], None],
            sockets: list[socket],
        ) -> None:
            super().__init__(reload_config, target, sockets)
            self.watcher = watch(
                *self.reload_dirs,
                watch_filter=watch_filter,
                stop_event=self.should_exit,
                yield_on_timeout=True,
                ignore_permission_denied=True,
            )

        def should_restart(self) -> list[Path] | None:
            self.pause()
            changes = next(self.watcher)
            if changes:
                return sorted({Path(path) for _, path in changes})
            return None

    watchers: list[subprocess.Popen[bytes]] = []
    try:
        for asset in config.assets:
            if asset.dev is not None:
                watchers.append(_spawn_watcher(asset.dev, project_dir))
        uvicorn_config = Config(
            "chano.cli:dev_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=[str(project_dir)],
            # Start watching before the first request; watchfiles debounces edits.
            reload_delay=0,
        )
        server = Server(config=uvicorn_config)
        sock = uvicorn_config.bind_socket()
        with contextlib.suppress(KeyboardInterrupt):
            _DevReload(uvicorn_config, target=server.run, sockets=[sock]).run()
    finally:
        for proc in watchers:
            _stop_watcher(proc)


def _cmd_build(args: argparse.Namespace) -> None:
    platform = None if args.platform == "native" else args.platform
    with (
        contextlib.redirect_stdout(sys.stderr)
        if args.json
        else contextlib.nullcontext()
    ):
        plan = plan_build(
            ".",
            app_dir=args.app,
            public_dir=args.public,
            python=args.python,
            platform=platform,
            output=args.output,
            asset_stdout=2 if args.json else None,
        )
        output = emit_build(
            plan, explain=args.explain, files=args.files and not args.json
        )
    if args.json:
        print(
            json.dumps(
                {
                    "output": os.path.relpath(output),
                    "summary": asdict(summarize_payload(plan.payload)),
                    "files": [asdict(file) for file in plan.payload],
                }
            )
        )
        return
    print(f"Build output written to {os.path.relpath(output)}")
    print("Deploy with: vercel deploy --prebuilt")


def _require_app_dir(app: str) -> None:
    if not Path(app).is_dir():
        raise ProjectNotFoundError(
            f"app directory not found: {app}",
            hint="run chano from the project root, or pass --app PATH",
        )


def _cmd_routes(args: argparse.Namespace) -> None:
    _require_app_dir(args.app)
    routes = discover_routes(args.app, base_path=project_base_path(args.app))
    if not routes:
        print("(no routes)")
        return
    for route in routes:
        rel_file = route.file.relative_to(route.segments[0].parent).as_posix()
        print(f"{route.url_path}\t{route.function}\t{rel_file}")


def _cmd_queue(args: argparse.Namespace) -> None:
    _require_app_dir(args.app)
    if args.queue_command == "list":
        queues = load_all_queues(args.app)
        if not queues:
            print("(no queue consumers)")
            return
        for item in queues:
            print(
                f"{item.config.topic}\tconsumer={item.consumer}\t"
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
    _require_app_dir(args.app)
    if args.schedule_command == "list":
        jobs = load_all_schedules(args.app)
        if not jobs:
            print("(no schedules)")
            return
        for job in jobs:
            tz = f"\ttimezone={job.config.timezone}" if job.config.timezone else ""
            print(f"{job.schedule_name}\t{job.config.cron}{tz}")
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
    try:
        handlers[args.command](args)
    except UserError as exc:
        # Anything else is a bug in Chano or in project code, and keeps its
        # traceback.
        if os.environ.get("CHANO_DEBUG"):
            raise
        print(f"chano: error: {exc}", file=sys.stderr)
        if exc.hint:
            print(f"hint: {exc.hint}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
