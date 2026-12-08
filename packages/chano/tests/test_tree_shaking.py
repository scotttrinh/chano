import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from chano import create_app
from chano._errors import BuildFailedError
from chano.build import build
from tests.helpers import HOST_PYTHON, invoke, make_client
from tests.helpers import project as make_project


def _write_workspace_pkg(
    workspace: Path,
    dist_name: str,
    module_name: str,
    source: str,
    *,
    deps: list[str] | None = None,
) -> None:
    dep_list = deps or []
    package = make_project(
        workspace / "packages" / dist_name,
        {
            "pyproject.toml": f"""
                [project]
                name = "{dist_name}"
                version = "0.1.0"
                requires-python = ">=3.13"
                dependencies = {json.dumps(dep_list)}

                [build-system]
                requires = ["hatchling"]
                build-backend = "hatchling.build"
            """,
            f"src/{module_name}/__init__.py": source,
        },
    )

    if dep_list:
        with (package / "pyproject.toml").open("a") as pyproject:
            pyproject.write("\n[tool.uv.sources]\n")
            for dep in dep_list:
                pyproject.write(f"{dep} = {{ workspace = true }}\n")


COMPUTED_PLUGIN_ROUTE = """
    from importlib import import_module

    from chano import RouteConfig

    route = RouteConfig(include={include})
    plugin = import_module("".join(["plug", "in"]))

    def GET(id: int):
        return {{"plugin": plugin.NAME, "id": id}}
"""


PLUGIN_INCLUDE = '["plugin"]'


def _dynamic_routes():
    routes = {}
    for name, imports, call in (
        ("qualified", "import importlib as loader", 'loader.import_module("plugin")'),
        ("alias", "from importlib import import_module as load", 'load(name="plugin")'),
        ("builtin", "from builtins import __import__ as load", 'load("plugin")'),
    ):
        routes[f"app/dynamic/{name}/route.py"] = f"""
            {imports}
            from importlib.util import find_spec

            from chano import RouteConfig

            route = RouteConfig(isolate=True)

            def GET():
                plugin = {call}
                return {{
                    "name": plugin.NAME,
                    "unused": find_spec("optional_addon") is not None,
                }}
        """
    return routes


@pytest.fixture
def tree_workspace(tmp_path):
    workspace = make_project(
        tmp_path,
        {
            "pyproject.toml": """
                [tool.uv.workspace]
                members = ["api", "packages/*"]
            """,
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
    api = make_project(
        workspace / "api",
        {
            "pyproject.toml": f"""
                [project]
                name = "api"
                version = "0.1.0"
                requires-python = ">=3.13"
                dependencies = [
                    "chano", "catalog", "plugin", "optional-addon", "envelope",
                ]

                [tool.uv.sources]
                chano = {{path = {json.dumps(str(chano))}, editable = true}}
                catalog = {{workspace = true}}
                plugin = {{workspace = true}}
                optional-addon = {{workspace = true}}
                envelope = {{workspace = true}}
            """,
            "app/boundary.py": """
                from datetime import timedelta

                from chano import Boundary, Bundle

                async def stamp(request, call_next):
                    from envelope import VALUE

                    response = await call_next(request)
                    response.headers["x-envelope"] = VALUE
                    return response

                settings = Bundle(timedelta(seconds=45), memory=1024, regions=["iad1"])
                boundary = Boundary(wrap=[stamp], bundle=settings)
            """,
            "app/items/new/views.py": "from catalog import NAME",
            "app/items/new/route.py": """
                from .views import NAME

                def GET():
                    return NAME
            """,
            "app/items/id_/route.py": COMPUTED_PLUGIN_ROUTE.format(
                include=PLUGIN_INCLUDE
            ),
            "app/public/__init__.py": """
                import catalog

                LABEL = catalog.NAME.upper()
            """,
            "app/public/route.py": """
                from chano import RouteConfig

                from . import LABEL

                route = RouteConfig(isolate=True)

                def GET():
                    return LABEL
            """,
            "app/other/boundary.py": """
                from chano import Boundary

                boundary = Boundary(segment="_bundles.func", bundle=False)
            """,
            "app/other/status/route.py": """
                from importlib.util import find_spec
                from typing import TYPE_CHECKING

                if TYPE_CHECKING:
                    import catalog

                def GET():
                    return [
                        name for name in ("catalog", "optional_addon")
                        if find_spec(name) is not None
                    ]
            """,
            **_dynamic_routes(),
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

    return api, out, run


def _destination(out, path):
    rewrites = json.loads((out / "config.json").read_text())["routes"]
    return next(
        rule["dest"].lstrip("/")
        for rule in rewrites
        if "src" in rule and re.fullmatch(rule["src"], path)
    )


@pytest.mark.slow
def test_cli_shakes_bundled_and_isolated_workspace_routes(tree_workspace):
    _, out, run = tree_workspace
    built = run()
    assert built.returncode == 0, built.stderr

    bundle = _destination(out, "/items/new")
    assert _destination(out, "/items/7") == bundle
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


@pytest.mark.slow
def test_cli_explains_untraced_computed_import_and_include_fixes_it(tree_workspace):
    api, out, run = tree_workspace
    make_project(
        api, {"app/items/id_/route.py": COMPUTED_PLUGIN_ROUTE.format(include="[]")}
    )
    missing = run()
    assert missing.returncode == 1
    assert "missing module 'plugin'" in missing.stderr, missing.stderr
    assert "[tool.chano] include" in missing.stderr
    assert not out.exists()

    make_project(
        api,
        {
            "app/items/id_/route.py": COMPUTED_PLUGIN_ROUTE.format(
                include=PLUGIN_INCLUDE
            )
        },
    )
    built = run()
    assert built.returncode == 0, built.stderr
    bundle = _destination(out, "/items/7")
    assert f"function {bundle!r}" in missing.stderr
    assert json.loads(invoke(out, bundle, "/items/7")["body"]) == {
        "plugin": "from plugin",
        "id": 7,
    }

    explained = run("--explain", bundle)
    assert explained.returncode == 0, explained.stderr
    assert "required by catalog" in explained.stdout
    assert "listed in module config include" in explained.stdout
    assert "optional-addon" in explained.stdout.split("Excluded (")[1]


@pytest.mark.slow
def test_literal_dynamic_imports_keep_only_the_needed_distribution(tree_workspace):
    _, out, run = tree_workspace
    built = run()
    assert built.returncode == 0, built.stderr
    for name in ("qualified", "alias", "builtin"):
        path = f"/dynamic/{name}"
        result = invoke(out, path.lstrip("/"), path)
        assert result["statusCode"] == 200, name
        assert json.loads(result["body"]) == {"name": "from plugin", "unused": False}


@pytest.mark.slow
def test_disabling_tree_shaking_keeps_unreferenced_workspace_packages(tree_workspace):
    api, out, run = tree_workspace
    with (api / "pyproject.toml").open("a") as pyproject:
        pyproject.write("\n[tool.chano]\ntree_shake = false\n")
    unshaken = run()
    assert unshaken.returncode == 0, unshaken.stderr
    path = "/_bundles.func/status"
    assert json.loads(invoke(out, path.lstrip("/"), path)["body"]) == [
        "catalog",
        "optional_addon",
    ]


def test_build_fails_when_a_multipart_route_has_no_parser_distribution(
    tmp_path, isolated_project_imports, offline_build
):
    project = make_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/route.py": """
                from typing import Annotated
                from chano import Body

                def POST(
                    data: Annotated[
                        dict[str, str], Body(media_types=("multipart/form-data",))
                    ],
                ):
                    return data
            """,
        },
    )
    with pytest.raises(BuildFailedError, match="requires 'python-multipart'") as exc:
        build(project, **offline_build())
    assert exc.value.hint == 'Install "chano[multipart]" as a project dependency.'


@pytest.mark.slow
def test_multipart_decoder_is_traced_and_works_in_dev_and_built_mode(
    tmp_path, isolated_project_imports
):
    chano = Path(__file__).resolve().parents[1]
    project = make_project(
        tmp_path,
        {
            "pyproject.toml": f"""
                [project]
                name = "uploads"
                version = "0.0.1"
                requires-python = ">=3.13"
                dependencies = ["chano[multipart]"]

                [tool.uv.sources]
                chano = {{path = {json.dumps(str(chano))}}}
            """,
            "app/upload/route.py": """
                from chano import Upload

                def POST(title: str, files: list[Upload]):
                    return {
                        "title": title, "files": [f.content.decode() for f in files],
                    }
            """,
            "app/plain/route.py": """
                from typing import Annotated
                from chano import Body, after

                def POST(data: Annotated[dict[str, str], Body()]):
                    after(lambda: None)
                    return data
            """,
            "app/bundled/boundary.py": """
                from chano import Boundary

                boundary = Boundary(bundle=True)
            """,
            "app/bundled/form/route.py": """
                from typing import Annotated
                from chano import Body

                def POST(
                    data: Annotated[
                        dict[str, str], Body(media_types=("multipart/form-data",))
                    ],
                ):
                    return data
            """,
            "app/bundled/plain/route.py": """
                from app.plain.route import POST
            """,
            "app/manual/route.py": """
                from chano.params import MultipartBodyDecoder

                def GET():
                    return MultipartBodyDecoder.media_type
            """,
        },
    )
    output = project / "output"
    subprocess.run(["uv", "lock", "--quiet"], cwd=project, check=True)
    command = [
        "chano",
        "build",
        "--platform",
        "native",
        "--python",
        HOST_PYTHON,
        "--output",
        str(output),
    ]
    explained = subprocess.run(
        [*command, "--explain", "manual"],
        cwd=project,
        capture_output=True,
        text=True,
    )
    assert explained.returncode == 0, explained.stderr
    assert re.search(r"python-multipart.*app/manual/route\.py", explained.stdout)
    explained = subprocess.run(
        [*command, "--explain", "upload"], cwd=project, capture_output=True, text=True
    )
    assert explained.returncode == 0, explained.stderr
    assert re.search(
        r"python-multipart.*required by multipart route.*app/upload/route\.py",
        explained.stdout,
    )
    built = subprocess.run(command, cwd=project, capture_output=True, text=True)
    assert built.returncode == 0, built.stderr

    def parser_in(function):
        return (
            output / "functions" / f"{function}.func" / "_vendor/python_multipart"
        ).is_dir()

    assert parser_in("upload")
    assert parser_in("_bundles/bundled")
    assert parser_in("manual")
    assert not parser_in("plain")

    dev = make_client(create_app(project / "app"))
    body = (
        '--example\r\nContent-Disposition: form-data; name="title"\r\n\r\nTea\r\n'
        '--example\r\nContent-Disposition: form-data; name="files"; filename="a"\r\n'
        "\r\na\r\n"
        '--example\r\nContent-Disposition: form-data; name="files"; filename="b"\r\n'
        "\r\nb\r\n--example--\r\n"
    )
    headers = {"content-type": "multipart/form-data; boundary=example"}
    for raw, status in [(body, 200), (body.removesuffix("--example--\r\n"), 422)]:
        local = dev("POST", "/upload", headers=headers, content=raw)
        prod = invoke(
            output, "upload", "/upload", method="POST", headers=headers, body=raw
        )
        assert local.status_code == prod["statusCode"] == status
        assert local.json() == json.loads(prod["body"])
        if status == 200:
            assert local.json() == {"title": "Tea", "files": ["a", "b"]}

    def files_schema(spec):
        content = spec["paths"]["/upload"]["post"]["requestBody"]["content"]
        return content["multipart/form-data"]["schema"]["properties"]["files"]

    local = files_schema(dev("GET", "/openapi.json").json())
    built = files_schema(json.loads((output / "static/openapi.json").read_bytes()))
    assert (
        local
        == built
        == {"type": "array", "items": {"type": "string", "format": "binary"}}
    )

    form = (
        '--example\r\nContent-Disposition: form-data; name="title"\r\n\r\nTea\r\n'
        "--example--\r\n"
    )
    for function, path, code in [
        ("_bundles/bundled", "/bundled/form", 200),
        ("_bundles/bundled", "/bundled/plain", 415),
        ("plain", "/plain", 415),
    ]:
        local = dev("POST", path, headers=headers, content=form)
        prod = invoke(output, function, path, method="POST", headers=headers, body=form)
        assert local.status_code == prod["statusCode"] == code
        assert local.json() == json.loads(prod["body"])
        if code == 200:
            assert local.json() == {"title": "Tea"}

    json_headers = {"content-type": "application/json"}
    data = '{"title":"Tea"}'
    local = dev("POST", "/plain", headers=json_headers, content=data)
    prod = invoke(
        output, "plain", "/plain", method="POST", headers=json_headers, body=data
    )
    assert local.status_code == prod["statusCode"] == 200
    assert local.json() == json.loads(prod["body"]) == {"title": "Tea"}

    for spec in [
        dev("GET", "/openapi.json").json(),
        json.loads((output / "static/openapi.json").read_bytes()),
    ]:
        for path in ("/plain", "/bundled/plain"):
            content = spec["paths"][path]["post"]["requestBody"]["content"]
            assert "multipart/form-data" not in content
