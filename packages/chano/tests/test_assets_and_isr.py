from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given
from hypothesis import strategies as st

from chano import create_app, static_url
from chano.build import build
from tests.helpers import EXAMPLE, HOST_PYTHON, invoke, make_client, write_project


@pytest.mark.slow
def test_asset_hook_prerender_and_isr_share_one_versioned_url(
    tmp_path, isolated_project_imports
):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(Path(__file__).resolve().parents[1])
    page = (
        "from chano import represent_html, static_url\n"
        "from chano.status import OK\n"
        'HREF = static_url("/site.css", base_path="/web")\n'
        "def link(data: str) -> str:\n"
        '    return f\'<link href="{HREF}" data-current="{data}">\'\n'
        "@represent_html(link)\n"
        'def GET() -> OK[str]: return OK(static_url("/site.css", base_path="/web"))\n'
    )
    project = write_project(
        tmp_path / "examples/site",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text()
            + (
                '\n[tool.chano]\nbase_path = "/web"\n[[tool.chano.assets]]\n'
                'build = "python assets.py"\n'
            ),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "assets.py": (
                "from pathlib import Path\n"
                'Path("public").mkdir(exist_ok=True)\n'
                'with Path("public/site.css").open("a") as f: f.write("body{}")\n'
            ),
            "app/boundary.py": (
                "from chano import Boundary, Layout, LayoutMatch, Request\n"
                "def match(request: Request) -> LayoutMatch:\n"
                '    if request.headers.get("x-partial"): return LayoutMatch.PARTIAL\n'
                "    return LayoutMatch.FULL\n"
                'def shell(content: str) -> str: return f"<html>{content}</html>"\n'
                'layout = Layout(shell, match=match, vary=("x-partial",))\n'
                "boundary = Boundary(layouts=[layout], bundle=True)\n"
            ),
            "app/route.py": (
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\n"
            )
            + page
            + '\ndef POST(): return {"saved": True}\n',
            "app/live/route.py": (
                "from datetime import timedelta\n"
                "from chano import Revalidate, RouteConfig\n"
                "route = RouteConfig(cache=Revalidate(after=timedelta(seconds=30.5), "
                'bypass_token="refresh"), max_duration=timedelta(seconds=40))\n'
            )
            + page,
            "app/feed/route.py": (
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\n"
                'def GET(): return {"posts": 3}'
            ),
            "app/notes/route.py": (
                "from chano import represent_markdown\nfrom chano.status import OK\n"
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\n"
                '@represent_markdown(lambda title: f"# {title}")\n'
                'def GET() -> OK[str]: return OK("Release notes")'
            ),
            "app/about/route.py": (
                "from chano import represent_html\nfrom chano.status import OK\n"
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\n"
                '@represent_html(lambda title: f"<h1>{title}</h1>")\n'
                'def GET() -> OK[str]: return OK("About")'
            ),
            "app/status_json/boundary.py": (
                'from chano import Boundary\nboundary = Boundary(segment="status.json")'
            ),
            "app/status_json/route.py": (
                "from chano import Request\n"
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\n"
                "def GET(request: Request):\n"
                '    return {"accept": request.headers["accept"]}'
            ),
        },
    )
    subprocess.run(
        ["chano", "build", "--platform", "native", "--python", HOST_PYTHON],
        cwd=project,
        check=True,
    )
    out = project / ".vercel/output"
    static = out / "static/web"
    assert (static / "site.css").read_bytes() == b"body{}"
    url = static_url("site.css", public_dir=static, base_path="/web")
    assert url.startswith("/web/site.css?v=")
    doc = f'<html><link href="{url}" data-current="{url}"></html>'
    assert (static / "index.html").read_text() == doc
    assert json.loads((static / "status.json").read_bytes()) == {
        "accept": "application/json"
    }
    assert json.loads((static / "feed.json").read_bytes()) == {"posts": 3}
    assert (static / "notes.md").read_text() == "# Release notes"
    assert (static / "about.html").read_text() == "<html><h1>About</h1></html>"
    assert not (out / "functions/web/status.json.func").exists()
    rules = json.loads((out / "config.json").read_bytes())["routes"]
    before_filesystem = rules[: rules.index({"handle": "filesystem"})]

    def route_get(path, accept, method="GET"):
        for rule in before_filesystem:
            if not re.fullmatch(rule["src"], path) or method not in rule.get(
                "methods", [method]
            ):
                continue
            for condition in (*rule.get("missing", []), *rule.get("has", [])):
                assert (condition["type"], condition["key"].lower()) == (
                    "header",
                    "accept",
                )
            if rule.get("missing") and accept is not None:
                continue
            for condition in rule.get("has", []):
                if accept not in condition["value"]["inc"]:
                    break
            else:
                return rule
        pytest.fail(f"no prerender rule for {method} {path} ({accept=})")

    for path, dest, media in (
        ("/web", "/web/index.html", "text/html"),
        ("/web/feed", "/web/feed.json", "application/json"),
        ("/web/notes", "/web/notes.md", "text/markdown"),
        ("/web/about", "/web/about.html", "text/html"),
        ("/web/status.json", "/web/status.json", "application/json"),
    ):
        for accept in (None, media, "*/*"):
            rule = route_get(path, accept)
            assert rule["dest"] == dest
            assert rule["headers"]["Vary"] == "Accept"

    dev = make_client(create_app(project / "app"))
    for method, accept, status in [
        ("GET", "text/html", 406),
        ("GET", "application/json;q=0,*/*", 406),
        ("HEAD", "*/*;q=0", 406),
        ("HEAD", "application/*", 200),
        ("GET", "application/*;q=0.8", 200),
        ("GET", "text/plain, application/json;q=0.5", 200),
    ]:
        path = "/web/status.json"
        dest = route_get(path, accept, method)["dest"]
        res = invoke(
            out, dest.lstrip("/"), path, method=method, headers={"accept": accept}
        )
        assert res["statusCode"] == status
        assert {k.lower(): v for k, v in res["headers"].items()}["vary"] == ["Accept"]
        local = dev(method, path, headers={"accept": accept})
        assert local.status_code == status
        if method == "HEAD":
            assert not res["body"] and not local.content
        elif status == 200:
            # The response captures the build request, not this request's header.
            assert res["body"].encode() == (static / "status.json").read_bytes()
    assert json.loads(
        (out / "functions/web/live.prerender-config.json").read_bytes()
    ) == {"expiration": 30.5, "bypassToken": "refresh"}
    assert (
        json.loads((out / "functions/web/live.func/.vc-config.json").read_text())[
            "maxDuration"
        ]
        == 40
    )
    live = invoke(
        out,
        "web/live",
        "/web/live",
        headers={"x-partial": "1", "accept": "application/xml"},
    )
    assert live["statusCode"] == 200
    assert live["body"] == doc
    assert "vary" not in {h.lower() for h in live["headers"]}
    fallback = rules[rules.index({"handle": "filesystem"}) + 1 :]
    bundle = next(
        rule["dest"].lstrip("/") for rule in fallback if rule["src"] == "^/web$"
    )
    assert json.loads(invoke(out, bundle, "/web", method="POST")["body"]) == {
        "saved": True
    }
    for path in ("/web/live", "/web/about"):
        assert invoke(out, bundle, path)["statusCode"] == 404


@given(st.binary(max_size=256))
def test_asset_version_is_portable_across_destinations_and_manifests(content):
    with TemporaryDirectory() as source, TemporaryDirectory() as copy:
        first = Path(source) / "app.css"
        second = Path(copy) / "app.css"
        first.write_bytes(content)
        second.write_bytes(content)
        os.utime(first, (1, 1))
        os.utime(second, (2, 2))
        url = static_url("app.css", base_path="site/", public_dir=source)
        path, version = url.split("?v=")
        assert path == "/site/app.css" and version
        assert static_url("/app.css", base_path="/site", public_dir=copy) == url
        assert (
            static_url("app.css", base_path="/site", manifest={"app.css": version})
            == url
        )


def test_changing_asset_bytes_invalidates_its_cached_version(tmp_path):
    asset = tmp_path / "app.css"
    asset.write_bytes(b"old")
    os.utime(asset, (1, 1))
    before = static_url("app.css", public_dir=tmp_path)
    asset.write_bytes(b"new")
    os.utime(asset, (2, 2))
    assert static_url("app.css", public_dir=tmp_path) != before


def test_missing_asset_is_unversioned_in_dev_but_an_error_in_deployed_manifest(
    tmp_path,
):
    assert static_url("missing.css", public_dir=tmp_path) == "/missing.css"
    with pytest.raises(FileNotFoundError, match="missing.css"):
        static_url("missing.css", manifest={})
    assert static_url("missing.css", manifest={}, hash=False) == "/missing.css"


@pytest.mark.parametrize(
    ("segment", "settings", "reason"),
    [
        ("id_", "Prerender()", "Prerender"),
        ("status", "Revalidate(after=True)", "after"),
        ("status", "Revalidate(after=float('nan'))", "after"),
        ("status", "Revalidate(after=float('inf'))", "after"),
        ("status", "Revalidate(after=1e100)", "after"),
        ("status", "Revalidate(after=4e-7)", "after"),
        ("status", 'Revalidate(after=10, bypass_token=" ")', "bypass_token"),
    ],
)
def test_cache_settings_rejected_before_deploy(
    tmp_path, isolated_project_imports, segment, settings, reason
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            f"app/{segment}/route.py": (
                "from chano import Prerender, Revalidate, RouteConfig\n"
                f"route = RouteConfig(cache={settings})\ndef GET(): return 1"
            ),
        },
    )
    with pytest.raises(ValueError, match=reason):
        build(project)


def test_prerender_refuses_to_shadow_public_assets_through_symlink_aliases(
    tmp_path, isolated_project_imports
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "assets/report.json": "source",
            "app/b/report/route.py": (
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\ndef GET(): return 1"
            ),
        },
    )
    (project / "public").mkdir()
    for alias in ("a", "b"):
        (project / "public" / alias).symlink_to(project / "assets")
    with pytest.raises(ValueError, match=r"/b/report\.json"):
        build(project)


@pytest.mark.parametrize(
    "competing",
    [
        "",
        (
            "from chano import Prerender, RouteConfig\n"
            "route = RouteConfig(cache=Prerender())\n"
        ),
    ],
)
def test_prerender_refuses_to_shadow_another_route(
    tmp_path, isolated_project_imports, competing
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/report/route.py": (
                "from chano import Prerender, RouteConfig\n"
                "route = RouteConfig(cache=Prerender())\ndef GET(): return {}"
            ),
            "app/dotted/boundary.py": (
                'from chano import Boundary\nboundary = Boundary(segment="report.json")'
            ),
            "app/dotted/route.py": competing
            + (
                "from chano import HTMLResponse\n"
                'def GET() -> HTMLResponse: return HTMLResponse("hi")'
            ),
        },
    )
    with pytest.raises(ValueError, match=r"/report\.json"):
        build(project)


def test_failed_asset_command_aborts_build_before_deployment(tmp_path):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": '[[tool.chano.assets]]\nbuild = "python fail.py"',
            "fail.py": "raise SystemExit(2)",
            "app/route.py": "def GET(): return 1",
        },
    )
    with pytest.raises(subprocess.CalledProcessError) as error:
        build(project)
    assert error.value.returncode == 2
    assert not (project / ".vercel/output/config.json").exists()


def test_dev_terminates_watcher_process_group(tmp_path: Path):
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

    with subprocess.Popen(
        ["chano", "dev", "--host", "127.0.0.1", "--port", "0"],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            deadline = time.monotonic() + 5.0
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert pid_file.exists()
        finally:
            proc.terminate()
            proc.wait(timeout=10)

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


@pytest.mark.parametrize(
    "cache_line",
    [
        (
            "from chano import Prerender, RouteConfig\n"
            "route = RouteConfig(cache=Prerender())"
        ),
        (
            "from chano import Revalidate, RouteConfig\n"
            "route = RouteConfig(cache=Revalidate(after=60))"
        ),
    ],
)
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
        build(tmp_path, platform=None)

    msg = str(exc_info.value)
    assert str(route_file.name) in msg
    assert "status" in msg
    assert "text/html" in msg
    assert "application/json" in msg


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
        "from chano import Revalidate, RouteConfig\n"
        "route = RouteConfig(cache=Revalidate(after=60))\n\n"
        "def status_html(data: dict[str, str]) -> str:\n"
        "    return f'<p>{data[\"ok\"]}</p>'\n\n"
        "async def GET() -> dict[str, str]:\n"
        "    return {'ok': 'yes'}\n\n"
        "@represent_html(status_html)\n"
        "async def HEAD() -> OK[dict[str, str]]:\n"
        "    return OK({'ok': 'yes'})\n"
    )

    with pytest.raises(ValueError) as exc_info:
        build(tmp_path, platform=None)

    msg = str(exc_info.value)
    assert str(route_file) in msg
    assert "application/json" in msg
    assert "text/html" in msg
