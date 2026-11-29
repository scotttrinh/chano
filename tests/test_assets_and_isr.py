from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from chano import static_url as top_level_static_url
from chano.build import _write_static, build, plan_build
from chano.cli import _cmd_dev
from chano.config import AssetConfig, load_config
from chano.responses import static_url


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
    plan = plan_build(tmp_path, platform=None)
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        _write_static(plan, tmp_path / ".vercel" / "output" / "static")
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
