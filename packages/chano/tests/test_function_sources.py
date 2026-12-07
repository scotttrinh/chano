import json
import shutil
import subprocess

import pytest

from chano.build import build
from tests.helpers import EXAMPLE, HOST_PYTHON, REPO_ROOT, invoke, write_project
from tests.helpers import project as make_project


@pytest.mark.slow
def test_path_dependencies_are_imported_from_the_built_function(
    tmp_path, isolated_project_imports
):
    workspace = write_project(
        tmp_path / "workspace",
        {
            "pyproject.toml": """[tool.uv.workspace]
members = ["service", "packages/*"]

[tool.uv.sources]
chano = { workspace = true }
chano-htmx = { workspace = true }
""",
            "service/pyproject.toml": """[project]
name = "service"
version = "0.0.1"
requires-python = ">=3.13"
dependencies = ["chano-htmx"]
""",
            "service/app/route.py": """from pathlib import Path
import chano
import chano_htmx

def GET():
    vendor = Path(__file__).resolve().parents[1] / '_vendor'
    return [Path(mod.__file__).resolve().is_relative_to(vendor)
            for mod in (chano, chano_htmx)]
""",
        },
    )
    for package in ("chano", "chano-htmx"):
        src = REPO_ROOT / "packages" / package
        dst = workspace / "packages" / package
        shutil.copytree(src / "src", dst / "src")
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copyfile(src / name, dst / name)
    subprocess.run(["uv", "lock", "--python", HOST_PYTHON], cwd=workspace, check=True)
    output = build(
        workspace / "service",
        platform=None,
        python=HOST_PYTHON,
        output=tmp_path / "output",
    )
    workspace.rename(tmp_path / "disconnected-sources")
    response = invoke(output, "index", "/")
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == [True, True]


@pytest.mark.slow
def test_project_index_can_be_imported_by_deployed_routes(
    tmp_path, isolated_project_imports
):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(REPO_ROOT / "packages/chano")
    project = write_project(
        tmp_path / "examples/service",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text(),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "index.py": 'GREETING = "from project index"',
            "app/route.py": "from index import GREETING\ndef GET(): return GREETING",
        },
    )
    output = build(
        project, platform=None, python=HOST_PYTHON, output=tmp_path / "output"
    )
    response = invoke(output, "index", "/")
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == "from project index"


@pytest.mark.parametrize(
    "name",
    [
        "_chano_entrypoint.py",
        "_chano_entrypoint/__init__.py",
        "_chano_function.json",
        "vc__handler__python.py",
    ],
)
def test_generated_function_file_conflicts_fail_without_overwriting_source(
    tmp_path, isolated_project_imports, offline_build, name
):
    project = write_project(
        tmp_path / "project",
        {
            "pyproject.toml": '[project]\nname = "demo"\nversion = "0"',
            "app/route.py": "def GET(): return 1",
            name: "VALUE = 42",
        },
    )
    with pytest.raises(ValueError, match="reserved"):
        build(project, output=tmp_path / "output", **offline_build())
    assert (project / name).read_text() == "VALUE = 42"


def test_snapshot_directory_is_reserved_only_when_snapshots_are_emitted(
    tmp_path, isolated_project_imports, offline_build
):
    source = "user data"
    project = write_project(
        tmp_path / "project",
        {
            "pyproject.toml": "",
            "app/route.py": "def GET(): return 1",
            "_chano_snapshots/0.body": source,
        },
    )
    output = build(project, **offline_build())
    assert (
        output / "functions/index.func/_chano_snapshots/0.body"
    ).read_text() == source

    make_project(
        project,
        {
            "app/about/route.py": """
                from chano import Prerender, RouteConfig, represent_html

                route = RouteConfig(cache=Prerender())

                @represent_html(lambda text: f"<p>{text}</p>")
                def GET(): return "about"
            """,
        },
    )
    with pytest.raises(ValueError, match=r"_chano_snapshots.*reserved"):
        build(project, **offline_build())
    assert (project / "_chano_snapshots/0.body").read_text() == source
    assert (
        output / "functions/index.func/_chano_snapshots/0.body"
    ).read_text() == source


def test_function_source_excludes_local_database_and_build_artifacts(
    tmp_path, isolated_project_imports, offline_build
):
    artifacts = [
        "pulse.db",
        "pulse.db-wal",
        "pulse.db-shm",
        "cache/session.sqlite",
        "cache/session.sqlite3-journal",
        "cache/archive.sqlite.backup",
        "dist/package.whl",
    ]
    project = write_project(
        tmp_path / "project",
        {
            "pyproject.toml": '[project]\nname = "demo"\nversion = "0"',
            "app/route.py": "def GET(): return 1",
            "app/other/route.py": "def GET(): return 2",
            "templates/receipt.txt": "Your receipt",
            **dict.fromkeys(artifacts, "local state"),
        },
    )
    output = build(project, output=tmp_path / "output", **offline_build())
    for name in ("index", "other"):
        function = output / "functions" / f"{name}.func"
        assert (function / "templates/receipt.txt").read_text() == "Your receipt"
        assert not any((function / path).exists() for path in artifacts)
