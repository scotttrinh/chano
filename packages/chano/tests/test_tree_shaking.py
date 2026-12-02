import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.helpers import HOST_PYTHON, invoke, write_project


def _write_workspace_pkg(
    workspace: Path,
    dist_name: str,
    module_name: str,
    source: str,
    *,
    deps: list[str] | None = None,
) -> None:
    dep_list = deps or []
    sources_block = ""
    if dep_list:
        entries = "\n".join(f"{dep} = {{ workspace = true }}" for dep in dep_list)
        sources_block = f"\n[tool.uv.sources]\n{entries}\n"
    write_project(
        workspace / "packages" / dist_name,
        {
            "pyproject.toml": (
                f'[project]\nname = "{dist_name}"\nversion = "0.1.0"\n'
                f'requires-python = ">=3.13"\n'
                f"dependencies = {json.dumps(dep_list)}\n\n"
                '[build-system]\nrequires = ["hatchling"]\n'
                'build-backend = "hatchling.build"\n'
                f"{sources_block}"
            ),
            f"src/{module_name}/__init__.py": source,
        },
    )


@pytest.mark.slow
def test_cli_shakes_bundled_workspace_routes_and_explains_missing_import(tmp_path):
    workspace = write_project(
        tmp_path,
        {
            "pyproject.toml": '[tool.uv.workspace]\nmembers = ["api", "packages/*"]',
        },
    )
    _write_workspace_pkg(workspace, "leaf", "leaf", 'NAME = "from leaf"')
    _write_workspace_pkg(
        workspace, "catalog", "catalog", "from leaf import NAME", deps=["leaf"]
    )
    _write_workspace_pkg(workspace, "plugin", "plugin", 'NAME = "from plugin"')
    _write_workspace_pkg(workspace, "optional-addon", "optional_addon", "")
    _write_workspace_pkg(workspace, "envelope", "envelope", 'VALUE = "wrapped"')
    chano = Path(__file__).resolve().parents[1]
    pyproject = (
        '[project]\nname = "api"\nversion = "0.1.0"\nrequires-python = ">=3.13"\n'
        'dependencies = ["chano", "catalog", "plugin", "optional-addon", "envelope"]\n'
        "[tool.uv.sources]\n"
        f"chano = {{path = {json.dumps(str(chano))}, editable = true}}\n"
        "catalog = {workspace = true}\n"
        "plugin = {workspace = true}\n"
        "optional-addon = {workspace = true}\n"
        "envelope = {workspace = true}\n"
    )
    plugin_route = (
        "from importlib import import_module\n"
        'plugin = import_module("".join(["plug", "in"]))\n'
        'def GET(id: int): return {"plugin": plugin.NAME, "id": id}\n'
    )
    api = write_project(
        workspace / "api",
        {
            "pyproject.toml": pyproject,
            "app/boundary.py": (
                "from datetime import timedelta\nfrom chano import Boundary, Bundle\n"
                "async def stamp(request, call_next):\n"
                "    from envelope import VALUE\n"
                "    response = await call_next(request)\n"
                '    response.headers["x-envelope"] = VALUE\n'
                "    return response\n"
                "settings = Bundle(timedelta(seconds=45), memory=1024, "
                'regions=["iad1"])\n'
                "boundary = Boundary(wrap=[stamp], bundle=settings)"
            ),
            "app/items/new/views.py": "from catalog import NAME",
            "app/items/new/route.py": "from .views import NAME\ndef GET(): return NAME",
            "app/items/id_/route.py": plugin_route,
            "app/public/__init__.py": "import catalog\nLABEL = catalog.NAME.upper()",
            "app/public/route.py": (
                "from . import LABEL\nfrom chano import RouteConfig\n"
                "route = RouteConfig(isolate=True)\ndef GET(): return LABEL"
            ),
            "app/other/boundary.py": (
                "from chano import Boundary\n"
                'boundary = Boundary(segment="_bundles.func", bundle=False)'
            ),
            "app/other/status/route.py": (
                "from importlib.util import find_spec\n"
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING: import catalog\n"
                'def GET(): return [name for name in ("catalog", "optional_addon")\n'
                "                   if find_spec(name) is not None]\n"
            ),
        },
    )
    subprocess.run(["uv", "lock", "--quiet"], cwd=workspace, check=True)
    out = tmp_path / "deploy"
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            str(p) for p in (workspace / "packages").glob("*/src")
        ),
    }
    command = [
        "chano",
        "build",
        "--platform",
        "native",
        "--python",
        HOST_PYTHON,
        "--output",
        str(out),
    ]

    def run(*options):
        return subprocess.run(
            [*command, *options], cwd=api, env=env, capture_output=True, text=True
        )

    missing = run()
    assert missing.returncode != 0
    assert "missing module 'plugin'" in missing.stderr, missing.stderr
    assert "[tool.chano] include" in missing.stderr

    (api / "app/items/id_/route.py").write_text(
        'from chano import RouteConfig\nroute = RouteConfig(include=["plugin"])\n'
        + plugin_route
    )
    built = run()
    assert built.returncode == 0, built.stderr
    rewrites = json.loads((out / "config.json").read_text())["routes"]

    def destination(path):
        return next(
            r["dest"].lstrip("/")
            for r in rewrites
            if "src" in r and re.fullmatch(r["src"], path)
        )

    bundle = destination("/items/new")
    assert f"function {bundle!r}" in missing.stderr
    assert destination("/items/7") == bundle
    new = invoke(out, bundle, "/items/new")
    assert json.loads(new["body"]) == "from leaf"
    assert new["headers"]["x-envelope"] == ["wrapped"]
    assert json.loads(invoke(out, "public", "/public")["body"]) == "FROM LEAF"
    assert json.loads(invoke(out, bundle, "/items/7")["body"]) == {
        "plugin": "from plugin",
        "id": 7,
    }
    config = json.loads(
        (out / "functions" / f"{bundle}.func/.vc-config.json").read_bytes()
    )
    assert (config["memory"], config["regions"]) == (1024, ["iad1"])
    assert config["maxDuration"] == 45
    isolated = "_bundles.func/status"
    standalone = json.loads(
        (out / "functions" / f"{isolated}.func/.vc-config.json").read_bytes()
    )
    assert not {"memory", "regions"}.intersection(standalone)
    assert invoke(out, bundle, f"/{isolated}")["statusCode"] == 404
    assert json.loads(invoke(out, isolated, f"/{isolated}")["body"]) == []

    explained = run("--explain", bundle)
    assert explained.returncode == 0, explained.stderr
    assert "required by catalog" in explained.stdout
    assert "listed in module config include" in explained.stdout
    assert "optional-addon" in explained.stdout.split("Excluded (")[1]

    (api / "pyproject.toml").write_text(
        pyproject + "\n[tool.chano]\ntree_shake = false\n"
    )
    unshaken = run()
    assert unshaken.returncode == 0, unshaken.stderr
    assert json.loads(invoke(out, isolated, f"/{isolated}")["body"]) == [
        "catalog",
        "optional_addon",
    ]
