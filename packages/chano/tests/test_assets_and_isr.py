from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from chano import static_url as top_level_static_url
from chano.build import build, plan_build
from chano.cli import _cmd_dev
from chano.config import AssetConfig, load_config
from chano.responses import static_url


# @lat: [[tests#Static assets and ISR#Asset config and static_url hashing]]
def test_assets_config_parses_and_static_url_hashes(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[[tool.chano.assets]]\nbuild = "echo ok"\ndev = "echo watch"\n'
    )
    cfg = load_config(tmp_path / "pyproject.toml")
    assert len(cfg.assets) == 1
    assert cfg.assets[0].build == "echo ok"
    assert cfg.assets[0].dev == "echo watch"

    public = tmp_path / "public"
    public.mkdir()
    (public / "app.css").write_text("body { color: red; }")
    url = static_url("/app.css", base_path="/web", public_dir=public)
    assert url.startswith("/web/app.css?v=")
    assert len(url.split("?v=")[1]) == 8
    assert top_level_static_url is static_url


def test_asset_config_rejects_empty_build_or_unknown_fields(tmp_path: Path):
    with pytest.raises(ValueError, match="build"):
        AssetConfig(build="")

    with pytest.raises(ValueError, match="build"):
        AssetConfig(build="   ")

    bad_empty = tmp_path / "empty.toml"
    bad_empty.write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[[tool.chano.assets]]\nbuild = "  "\n'
    )
    with pytest.raises(ValueError):
        load_config(bad_empty)

    bad_unknown = tmp_path / "unknown.toml"
    bad_unknown.write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[[tool.chano.assets]]\nbuild = "echo ok"\nextra = 1\n'
    )
    with pytest.raises(ValueError):
        load_config(bad_unknown)


def test_static_url_options_and_edge_cases(tmp_path: Path):
    public = tmp_path / "public"
    public.mkdir()
    content = b"console.log('hi');"
    (public / "js").mkdir()
    (public / "js" / "app.js").write_bytes(content)

    expected_hash = hashlib.sha256(content).hexdigest()[:8]
    assert static_url("js/app.js", public_dir=public) == f"/js/app.js?v={expected_hash}"
    assert (
        static_url("/js/app.js", base_path="web/", public_dir=public)
        == f"/web/js/app.js?v={expected_hash}"
    )
    assert (
        static_url("/js/app.js", base_path="/web", public_dir=public, hash=False)
        == "/web/js/app.js"
    )
    assert (
        static_url("/missing.css", base_path="/web", public_dir=public)
        == "/web/missing.css"
    )
    assert static_url("/js/app.js", public_dir=None) == "/js/app.js"
    assert static_url("/../secret.txt", public_dir=public) == "/../secret.txt"


# @lat: [[tests#Static assets and ISR#Build hooks and dev watchers]]
def test_build_runs_asset_hooks_before_copying_public(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[tool.chano]\nbase_path = "/web"\n'
        "[[tool.chano.assets]]\n"
        f'build = "{sys.executable} -c \\"from pathlib import Path; '
        "p = Path('public'); p.mkdir(exist_ok=True); "
        "(p / 'built.css').write_text('body{}')\\\"\"\n"
    )
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.py").write_text("def get():\n    return 'ok'\n")

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = build(tmp_path, platform=None)
    built_css = out / "static" / "web" / "built.css"
    assert built_css.is_file()
    assert built_css.read_text() == "body{}"


def test_build_fails_when_asset_hook_exits_nonzero(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        "[[tool.chano.assets]]\n"
        f'build = "{sys.executable} -c \\"import sys; sys.exit(2)\\""\n'
    )
    (tmp_path / "app").mkdir()
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        plan_build(tmp_path, platform=None)
    assert exc_info.value.returncode == 2


def test_dev_spawns_and_terminates_asset_watchers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[[tool.chano.assets]]\nbuild = "echo build"\n'
        f'dev = "{sys.executable} -c \\"import time; time.sleep(30)\\""\n'
        '[[tool.chano.assets]]\nbuild = "echo build-only"\n'
    )
    monkeypatch.chdir(tmp_path)

    spawned: list[subprocess.Popen[Any]] = []
    real_popen = subprocess.Popen

    def tracking_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    monkeypatch.setattr("chano.cli.subprocess.Popen", tracking_popen)
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(run=lambda *a, **kw: None),
    )

    _cmd_dev(argparse.Namespace(host="127.0.0.1", port=8000))

    assert len(spawned) == 1
    assert spawned[0].poll() is not None


# @lat: [[tests#Static assets and ISR#Prerender and ISR build outputs]]
def test_prerender_and_isr_build_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "isr-demo"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    (app_dir / "about").mkdir(parents=True)
    (app_dir / "about" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "prerender = True\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<h1>About</h1>')\n"
    )
    (app_dir / "posts").mkdir(parents=True)
    (app_dir / "posts" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "revalidate = 60\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<h1>Posts</h1>')\n"
    )

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output=out, platform=None)

    assert (out / "static" / "about.html").read_text() == "<h1>About</h1>"
    assert not (out / "functions" / "about.func").exists()

    config = json.loads((out / "config.json").read_text())
    about_route = {
        "src": "^/about$",
        "dest": "/about.html",
        "methods": ["GET", "HEAD"],
    }
    assert about_route in config["routes"]
    assert config["routes"].index(about_route) < config["routes"].index(
        {"handle": "filesystem"}
    )

    assert (out / "functions" / "posts.func").is_dir()
    isr_cfg = json.loads(
        (out / "functions" / "posts.prerender-config.json").read_text()
    )
    assert isr_cfg == {"expiration": 60}


def test_prerender_root_json_base_path_and_bypass_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "isr-extra"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "prerender = True\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<h1>Home</h1>')\n"
    )
    (app_dir / "data").mkdir()
    (app_dir / "data" / "route.py").write_text(
        "prerender = True\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'hello': 'world'}\n"
    )
    (app_dir / "feed").mkdir()
    (app_dir / "feed" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "revalidate = 30.5\n"
        "bypass_token = 'secret-bypass-token'\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<p>Feed</p>')\n"
    )
    (app_dir / "form").mkdir()
    (app_dir / "form" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "prerender = True\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<form></form>')\n"
        "async def POST() -> dict[str, bool]:\n"
        "    return {'ok': True}\n"
    )

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output=out, platform=None)

    assert (out / "static" / "index.html").read_text() == "<h1>Home</h1>"
    assert not (out / "functions" / "index.func").exists()

    assert json.loads((out / "static" / "data.json").read_text()) == {"hello": "world"}
    assert not (out / "functions" / "data.func").exists()

    config = json.loads((out / "config.json").read_text())
    fs_idx = config["routes"].index({"handle": "filesystem"})
    data_route = {
        "src": "^/data$",
        "dest": "/data.json",
        "methods": ["GET", "HEAD"],
    }
    form_route = {
        "src": "^/form$",
        "dest": "/form.html",
        "methods": ["GET", "HEAD"],
    }
    assert data_route in config["routes"]
    assert config["routes"].index(data_route) < fs_idx
    assert form_route in config["routes"]
    assert config["routes"].index(form_route) < fs_idx

    feed_cfg = json.loads(
        (out / "functions" / "feed.prerender-config.json").read_text()
    )
    assert feed_cfg == {"bypassToken": "secret-bypass-token", "expiration": 30.5}

    assert (out / "static" / "form.html").read_text() == "<form></form>"
    assert (out / "functions" / "form.func").is_dir()


# @lat: [[tests#Static assets and ISR#Prerender mixed methods and validation]]
def test_prerender_with_base_path_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    proj_a = tmp_path / "prefixed"
    proj_a.mkdir()
    (proj_a / "pyproject.toml").write_text(
        '[project]\nname = "prefixed"\nversion = "0.1.0"\n'
        '[tool.chano]\nbase_path = "/web"\n'
    )
    (proj_a / "app" / "about").mkdir(parents=True)
    (proj_a / "app" / "about" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "prerender = True\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<h1>Web About</h1>')\n"
    )

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out_a = proj_a / ".vercel" / "output"
    build(proj_a, output=out_a, platform=None)
    assert (out_a / "static" / "web" / "about.html").read_text() == "<h1>Web About</h1>"
    config = json.loads((out_a / "config.json").read_text())
    assert {
        "src": "^/web/about$",
        "dest": "/web/about.html",
        "methods": ["GET", "HEAD"],
    } in config["routes"]

    proj_bad = tmp_path / "bad_dynamic"
    proj_bad.mkdir()
    (proj_bad / "pyproject.toml").write_text(
        '[project]\nname = "bad"\nversion = "0.1.0"\n'
    )
    (proj_bad / "app" / "item_id_").mkdir(parents=True)
    (proj_bad / "app" / "item_id_" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "prerender = True\n"
        "async def GET(item_id: str) -> HTMLResponse:\n"
        "    return HTMLResponse(item_id)\n"
    )
    with pytest.raises(ValueError, match="prerender"):
        plan_build(proj_bad, platform=None)

    proj_bad_reval = tmp_path / "bad_reval"
    proj_bad_reval.mkdir()
    (proj_bad_reval / "pyproject.toml").write_text(
        '[project]\nname = "bad-reval"\nversion = "0.1.0"\n'
    )
    (proj_bad_reval / "app").mkdir()
    (proj_bad_reval / "app" / "route.py").write_text(
        "revalidate = True\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'ok': 'no'}\n"
    )
    with pytest.raises(ValueError, match="revalidate"):
        plan_build(proj_bad_reval, platform=None)

    proj_bad_bypass = tmp_path / "bad_bypass"
    proj_bad_bypass.mkdir()
    (proj_bad_bypass / "pyproject.toml").write_text(
        '[project]\nname = "bad-bypass"\nversion = "0.1.0"\n'
    )
    (proj_bad_bypass / "app").mkdir()
    (proj_bad_bypass / "app" / "route.py").write_text(
        "bypass_token = 'secret-bypass-token'\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'ok': 'no'}\n"
    )
    with pytest.raises(ValueError, match="bypass_token"):
        plan_build(proj_bad_bypass, platform=None)

    proj_empty_bypass = tmp_path / "empty_bypass"
    proj_empty_bypass.mkdir()
    (proj_empty_bypass / "pyproject.toml").write_text(
        '[project]\nname = "empty-bypass"\nversion = "0.1.0"\n'
    )
    (proj_empty_bypass / "app").mkdir()
    (proj_empty_bypass / "app" / "route.py").write_text(
        "revalidate = 60\n"
        "bypass_token = '   '\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'ok': 'no'}\n"
    )
    with pytest.raises(ValueError, match="bypass_token"):
        plan_build(proj_empty_bypass, platform=None)


def test_asset_builds_run_once_before_prerendering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    count_file = tmp_path / "runs.txt"
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "asset-order"\nversion = "0.1.0"\n'
        "[[tool.chano.assets]]\n"
        f'build = "{sys.executable} -c \\"from pathlib import Path; '
        "p = Path('public'); p.mkdir(exist_ok=True); "
        "(p / 'app.css').write_text('body{color:blue}'); "
        "c = Path('runs.txt'); "
        "c.write_text((c.read_text() if c.exists() else '') + '1')\\\"\"\n"
    )
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "route.py").write_text(
        "from chano.responses import HTMLResponse, static_url\n"
        "prerender = True\n"
        "async def GET() -> HTMLResponse:\n"
        '    return HTMLResponse(f\'<link href="{static_url("/app.css")}">\')\n'
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output=out, platform=None)

    expected_hash = hashlib.sha256(b"body{color:blue}").hexdigest()[:8]
    assert (
        out / "static" / "index.html"
    ).read_text() == f'<link href="/app.css?v={expected_hash}">'
    assert count_file.read_text() == "1"


def test_dev_terminates_watcher_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os
    import time

    if os.name == "nt":
        pytest.skip("POSIX process-group test")

    pid_file = tmp_path / "child.pid"
    child_script = (
        "import os, pathlib, time; "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        "time.sleep(30)"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[[tool.chano.assets]]\nbuild = "echo build"\n'
        f'dev = "{sys.executable} -c \\"{child_script}\\" & wait"\n'
    )
    monkeypatch.chdir(tmp_path)

    def fake_run(*args, **kwargs):
        deadline = time.monotonic() + 5.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)

    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=fake_run))

    _cmd_dev(argparse.Namespace(host="127.0.0.1", port=8000))

    assert pid_file.exists()
    child_pid = int(pid_file.read_text().strip())
    deadline = time.monotonic() + 3.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert not alive


# @lat: [[tests#Static assets and ISR#Cached route single representation]]
@pytest.mark.parametrize("cache_line", ["prerender = True", "revalidate = 60"])
def test_cached_route_rejects_multiple_representations(
    tmp_path: Path, isolated_project_imports: None, cache_line: str
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "multi-rep-cache"\nversion = "0.1.0"\n'
    )
    route_dir = tmp_path / "app" / "status"
    route_dir.mkdir(parents=True)
    route_file = route_dir / "route.py"
    route_file.write_text(
        "from chano import represent_html, represent_json\n"
        "from chano.status import OK\n\n"
        f"{cache_line}\n\n"
        "def status_html(data: dict[str, str]) -> str:\n"
        "    return f'<p>{data[\"ok\"]}</p>'\n\n"
        "@represent_html(status_html)\n"
        "@represent_json\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'ok': 'yes'})\n"
    )

    with pytest.raises(ValueError) as exc_info:
        plan_build(tmp_path, platform=None)

    msg = str(exc_info.value)
    assert str(route_file.name) in msg
    assert "status" in msg
    assert "text/html" in msg
    assert "application/json" in msg


def test_prerender_single_representation_requests_explicit_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "single-rep"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    (app_dir / "page").mkdir(parents=True)
    (app_dir / "page" / "route.py").write_text(
        "from chano import Request, represent_html\n"
        "from chano.status import OK\n\n"
        "prerender = True\n\n"
        "def page_view(data: dict[str, str], request: Request) -> str:\n"
        "    accept = request.headers.get('accept', '')\n"
        "    return f'<p>{data[\"msg\"]}|{accept}</p>'\n\n"
        "@represent_html(page_view)\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'msg': 'hi'})\n"
    )
    (app_dir / "notes").mkdir(parents=True)
    (app_dir / "notes" / "route.py").write_text(
        "from chano import Request, represent_markdown\n"
        "from chano.status import OK\n\n"
        "prerender = True\n\n"
        "def notes_view(data: dict[str, str], request: Request) -> str:\n"
        '    return f\'# {data["title"]}|{request.headers.get("accept", "")}\'\n\n'
        "@represent_markdown(notes_view)\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'title': 'Notes'})\n"
    )
    (app_dir / "data").mkdir(parents=True)
    (app_dir / "data" / "route.py").write_text(
        "from chano import Request\n\n"
        "prerender = True\n\n"
        "async def GET(request: Request) -> dict[str, str]:\n"
        "    return {'accept': request.headers.get('accept', '')}\n"
    )

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output=out, platform=None)

    assert (out / "static" / "page.html").read_text() == "<p>hi|text/html</p>"
    assert (out / "static" / "notes.md").read_text() == "# Notes|text/markdown"
    assert json.loads((out / "static" / "data.json").read_text()) == {
        "accept": "application/json"
    }


def test_prerender_does_not_double_matching_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "no-double-ext"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    (app_dir / "status_json").mkdir(parents=True)
    (app_dir / "status_json" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="status.json")\n'
    )
    (app_dir / "status_json" / "route.py").write_text(
        "prerender = True\n\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'status': 'ok'}\n"
    )
    (app_dir / "about_html").mkdir(parents=True)
    (app_dir / "about_html" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="about.html")\n'
    )
    (app_dir / "about_html" / "route.py").write_text(
        "from chano import represent_html\n"
        "from chano.status import OK\n\n"
        "prerender = True\n\n"
        "def about_view(data: dict[str, str]) -> str:\n"
        "    return f'<h1>{data[\"title\"]}</h1>'\n\n"
        "@represent_html(about_view)\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'title': 'About'})\n"
    )

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output=out, platform=None)

    assert json.loads((out / "static" / "status.json").read_text()) == {"status": "ok"}
    assert not (out / "static" / "status.json.json").exists()
    assert (out / "static" / "about.html").read_text() == "<h1>About</h1>"
    assert not (out / "static" / "about.html.html").exists()

    config = json.loads((out / "config.json").read_text())
    fs_idx = config["routes"].index({"handle": "filesystem"})
    assert config["routes"][:fs_idx] == []


def test_build_rejects_output_path_collision(
    tmp_path: Path, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "collision"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    (app_dir / "report").mkdir(parents=True)
    report_route = app_dir / "report" / "route.py"
    report_route.write_text(
        "prerender = True\n\nasync def GET() -> dict[str, int]:\n    return {'v': 1}\n"
    )
    (app_dir / "report_json").mkdir(parents=True)
    (app_dir / "report_json" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="report.json")\n'
    )
    report_json_route = app_dir / "report_json" / "route.py"
    report_json_route.write_text(
        "async def GET() -> dict[str, int]:\n    return {'v': 2}\n"
    )

    with pytest.raises(ValueError) as exc_info:
        plan_build(tmp_path, platform=None)

    msg = str(exc_info.value)
    assert "/report.json" in msg
    assert str(report_route) in msg
    assert str(report_json_route) in msg


def test_build_rejects_public_and_prerender_url_collisions(
    tmp_path: Path, isolated_project_imports: None
):
    proj_pub = tmp_path / "pub_collision"
    proj_pub.mkdir()
    (proj_pub / "pyproject.toml").write_text(
        '[project]\nname = "pub-collision"\nversion = "0.1.0"\n'
    )
    (proj_pub / "public").mkdir()
    pub_report = proj_pub / "public" / "report.json"
    pub_report.write_text('{"static": true}')
    (proj_pub / "app" / "report").mkdir(parents=True)
    pub_route = proj_pub / "app" / "report" / "route.py"
    pub_route.write_text(
        "prerender = True\n\nasync def GET() -> dict[str, int]:\n    return {'v': 1}\n"
    )

    with pytest.raises(ValueError) as exc_pub:
        plan_build(proj_pub, platform=None)
    msg_pub = str(exc_pub.value)
    assert "/report.json" in msg_pub
    assert str(pub_report) in msg_pub
    assert str(pub_route) in msg_pub

    proj_url = tmp_path / "url_collision"
    proj_url.mkdir()
    (proj_url / "pyproject.toml").write_text(
        '[project]\nname = "url-collision"\nversion = "0.1.0"\n'
    )
    (proj_url / "app" / "report").mkdir(parents=True)
    url_json_route = proj_url / "app" / "report" / "route.py"
    url_json_route.write_text(
        "prerender = True\n\nasync def GET() -> dict[str, int]:\n    return {'v': 1}\n"
    )
    (proj_url / "app" / "report_json").mkdir(parents=True)
    (proj_url / "app" / "report_json" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="report.json")\n'
    )
    url_html_route = proj_url / "app" / "report_json" / "route.py"
    url_html_route.write_text(
        "from chano import represent_html\n"
        "from chano.status import OK\n\n"
        "prerender = True\n\n"
        "def view(data: dict[str, str]) -> str:\n"
        "    return f'<p>{data[\"ok\"]}</p>'\n\n"
        "@represent_html(view)\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'ok': 'yes'})\n"
    )

    with pytest.raises(ValueError) as exc_url:
        plan_build(proj_url, platform=None)
    msg_url = str(exc_url.value)
    assert "/report.json" in msg_url
    assert str(url_json_route) in msg_url
    assert str(url_html_route) in msg_url


def test_build_rejects_symlinked_public_dir_collision(
    tmp_path: Path, isolated_project_imports: None
):
    proj = tmp_path / "symlink_pub_collision"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "symlink-pub-collision"\nversion = "0.1.0"\n'
    )
    assets_dir = tmp_path / "external_assets"
    assets_dir.mkdir()
    (assets_dir / "report.json").write_text('{"linked": true}')
    (proj / "public").mkdir()
    (proj / "public" / "data").symlink_to(assets_dir)

    (proj / "app" / "data" / "report").mkdir(parents=True)
    route_file = proj / "app" / "data" / "report" / "route.py"
    route_file.write_text(
        "prerender = True\n\nasync def GET() -> dict[str, int]:\n    return {'v': 1}\n"
    )

    with pytest.raises(ValueError) as exc_info:
        plan_build(proj, platform=None)

    msg = str(exc_info.value)
    assert "/data/report.json" in msg
    assert str(proj / "public" / "data" / "report.json") in msg
    assert str(route_file) in msg

    proj_alias = tmp_path / "sibling_symlink_pub_collision"
    proj_alias.mkdir()
    (proj_alias / "pyproject.toml").write_text(
        '[project]\nname = "sibling-symlink-pub-collision"\nversion = "0.1.0"\n'
    )
    (proj_alias / "public").mkdir()
    (proj_alias / "public" / "a").symlink_to(assets_dir)
    (proj_alias / "public" / "b").symlink_to(assets_dir)

    (proj_alias / "app" / "b" / "report").mkdir(parents=True)
    alias_route = proj_alias / "app" / "b" / "report" / "route.py"
    alias_route.write_text(
        "prerender = True\n\nasync def GET() -> dict[str, int]:\n    return {'v': 1}\n"
    )

    with pytest.raises(ValueError) as exc_alias:
        plan_build(proj_alias, platform=None)

    msg_alias = str(exc_alias.value)
    assert "/b/report.json" in msg_alias
    assert str(proj_alias / "public" / "b" / "report.json") in msg_alias
    assert str(alias_route) in msg_alias


def test_cached_route_rejects_differing_get_and_head_representations(
    tmp_path: Path, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "get-head-mismatch"\nversion = "0.1.0"\n'
    )
    route_dir = tmp_path / "app" / "status"
    route_dir.mkdir(parents=True)
    route_file = route_dir / "route.py"
    route_file.write_text(
        "from chano import represent_html\n"
        "from chano.status import OK\n\n"
        "revalidate = 60\n\n"
        "def status_html(data: dict[str, str]) -> str:\n"
        "    return f'<p>{data[\"ok\"]}</p>'\n\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'ok': 'yes'}\n\n"
        "@represent_html(status_html)\n"
        "async def HEAD() -> OK[dict[str, str]]:\n"
        "    return OK({'ok': 'yes'})\n"
    )

    with pytest.raises(ValueError) as exc_info:
        plan_build(tmp_path, platform=None)

    msg = str(exc_info.value)
    assert str(route_file) in msg
    assert "application/json" in msg
    assert "text/html" in msg


# @lat: [[tests#Static assets and ISR#Cached route layouts and Accept]]
def test_cached_route_layout_always_renders_full_document(
    tmp_path: Path, isolated_project_imports: None
):
    from chano import create_app, create_route_app
    from tests.helpers import make_client

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "cached-layout"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "boundary.py").write_text(
        "from chano import Boundary, Layout, LayoutMatch, Request\n\n"
        "def match_req(request: Request) -> LayoutMatch:\n"
        "    if request.headers.get('x-partial'):\n"
        "        return LayoutMatch.PARTIAL\n"
        "    if request.headers.get('x-slot'):\n"
        "        return LayoutMatch.SLOT\n"
        "    return LayoutMatch.FULL\n\n"
        "def shell(content: str) -> str:\n"
        "    return f'<html><body>{content}</body></html>'\n\n"
        "def slot_extra() -> str:\n"
        "    return '<slot-oob/>'\n\n"
        "boundary = Boundary(\n"
        "    layouts=[\n"
        "        Layout(\n"
        "            shell,\n"
        "            match=match_req,\n"
        "            on_slot=slot_extra,\n"
        "            vary=('x-partial', 'x-slot'),\n"
        "        )\n"
        "    ]\n"
        ")\n"
    )
    (app_dir / "static_page").mkdir()
    (app_dir / "static_page" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="static-page")\n'
    )
    (app_dir / "static_page" / "route.py").write_text(
        "from chano import represent_html\n"
        "from chano.status import OK\n\n"
        "prerender = True\n\n"
        "def view(data: dict[str, str]) -> str:\n"
        "    return f'<main>{data[\"body\"]}</main>'\n\n"
        "@represent_html(view)\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'body': 'static'})\n"
    )
    (app_dir / "isr_page").mkdir()
    (app_dir / "isr_page" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="isr-page")\n'
    )
    (app_dir / "isr_page" / "route.py").write_text(
        "from chano import represent_html\n"
        "from chano.status import OK\n\n"
        "revalidate = 60\n\n"
        "def view(data: dict[str, str]) -> str:\n"
        "    return f'<main>{data[\"body\"]}</main>'\n\n"
        "@represent_html(view)\n"
        "async def GET() -> OK[dict[str, str]]:\n"
        "    return OK({'body': 'isr'})\n"
    )

    plan = plan_build(tmp_path, platform=None)
    static_map = {f.path: f.content for f in plan.static_files}
    assert (
        static_map["static-page.html"]
        == "<html><body><main>static</main></body></html>"
    )

    dev_client = make_client(create_app(app_dir))
    for path, expected in (
        ("/static-page", "<html><body><main>static</main></body></html>"),
        ("/isr-page", "<html><body><main>isr</main></body></html>"),
    ):
        for headers in ({"x-partial": "1"}, {"x-slot": "1"}):
            resp = dev_client("GET", path, headers=headers)
            assert resp.status_code == 200
            assert resp.text == expected
            assert "vary" not in resp.headers

    prod_client = make_client(create_route_app(app_dir, "isr-page"))
    for headers in (
        {"x-partial": "1"},
        {"x-slot": "1"},
        {"accept": "application/xml"},
    ):
        resp = prod_client("GET", "/isr-page", headers=headers)
        assert resp.status_code == 200
        assert resp.text == "<html><body><main>isr</main></body></html>"
        assert "vary" not in resp.headers


# @lat: [[tests#Static assets and ISR#Asset manifest written into function bundles]]
def test_build_writes_asset_manifest_into_every_function_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    import os

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "manifest-demo"\nversion = "0.1.0"\n'
        "[[tool.chano.assets]]\n"
        f'build = "{sys.executable} -c \\"from pathlib import Path; '
        "p = Path('public'); p.mkdir(exist_ok=True); "
        "(p / 'built.css').write_text('body{color:green}')\\\"\"\n"
    )
    public = tmp_path / "public"
    (public / "js").mkdir(parents=True)
    (public / "js" / "app.js").write_bytes(b"console.log(1);")

    # Symlinks to a file and a directory to verify clean traversal.
    external = tmp_path / "shared.css"
    external.write_text("a{color:blue}")
    os.symlink(external, public / "linked.css")
    external_dir = tmp_path / "vendor-assets"
    external_dir.mkdir()
    (external_dir / "theme.css").write_text("main{margin:0}")
    os.symlink(external_dir, public / "themes")

    app_dir = tmp_path / "app"
    (app_dir / "items").mkdir(parents=True)
    (app_dir / "route.py").write_text(
        "async def GET() -> dict[str, str]:\n    return {'page': 'home'}\n"
    )
    (app_dir / "items" / "route.py").write_text(
        "async def GET() -> dict[str, str]:\n    return {'page': 'items'}\n"
    )

    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output=out, platform=None)

    expected = {
        "built.css": hashlib.sha256(b"body{color:green}").hexdigest()[:8],
        "js/app.js": hashlib.sha256(b"console.log(1);").hexdigest()[:8],
        "linked.css": hashlib.sha256(b"a{color:blue}").hexdigest()[:8],
        "themes/theme.css": hashlib.sha256(b"main{margin:0}").hexdigest()[:8],
    }

    for func_name in ("index", "items"):
        func_dir = out / "functions" / f"{func_name}.func"
        assert not (func_dir / "public").exists()
        manifest_path = func_dir / "_chano_asset_manifest.json"
        assert manifest_path.is_file()
        assert json.loads(manifest_path.read_text()) == expected


# @lat: [[tests#Static assets and ISR#static_url manifest lookup and missing paths]]
def test_static_url_uses_manifest_without_public_and_raises_on_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    manifest_data = {
        "app.css": "11223344",
        "js/app.js": "aabbccdd",
    }
    manifest_file = tmp_path / "_chano_asset_manifest.json"
    manifest_file.write_text(json.dumps(manifest_data))
    assert not (tmp_path / "public").exists()

    monkeypatch.chdir(tmp_path)

    assert static_url("/app.css") == "/app.css?v=11223344"
    assert static_url("js/app.js", base_path="/web") == "/web/js/app.js?v=aabbccdd"
    assert static_url("/app.css", base_path="/web", hash=False) == "/web/app.css"

    with pytest.raises(FileNotFoundError, match="missing.css"):
        static_url("/missing.css")

    with pytest.raises(FileNotFoundError):
        static_url("/../secret.txt")

    # Explicit manifest argument also works regardless of public_dir.
    assert (
        static_url("/app.css", public_dir=None, manifest={"app.css": "deadbeef"})
        == "/app.css?v=deadbeef"
    )
    with pytest.raises(FileNotFoundError):
        static_url("/other.css", public_dir=None, manifest={"app.css": "deadbeef"})


# @lat: [[tests#Static assets and ISR#static_url disk mtime caching]]
def test_static_url_caches_disk_hash_by_mtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os

    monkeypatch.chdir(tmp_path)
    public = tmp_path / "public"
    public.mkdir()
    css = public / "app.css"
    css.write_bytes(b"body { color: red; }")

    read_count = 0
    real_read_bytes = Path.read_bytes

    def counting_read_bytes(self: Path) -> bytes:
        nonlocal read_count
        if self.resolve() == css.resolve():
            read_count += 1
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)

    hash1 = hashlib.sha256(b"body { color: red; }").hexdigest()[:8]
    assert static_url("/app.css", public_dir=public) == f"/app.css?v={hash1}"
    assert static_url("/app.css", public_dir=public) == f"/app.css?v={hash1}"
    assert read_count == 1

    css.write_bytes(b"body { color: blue; }")
    st = css.stat()
    os.utime(css, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    hash2 = hashlib.sha256(b"body { color: blue; }").hexdigest()[:8]
    assert hash2 != hash1
    assert static_url("/app.css", public_dir=public) == f"/app.css?v={hash2}"
    assert static_url("/app.css", public_dir=public) == f"/app.css?v={hash2}"
    assert read_count == 2


# @lat: [[tests#Static assets and ISR#Prerender and function static_url parity]]
def test_prerendered_and_function_rendered_emit_same_static_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_project_imports: None
):
    from chano import create_route_app
    from tests.helpers import make_client

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "parity-demo"\nversion = "0.1.0"\n'
        '[tool.chano]\nbase_path = "/web"\n'
        "[[tool.chano.assets]]\n"
        f'build = "{sys.executable} -c \\"from pathlib import Path; '
        "p = Path('public'); p.mkdir(exist_ok=True); "
        "(p / 'site.css').write_text('h1{font-size:2rem}')\\\"\"\n"
    )
    app_dir = project / "app"
    (app_dir / "static_page").mkdir(parents=True)
    (app_dir / "static_page" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="static-page")\n'
    )
    (app_dir / "static_page" / "route.py").write_text(
        "from chano.responses import HTMLResponse, static_url\n"
        "prerender = True\n"
        'HREF = static_url("/site.css", base_path="/web")\n'
        "async def GET() -> HTMLResponse:\n"
        '    rt = static_url("/site.css", base_path="/web")\n'
        '    return HTMLResponse(f\'<link href="{HREF}" data-rt="{rt}">\')\n'
    )
    (app_dir / "live_page").mkdir(parents=True)
    (app_dir / "live_page" / "boundary.py").write_text(
        'from chano import Boundary\nboundary = Boundary(segment="live-page")\n'
    )
    (app_dir / "live_page" / "route.py").write_text(
        "from chano.responses import HTMLResponse, static_url\n"
        'HREF = static_url("/site.css", base_path="/web")\n'
        "async def GET() -> HTMLResponse:\n"
        '    rt = static_url("/site.css", base_path="/web")\n'
        '    return HTMLResponse(f\'<link href="{HREF}" data-rt="{rt}">\')\n'
    )

    # Run build from a separate working directory without public/ to verify
    # prerendering and function rendering both use the built asset manifest
    # for module-level and request-time static_url calls.
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    monkeypatch.setattr("chano.build._install_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr("chano.build._check_function_imports", lambda *a, **kw: None)

    out = project / ".vercel" / "output"
    build(project, output=out, platform=None)

    expected_hash = hashlib.sha256(b"h1{font-size:2rem}").hexdigest()[:8]
    expected_url = f"/web/site.css?v={expected_hash}"
    expected_html = f'<link href="{expected_url}" data-rt="{expected_url}">'

    prerendered_html = (out / "static" / "web" / "static-page.html").read_text()
    assert prerendered_html == expected_html

    func_dir = out / "functions" / "web" / "live-page.func"
    assert not (func_dir / "public").exists()
    client = make_client(
        create_route_app(func_dir / "app", "web/live-page", base_path="/web")
    )
    resp = client("GET", "/web/live-page")
    assert resp.status_code == 200
    assert resp.text == prerendered_html
