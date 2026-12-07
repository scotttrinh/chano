from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import types
from collections.abc import Awaitable, Callable, Iterable
from inspect import isawaitable
from pathlib import Path
from textwrap import dedent
from typing import Any

import httpx
import pytest

from chano import Chano

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = REPO_ROOT / "examples" / "hello"
FULLSTACK = REPO_ROOT / "examples" / "fullstack"
AUTH = {"Authorization": "Bearer secret"}
HOST_PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"

PREFIXED_FILES = {
    "pyproject.toml": """
        [project]
        name = "prefixed"
        version = "0"

        [tool.chano]
        base_path = "/api/"
    """,
    "app/route.py": """
        def GET():
            return {"route": "root"}
    """,
    "app/users/route.py": """
        def GET():
            return {"route": "users"}
    """,
    "app/users/id_/route.py": """
        from chano import Request

        def GET(id: int, request: Request):
            return {"id": id, "path": request.path}
    """,
    "public/hello.txt": "prefixed static\n",
}

INVOKE = """
import importlib, json, sys
from pathlib import Path
handler = json.loads(Path('.vc-config.json').read_text())['handler']
module, name = handler.rsplit('.', 1)
vc_handler = getattr(importlib.import_module(module), name)
event = {"body": sys.stdin.read()}
print(json.dumps(vc_handler(event, None)))
"""


def make_client(app: Any, root_path: str = "") -> Callable[..., httpx.Response]:
    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=app, root_path=root_path)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as http:
                return await http.request(method, url, **kwargs)

        return asyncio.run(send())

    return request


def project(tmp_path: Path, files: dict[str, str]) -> Path:
    """Create a fixture project from paths and dedented text-file contents."""
    return write_project(
        tmp_path,
        {name: dedent(content).removeprefix("\n") for name, content in files.items()},
    )


def write_project(project: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return project


def make_dist(
    name: str,
    module: str,
    *,
    requires: list[str] | None = None,
    extra_files: dict[str, str] | None = None,
    top_level: str | None = None,
) -> dict[str, str]:
    """Files for a fake installed distribution: a package, `METADATA` and
    `RECORD`, ready for `write_project` into a store."""
    dist_info = f"{name.replace('-', '_')}-1.0.dist-info"
    meta_lines = ["Metadata-Version: 2.1", f"Name: {name}", "Version: 1.0"]
    for req in requires or ():
        meta_lines.append(f"Requires-Dist: {req}")
    files: dict[str, str] = {
        f"{module}/__init__.py": f"NAME = {name!r}\n",
        **(extra_files or {}),
    }
    record_lines = [f"{path},," for path in sorted(files)]
    record_lines.append(f"{dist_info}/METADATA,,")
    record_lines.append(f"{dist_info}/RECORD,,")
    files[f"{dist_info}/METADATA"] = "\n".join(meta_lines) + "\n"
    if top_level is not None:
        files[f"{dist_info}/top_level.txt"] = top_level
        record_lines.append(f"{dist_info}/top_level.txt,,")
    files[f"{dist_info}/RECORD"] = "\n".join(record_lines) + "\n"
    return files


def simulate_missing_packages(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Make ``import name`` raise ``ImportError`` for the rest of the test, as
    if the package were not installed (for example ``"vercel.queue"``)."""
    for name in names:
        monkeypatch.setitem(sys.modules, name, None)


def stub_importable_module(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make ``import name`` succeed with an empty module for the rest of the
    test, standing in for a third-party dependency that a project file imports
    and the fake dependency store provides."""
    monkeypatch.setitem(sys.modules, name, types.ModuleType(name))


def invoke(
    output: Path,
    function: str,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: str | None = None,
) -> Any:
    """Invoke a built function the way Vercel does, using only vendored deps."""
    result = subprocess.run(
        [sys.executable, "-ES", "-c", INVOKE],
        input=json.dumps(
            {"method": method, "path": path, "headers": headers or {}, "body": body}
        ),
        cwd=output / "functions" / f"{function}.func",
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def http_scope(
    method: str,
    path: str,
    *,
    root_path: str = "",
    headers: Iterable[tuple[bytes, bytes]] = (),
    query_string: bytes = b"",
) -> dict:
    return {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": root_path,
        "headers": list(headers),
        "query_string": query_string,
    }


def asgi(app: Any) -> ASGIDriver:
    return ASGIDriver(app)


class ASGIDriver:
    """Drive a raw ASGI request without URL normalization or stream buffering."""

    def __init__(self, app: Any):
        self.app = app

    async def request_async(
        self,
        method: str,
        path: str,
        *,
        root_path: str = "",
        headers: Iterable[tuple[bytes, bytes]] = (),
        query_string: bytes = b"",
        body: bytes = b"",
        receive: Callable[[], Awaitable[dict]] | None = None,
        on_send: Callable[[list[dict]], Awaitable[None] | None] | None = None,
    ) -> list[dict]:
        """Collect sent messages; call ``on_send(sent)`` after each one."""
        scope = http_scope(
            method,
            path,
            root_path=root_path,
            headers=headers,
            query_string=query_string,
        )
        sent: list[dict] = []
        uploaded = False

        async def receive_body():
            nonlocal uploaded
            if uploaded:
                await wait_for_disconnect()
            uploaded = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)
            if on_send is not None:
                result = on_send(sent)
                if isawaitable(result):
                    await result

        await self.app(scope, receive if receive is not None else receive_body, send)
        return sent

    def request(self, method: str, path: str, **kwargs: Any) -> list[dict]:
        async def run():
            return await asyncio.wait_for(
                self.request_async(method, path, **kwargs), timeout=5
            )

        return asyncio.run(run())

    def get(self, path: str, **kwargs: Any) -> list[dict]:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> list[dict]:
        return self.request("POST", path, **kwargs)


async def wait_for_disconnect():
    """A ``receive`` that never disconnects until the response is done."""
    await asyncio.Event().wait()


def body_messages(sent: list[dict]) -> list[dict]:
    return [m for m in sent if m["type"] == "http.response.body"]


def stream_app(response_factory: Any) -> Chano:
    app = Chano(docs=False)

    def handler():
        return response_factory()

    app.add_route("/s", handler, ["GET"])
    return app
