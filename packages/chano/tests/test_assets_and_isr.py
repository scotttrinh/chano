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
    (proj_bad / "app" / "[item_id]").mkdir(parents=True)
    (proj_bad / "app" / "[item_id]" / "route.py").write_text(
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


def test_revalidate_with_boundary_negotiate_emits_warning(
    tmp_path: Path, isolated_project_imports: None
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "isr-warn"\nversion = "0.1.0"\n'
    )
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "boundary.py").write_text(
        "from chano import Boundary\n"
        "def _neg(request, result):\n"
        "    return None\n"
        "boundary = Boundary(negotiate=(_neg,))\n"
    )
    (app_dir / "route.py").write_text(
        "revalidate = 60\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'ok': 'yes'}\n"
    )

    with pytest.warns(UserWarning, match="revalidate.*negotiate"):
        plan_build(tmp_path, platform=None)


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
