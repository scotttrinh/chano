from __future__ import annotations

import asyncio
import concurrent.futures
import re
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

from chano._errors import BuildFailedError
from chano._manifest import SNAPSHOT_DIR, SnapshotFunction, SnapshotPage
from chano.app import ASGIApp, Chano
from chano.build.artifacts import StaticFile, static_prefix
from chano.build.entrypoints import base_vc_config
from chano.build.spec import FunctionSpec
from chano.requests import Message
from chano.routing import Route


def invoke_asgi_get(
    app: ASGIApp, path: str, *, accept: str | None = None
) -> tuple[int, dict[str, str], bytes]:
    """Invoke an ASGI app with a synthetic ``GET`` request at build time."""

    async def _call() -> tuple[int, dict[str, str], bytes]:
        request_headers: list[tuple[bytes, bytes]] = []
        if accept is not None:
            request_headers.append((b"accept", accept.encode("latin-1")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": b"",
            "root_path": "",
            "headers": request_headers,
            "server": ("localhost", 80),
        }
        status = 500
        headers: dict[str, str] = {}
        body_parts: list[bytes] = []

        received_request = False

        async def receive() -> Message:
            nonlocal received_request
            if received_request:
                await asyncio.Future()  # the synthetic client stays connected
            received_request = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal status
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                raw_status = message.get("status", 500)
                if isinstance(raw_status, int):
                    status = raw_status
                raw_headers = message.get("headers", ())
                if isinstance(raw_headers, Sequence):
                    for pair in raw_headers:
                        if isinstance(pair, (tuple, list)) and len(pair) == 2:
                            k, v = pair
                            if isinstance(k, bytes) and isinstance(v, bytes):
                                headers[k.decode("latin-1").lower()] = v.decode(
                                    "latin-1"
                                )
            elif msg_type == "http.response.body":
                chunk = message.get("body", b"")
                if isinstance(chunk, (bytes, bytearray)) and chunk:
                    body_parts.append(bytes(chunk))

        await app(scope, receive, send)
        return status, headers, b"".join(body_parts)

    def _run() -> tuple[int, dict[str, str], bytes]:
        return asyncio.run(_call())

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _run()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_run).result()


_PRERENDER_EXTENSIONS: dict[str, str] = {
    "text/html": ".html",
    "application/json": ".json",
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/pdf": ".pdf",
    "application/wasm": ".wasm",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/svg+xml": ".svg",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}


def _prerender_extension(content_type: str) -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    return _PRERENDER_EXTENSIONS.get(media_type, "")


def _prerender_static_path(url_path: str, base_path: str, ext: str) -> str:
    if url_path == "/":
        rel = "index"
    elif base_path and url_path == base_path:
        rel = f"{static_prefix(base_path)}index"
    else:
        rel = url_path.lstrip("/")
    if ext and rel.lower().endswith(ext):
        return rel
    return f"{rel}{ext}"


def _prerender_route(
    app: Chano,
    route: Route,
    base_path: str,
    *,
    has_function: bool = False,
    media_type: str | None = None,
) -> tuple[StaticFile, dict[str, object] | None, str]:
    status, headers, body = invoke_asgi_get(app, route.url_path, accept=media_type)
    if status != 200:
        raise BuildFailedError(
            f"prerender of {route.url_path} ({route.file}) returned status {status}"
        )
    ext = _prerender_extension(headers.get("content-type", ""))
    static_path = _prerender_static_path(route.url_path, base_path, ext)
    static_file = StaticFile(static_path, body)
    needs_rewrite = f"/{static_path}" != route.url_path and (
        has_function or not (route.url_path == "/" and static_path == "index.html")
    )
    if needs_rewrite:
        rewrite: dict[str, object] | None = {
            "src": f"^{re.escape(route.url_path)}$",
            "dest": f"/{static_path}",
            "methods": ["GET", "HEAD"],
        }
    else:
        rewrite = None
    return static_file, rewrite, headers.get("content-type", "")


def negotiated_prerender_rules(
    path: str, static_path: str, media_type: str, fallback: str
) -> tuple[dict[str, object], ...]:
    match = {"src": f"^{re.escape(path)}$", "methods": ["GET", "HEAD"]}
    static = {**match, "dest": f"/{static_path}", "headers": {"Vary": "Accept"}}
    accept = {"type": "header", "key": "accept"}
    # Only whole, unambiguous values take the edge fast path. In particular
    # a wildcard in a list cannot override a more specific q=0 exclusion.
    simple = {"inc": ["*/*", media_type]}
    return (
        {**static, "missing": [accept]},
        {**static, "has": [{**accept, "value": simple}]},
        {**match, "dest": f"/{fallback}"},
    )


@dataclass(frozen=True)
class PrerenderTarget:
    route: Route
    has_function: bool
    media_type: str | None


@dataclass(frozen=True)
class RenderedRoute:
    target: PrerenderTarget
    file: StaticFile
    rewrite: dict[str, object] | None
    content_type: str


@dataclass(frozen=True)
class PrerenderResult:
    rendered: tuple[RenderedRoute, ...]

    @property
    def needs_snapshot(self) -> bool:
        return any(page.target.media_type is not None for page in self.rendered)

    @property
    def static_files(self) -> tuple[StaticFile, ...]:
        return tuple(page.file for page in self.rendered)

    def rewrites(self, snapshot_name: str | None) -> tuple[dict[str, object], ...]:
        direct = tuple(
            page.rewrite
            for page in self.rendered
            if page.target.media_type is None and page.rewrite is not None
        )
        if snapshot_name is None:
            return direct
        return (
            *direct,
            *(
                rule
                for page in self.rendered
                if page.target.media_type is not None
                for rule in negotiated_prerender_rules(
                    page.target.route.url_path,
                    page.file.path,
                    page.target.media_type,
                    snapshot_name,
                )
            ),
        )


def run_prerenders(
    app: Chano, prerenders: Sequence[PrerenderTarget], base_path: str
) -> PrerenderResult:
    rendered: list[RenderedRoute] = []
    for target in prerenders:
        file, rewrite, content_type = _prerender_route(
            app,
            target.route,
            base_path,
            has_function=target.has_function,
            media_type=target.media_type,
        )
        rendered.append(RenderedRoute(target, file, rewrite, content_type))
    return PrerenderResult(tuple(rendered))


def plan_snapshot(name: str, result: PrerenderResult, python: str) -> FunctionSpec:
    pages: dict[str, SnapshotPage] = {}
    bodies: list[tuple[str, bytes]] = []
    for page in result.rendered:
        if page.target.media_type is not None:
            body_file = f"{SNAPSHOT_DIR}/{len(bodies)}.body"
            bodies.append((body_file, page.file.data))
            pages[page.target.route.url_path] = SnapshotPage(
                page.target.media_type, page.content_type, body_file
            )
    return FunctionSpec(
        name=name,
        manifest=SnapshotFunction(pages),
        vc_config=base_vc_config(python),
        extra_files=tuple(bodies),
    )
