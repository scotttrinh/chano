import base64
import json
import subprocess

import pytest

from chano import create_app
from tests.helpers import EXAMPLE, HOST_PYTHON, invoke, make_client
from tests.helpers import project as make_project

PNG = b"\x89PNG\r\n\x1a\n\x00\xff\xfe binary \r\n\xc3\x28"


@pytest.fixture
def service_project(tmp_path):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(EXAMPLE.parents[1] / "packages/chano")
    return make_project(
        tmp_path / "examples/service",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text(),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "app/route.py": """
                import dist

                def GET():
                    return {"value": dist.VALUE}
            """,
            "app/logo/route.py": f"""
                from chano import Prerender, Response, RouteConfig

                route = RouteConfig(cache=Prerender())

                def GET():
                    return Response({PNG!r}, media_type="image/png")
            """,
            "dist/__init__.py": 'VALUE = "from dist"',
            "tests/__init__.py": "",
            "tests/helpers.py": 'VALUE = "from tests"',
        },
    )


@pytest.mark.slow
def test_hidden_project_tests_import_gets_a_project_specific_hint(service_project):
    make_project(
        service_project,
        {
            "app/fixtures/route.py": """
                import importlib

                helpers = importlib.import_module("te" + "sts.helpers")

                def GET():
                    return helpers.VALUE
            """,
        },
    )
    out = service_project / ".vercel/output"
    hidden = subprocess.run(
        ["chano", "build", "--platform", "native", "--python", HOST_PYTHON],
        cwd=service_project,
        capture_output=True,
        text=True,
    )
    assert hidden.returncode == 1
    assert "Traceback" not in hidden.stderr
    error, hint = hidden.stderr.splitlines()[-2:]
    assert error.startswith("chano: error: Build-time import check failed")
    assert "missing module 'tests'" in error
    assert "`tests` is this project's own tests/" in hint
    assert "include" not in hidden.stderr
    assert not out.exists()


@pytest.mark.slow
def test_build_keeps_imported_root_packages_and_prerendered_bytes(
    service_project, isolated_project_imports
):
    subprocess.run(
        ["chano", "build", "--platform", "native", "--python", HOST_PYTHON],
        cwd=service_project,
        check=True,
    )
    out = service_project / ".vercel/output"
    function = out / "functions/index.func"
    assert (function / "dist/__init__.py").is_file()
    assert not (function / "tests").exists()
    assert json.loads(invoke(out, "index", "/")["body"]) == {"value": "from dist"}

    assert (out / "static/logo.png").read_bytes() == PNG
    assert not (out / "functions/logo.func").exists()
    routes = json.loads((out / "config.json").read_text())["routes"]
    assert {route.get("dest") for route in routes if route.get("src") == "^/logo$"} == {
        "/logo.png",
        "/_prerender",
    }
    # The snapshot function answers Accept values the edge rules pass on.
    negotiated = invoke(
        out, "_prerender", "/logo", headers={"accept": "application/*;q=0.8"}
    )
    assert negotiated["statusCode"] == 200
    assert base64.b64decode(negotiated["body"]) == PNG
    local = make_client(create_app(service_project / "app"))("GET", "/logo")
    assert (local.content, local.headers["content-type"]) == (PNG, "image/png")
