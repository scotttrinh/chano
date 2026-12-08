from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from chano._errors import BuildFailedError, ProjectNotFoundError
from chano._recovery import _NOT_FOUND_JSON_FIRST
from chano.app import Chano
from chano.build.artifacts import StaticFile, dump_json, static_prefix
from chano.build.layout import ProjectLayout, validate_output_dir
from chano.build.prerender import invoke_asgi_get
from chano.config import ChanoConfig
from chano.openapi import swagger_html
from chano.requests import Receive, Request, Scope, Send
from chano.responses import _hash_bytes


def _probe_not_found(app: Chano, accept: str) -> tuple[str, bytes, bool]:
    from_recover = False

    async def render(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal from_recover
        request = Request(scope, receive)
        request.base_path = app.base_path
        response, from_recover = await app._render_not_found(request)
        await response(request._response_receive, send)

    label = f"root not-found rendering (Accept: {accept})"
    try:
        status, headers, body = invoke_asgi_get(
            render, f"{app.base_path}/404", accept=accept
        )
    except Exception as exc:
        raise BuildFailedError(f"{label} failed: {exc}") from exc
    if status != 404:
        raise BuildFailedError(f"{label} returned status {status}; expected 404")
    media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    return media_type, body, from_recover


# @lat: [[build#Not-found pages]]
def plan_not_found(app: Chano, base_path: str) -> tuple[StaticFile, ...]:
    html_media, html_body, html_recovered = _probe_not_found(app, "text/html")
    json_media, json_body, json_recovered = _probe_not_found(app, "application/json")
    if not (html_recovered or json_recovered):
        return ()
    prefix = static_prefix(base_path)
    files: list[StaticFile] = []
    if json_media == "application/json" or json_media.endswith("+json"):
        files.append(StaticFile(f"{prefix}404.json", json_body))
    if html_recovered and html_media == "text/html":
        files.append(StaticFile(f"{prefix}404.html", html_body))
    return tuple(files)


def not_found_routes(
    files: Sequence[StaticFile], base_path: str
) -> tuple[dict[str, object], ...]:
    if not files:
        return ()
    scope = f"^{re.escape(base_path)}(?:/.*)?$" if base_path else "/.*"
    rules: list[dict[str, object]] = [{"handle": "error"}]
    for file in files:
        rule: dict[str, object] = {"src": scope, "status": 404, "dest": f"/{file.path}"}
        if len(files) == 2:
            rule["headers"] = {"Vary": "Accept"}
            if file.path.endswith(".json"):
                rule["has"] = [
                    {
                        "type": "header",
                        "key": "accept",
                        "value": {"re": _NOT_FOUND_JSON_FIRST},
                    }
                ]
        rules.append(rule)
    return tuple(rules)


def iter_public_files(public_dir: Path) -> Iterator[tuple[str, Path]]:
    """Yield ``(rel_posix, path)`` for non-directory entries under ``public_dir``,
    following symlinks while guarding against directory cycles."""
    ancestors: set[tuple[int, int]] = set()

    def walk(directory: Path) -> Iterator[tuple[str, Path]]:
        try:
            st = os.stat(directory)
        except OSError:
            return
        dir_key = (st.st_dev, st.st_ino)
        if dir_key in ancestors:
            return
        ancestors.add(dir_key)
        try:
            try:
                with os.scandir(directory) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                entry_path = directory / entry.name
                try:
                    is_dir = entry.is_dir(follow_symlinks=True)
                except OSError:
                    continue
                if is_dir:
                    yield from walk(entry_path)
                else:
                    yield entry_path.relative_to(public_dir).as_posix(), entry_path
        finally:
            ancestors.remove(dir_key)

    yield from walk(public_dir)


def _build_asset_manifest(public_dir: Path | None) -> tuple[tuple[str, str], ...]:
    """Compute sorted ``(rel_posix, hash)`` pairs for all files under ``public_dir``."""
    if public_dir is None or not public_dir.is_dir():
        return ()
    entries: list[tuple[str, str]] = []
    for rel, entry_path in iter_public_files(public_dir):
        try:
            if not entry_path.is_file():
                continue
            digest = _hash_bytes(entry_path.read_bytes())
        except OSError:
            continue
        entries.append((rel, digest))
    entries.sort(key=lambda item: item[0])
    return tuple(entries)


def plan_static(
    app: Chano,
    base_path: str,
    rendered_files: Sequence[StaticFile] = (),
) -> tuple[StaticFile, ...]:
    """Plan API docs and files rendered at build time."""
    prefix = static_prefix(base_path)
    openapi_url = f"{base_path}/openapi.json"
    return (
        StaticFile(f"{prefix}openapi.json", dump_json(app.openapi())),
        StaticFile(f"{prefix}docs.html", swagger_html(app.title, openapi_url)),
        *rendered_files,
    )


@dataclass(frozen=True)
class AssetPlan:
    public_dir: Path | None
    manifest: tuple[tuple[str, str], ...]


def plan_assets(
    layout: ProjectLayout,
    config: ChanoConfig,
    *,
    require_public: bool,
    stdout: int | None = None,
) -> AssetPlan:
    for asset in config.assets:
        subprocess.run(
            asset.build, shell=True, cwd=layout.project_dir, check=True, stdout=stdout
        )
    public_dir = layout.public_dir
    if not public_dir.is_dir():
        if require_public:
            raise ProjectNotFoundError(f"public directory not found: {public_dir}")
        return AssetPlan(None, ())
    validate_output_dir(
        layout.output_dir, layout.project_dir, layout.app_dir, public_dir
    )
    return AssetPlan(public_dir, _build_asset_manifest(public_dir))


def write_static(
    static_dir: Path,
    base_path: str,
    public_dir: Path | None,
    files: Sequence[StaticFile],
    output_dir: Path,
) -> None:
    public_dest = static_dir / static_prefix(base_path)
    if public_dir is not None:

        def ignore_output(src: str, names: list[str]) -> set[str]:
            if Path(src).resolve() == output_dir.parent and output_dir.name in names:
                return {output_dir.name}
            return set()

        shutil.copytree(public_dir, public_dest, ignore=ignore_output)
    else:
        public_dest.mkdir(parents=True)
    for file in files:
        dest = static_dir / file.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(file.data)
