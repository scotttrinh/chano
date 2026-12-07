import json
import shutil
import sqlite3
import subprocess

import pytest

from chano import _vendor
from chano.build import build, emit_build, plan_build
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


def test_functions_ship_project_data_and_apply_ordered_excludes(
    tmp_path, isolated_project_imports, offline_build
):
    shipped = {
        "root-data.txt": "root data",
        "templates/receipt.txt": "Your receipt",
        "cache/archive.sqlite.backup": "data backup",
        "uv.lock": "version = 1",
        ".env.example": "TEMPLATE=1",
        "tests/fixtures/nested/shared.py": "ANSWER = 42",
        "dist/package.whl": "needed artifact",
        "app/nested/public/logo.txt": "nested public file",
        "assets/nested/visible.png": "kept image",
    }
    excluded = {
        ".env": "SECRET=value",
        ".gitignore": "root-data.txt",
        "app/nested/.env": "SECRET=value",
        "public/logo.txt": "static file",
        "tests/local_only.py": "",
        "assets/private.png": "private image",
        "assets/nested/private.png": "private image",
        "node_modules/ignored.js": "",
    }
    project = write_project(
        tmp_path / "project",
        {
            "pyproject.toml": """
                [tool.chano]
                exclude = [
                    "!.env.example", "!tests/fixtures/**", "!dist/",
                    "assets/**/*.png", "!/assets/nested/visible.png",
                ]
            """,
            "app/route.py": "def GET(): return 1",
            "app/other/route.py": "def GET(): return 2",
            **shipped,
            **excluded,
        },
    )
    db = project / "data.db"
    connection = sqlite3.connect(db)
    try:
        connection.execute("CREATE TABLE example (name TEXT)")
    finally:
        connection.close()
    (project / "empty/inner").mkdir(parents=True)
    (project / "dist/output").mkdir()
    (project / "dist/output/previous.txt").write_text("old output")
    plan = plan_build(project, output=project / "dist/output", **offline_build())
    files = {file.path: file for file in plan.payload}
    assert files["root-data.txt"].included and files["root-data.txt"].size == 9
    assert files[".env.example"].rule == "!.env.example"
    assert files["tests/fixtures/nested/shared.py"].rule == "!tests/fixtures/**"
    assert files["dist/package.whl"].rule == "!dist/"
    assert files["assets/nested/private.png"].rule == "assets/**/*.png"
    assert files["public/logo.txt"].rule == "/public/"
    assert files["dist/output/previous.txt"].rule == "build output"
    output = emit_build(plan)
    for name in ("index", "other"):
        function = output / "functions" / f"{name}.func"
        for path, content in shipped.items():
            assert (function / path).read_text() == content
        assert (function / "data.db").read_bytes() == db.read_bytes()
        assert not any((function / path).exists() for path in excluded)
        assert not (function / "dist/output").exists()
        assert not any(
            path.is_dir() and not any(path.iterdir()) for path in function.rglob("*")
        )


_RESTORED_TEST_FILES = {
    "tests/a.py": "!/tests/",
    "tests/fixtures/data.json": "!/tests/",
}
_STILL_EXCLUDED = {
    "tests/__pycache__/x.pyc": "*.pyc",
    "tests/__pycache__/opaque": "__pycache__",
    "tests/stale.pyc": "*.pyc",
    "data/.env": ".*",
    "data/__pycache__/y.pyc": "*.pyc",
}


@pytest.mark.slow
@pytest.mark.parametrize(
    ("patterns", "included", "excluded"),
    [
        pytest.param(
            ["!/tests/", "*.tmp", "data/", "!data/"],
            _RESTORED_TEST_FILES | {"data/a.txt": "!data/"},
            _STILL_EXCLUDED | {"tests/.env": ".*", "data/x.tmp": "*.tmp"},
            id="unanchored-directory-negation",
        ),
        pytest.param(
            ["!/tests/", "*.tmp", "!/data/"],
            _RESTORED_TEST_FILES | {"data/a.txt": "!/data/"},
            _STILL_EXCLUDED | {"tests/.env": ".*", "data/x.tmp": "*.tmp"},
            id="anchored-directory-negation",
        ),
        pytest.param(
            ["!/tests/", "*.tmp", "data/", "!data/", "!tests/.env", "!data/*.tmp"],
            _RESTORED_TEST_FILES
            | {
                "data/a.txt": "!data/",
                "tests/.env": "!tests/.env",
                "data/x.tmp": "!data/*.tmp",
            },
            _STILL_EXCLUDED,
            id="unanchored-directory-and-file-negations",
        ),
        pytest.param(
            ["!/tests/", "*.tmp", "!/data/", "!tests/.env", "!data/*.tmp"],
            _RESTORED_TEST_FILES
            | {
                "data/a.txt": "!/data/",
                "tests/.env": "!tests/.env",
                "data/x.tmp": "!data/*.tmp",
            },
            _STILL_EXCLUDED,
            id="anchored-directory-and-file-negations",
        ),
    ],
)
def test_directory_negation_keeps_descendant_exclusions(
    tmp_path, patterns, included, excluded
):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(REPO_ROOT / "packages/chano")
    project = write_project(
        tmp_path / "examples/service",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text()
            + f"\n[tool.chano]\nexclude = {json.dumps(patterns)}\n",
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "app/route.py": "def GET(): return 1",
            **dict.fromkeys(included | excluded, "project file"),
        },
    )
    result = subprocess.run(
        ["chano", "build", "--files", "--platform", "native", "--python", HOST_PYTHON],
        cwd=project,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    function = project / ".vercel/output/functions/index.func"
    lines = result.stdout.splitlines()
    for name, rule in included.items():
        assert (function / name).is_file()
        assert any(
            line.startswith(f"  included  {name}  ") and line.endswith(f"({rule})")
            for line in lines
        )
    for name, rule in excluded.items():
        assert not (function / name).exists()
        assert any(
            line.startswith(f"  excluded  {name}  ") and line.endswith(f"({rule})")
            for line in lines
        )


def test_large_project_file_warning_names_file_and_size(
    tmp_path, isolated_project_imports, offline_build
):
    project = write_project(
        tmp_path / "project",
        {"pyproject.toml": "", "app/route.py": "def GET(): return 1"},
    )
    with (project / "large.bin").open("wb") as file:
        file.truncate(11 * 1024 * 1024)
    with pytest.warns(UserWarning, match=r"large.bin.*11.0 MB.*every function"):
        output = build(project, **offline_build())
    assert (
        output / "functions/index.func/large.bin"
    ).stat().st_size == 11 * 1024 * 1024


@pytest.mark.parametrize("value", ['"*.db"', "[1]", '[""]', '["  "]'])
def test_build_rejects_invalid_project_exclude_patterns(tmp_path, value):
    project = write_project(
        tmp_path / "project",
        {
            "pyproject.toml": f"[tool.chano]\nexclude = {value}",
            "app/route.py": "def GET(): return 1",
        },
    )
    with pytest.raises(ValueError, match="exclude"):
        build(project)


@pytest.mark.parametrize(
    (
        "lock_packages",
        "runtime_version",
        "vercel_version",
        "runtime_source",
        "vercel_source",
    ),
    [
        ("", "0.26.0", "0.13.3", "chano release pin", "chano release pin"),
        (
            '[[package]]\nname = "vercel-runtime"\nversion = "0.24.0"\n',
            "0.24.0",
            "0.13.3",
            "uv.lock",
            "chano release pin",
        ),
        (
            '[[package]]\nname = "vercel"\nversion = "0.12.0"\n',
            "0.26.0",
            "0.12.0",
            "chano release pin",
            "uv.lock",
        ),
    ],
)
def test_build_installs_and_explains_runtime_pins_from_the_workspace_lock(
    tmp_path,
    isolated_project_imports,
    capsys,
    monkeypatch,
    lock_packages,
    runtime_version,
    vercel_version,
    runtime_source,
    vercel_source,
):
    workspace = write_project(
        tmp_path / "workspace",
        {
            "pyproject.toml": '[tool.uv.workspace]\nmembers = ["service"]',
            "uv.lock": "version = 1\n" + lock_packages,
            "service/pyproject.toml": (
                '[project]\nname = "service"\nversion = "0"\n'
                '[dependency-groups]\ndev = ["vercel-runtime", "vercel"]'
            ),
            "service/app/route.py": "def GET(): return 1",
        },
    )
    commands = []

    def run(command, cwd):
        assert cwd == workspace
        if command[:2] == ["uv", "export"]:
            assert "--no-dev" in command
        commands.append(command)

    monkeypatch.setattr(_vendor, "_run", run)
    build(workspace / "service", explain="index", check_imports=False)
    install = next(cmd for cmd in commands if cmd[:3] == ["uv", "pip", "install"])
    runtime = f"vercel-runtime=={runtime_version}"
    vercel = f"vercel=={vercel_version}"
    assert runtime in install and vercel in install
    output = capsys.readouterr().out
    assert f"{runtime} ({runtime_source})" in output
    assert f"{vercel} ({vercel_source})" in output
