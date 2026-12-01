import json
import re
import subprocess

import pytest

from chano import _report as report_module
from chano.build import build
from tests.helpers import (
    EXAMPLE,
    FULLSTACK,
    HOST_PYTHON,
    invoke,
    make_dist,
    write_project,
)


@pytest.mark.slow
def test_cli_builds_prefixed_workspace_service(tmp_path):
    out = tmp_path / "deploy"
    subprocess.run(
        [
            "chano",
            "build",
            "--platform",
            "native",
            "--python",
            HOST_PYTHON,
            "--output",
            str(out),
        ],
        cwd=FULLSTACK / "backend",
        check=True,
    )
    config = json.loads((out / "config.json").read_text())
    assert config["version"] == 3
    rewrites = config["routes"][config["routes"].index({"handle": "filesystem"}) + 1 :]
    dest = next(r["dest"] for r in rewrites if re.fullmatch(r["src"], "/api/items/42"))
    response = invoke(out, dest.lstrip("/"), "/api/items/42")
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"item_id": 42}
    assert invoke(out, dest.lstrip("/"), "/api/hello")["statusCode"] == 404

    docs = next(r["dest"] for r in rewrites if re.fullmatch(r["src"], "/api/docs"))
    assert '"/api/openapi.json"' in (out / "static" / docs.lstrip("/")).read_text()
    static = out / "static" / "api"
    assert (
        "/api/items/{item_id}"
        in json.loads((static / "openapi.json").read_bytes())["paths"]
    )
    assert (static / "hello.txt").read_bytes() == (
        FULLSTACK / "backend/public/hello.txt"
    ).read_bytes()


@pytest.mark.parametrize(
    "relative_output",
    [".", "..", "app", "app/out", "public", "public/out"],
    ids=["project-root", "parent-dir", "app", "inside-app", "public", "inside-public"],
)
def test_build_rejects_overlapping_output_directory(
    tmp_path, isolated_project_imports, relative_output
):
    project = tmp_path / "custom"
    write_project(
        project,
        {
            "pyproject.toml": '[project]\nname = "custom"\nversion = "0"\n',
            "app/route.py": "def GET():\n    return {'ok': True}\n",
            "public/hello.txt": "hi\n",
        },
    )
    bad = (project / relative_output).resolve()
    with pytest.raises(ValueError, match="output directory"):
        build(project, output=bad)
    assert (project / "app" / "route.py").is_file()
    assert (project / "public" / "hello.txt").is_file()


@pytest.mark.slow
def test_stale_lockfile_fails_build(tmp_path, isolated_project_imports):
    project = tmp_path / "stale"
    pyproject = (
        '[project]\nname = "stale"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\ndependencies = []\n'
    )
    write_project(
        project,
        {
            "pyproject.toml": pyproject,
            "app/route.py": "def GET():\n    return {'ok': True}\n",
        },
    )
    subprocess.run(["uv", "lock", "--quiet"], cwd=project, check=True)
    lock_before = (project / "uv.lock").read_text()

    # Drift pyproject.toml from uv.lock without re-locking.
    (project / "pyproject.toml").write_text(
        pyproject.replace("dependencies = []", 'dependencies = ["msgspec"]')
    )
    with pytest.raises(RuntimeError, match=r"uv\.lock"):
        build(project, platform=None, output=tmp_path / "out")
    assert (project / "uv.lock").read_text() == lock_before

    # Missing uv.lock also fails instead of resolving on the fly.
    (project / "uv.lock").unlink()
    with pytest.raises(RuntimeError, match=r"uv\.lock"):
        build(project, platform=None, output=tmp_path / "out2")


@pytest.mark.slow
def test_rebuild_preserves_nested_public_and_tests_modules(tmp_path):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(EXAMPLE.parents[1] / "packages/chano")
    project = write_project(
        tmp_path / "examples/service",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text(),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "app/public/route.py": (
                "from library.tests.greeting import VALUE\n"
                "def GET(): return {'greeting': VALUE}"
            ),
            "library/__init__.py": "",
            "library/tests/__init__.py": "",
            "library/tests/greeting.py": 'VALUE = "nested"',
            "library/old.txt": "banner",
            "tests/local_only.py": "",
            "app/.env": "LOCAL_ONLY=placeholder",
        },
    )
    (project / "public").symlink_to(project / "library")
    (project / "app/dangling").symlink_to(project / "missing")
    out = project / "dist/output"
    command = [
        "chano",
        "build",
        "--platform",
        "native",
        "--python",
        HOST_PYTHON,
        "--output",
        "dist/output",
    ]
    subprocess.run(command, cwd=project, check=True)
    metadata = [
        out / "config.json",
        out / "static/openapi.json",
        out / "functions/public.func/.vc-config.json",
    ]
    before = [path.read_bytes() for path in metadata]
    (project / "library/old.txt").rename(project / "library/new.txt")
    subprocess.run(command, cwd=project, check=True)
    assert [path.read_bytes() for path in metadata] == before
    assert not (out / "static/old.txt").exists()
    assert (out / "static/new.txt").read_text() == "banner"
    function = out / "functions/public.func"
    for excluded in ("dist/output", "public", "tests/local_only.py", "app/.env"):
        assert not (function / excluded).exists()
    assert json.loads(invoke(out, "public", "/public")["body"]) == {
        "greeting": "nested"
    }


def test_build_size_limits_identify_the_oversized_function_and_package(
    tmp_path, isolated_project_imports, stub_build_install, monkeypatch
):
    project = write_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/route.py": 'include = ["images"]\ndef GET(): return 1',
        },
    )
    stub_build_install(
        make_dist("images", "images", extra_files={"images/banner.jpg": "x" * 8192})
    )
    monkeypatch.setattr(report_module, "SIZE_WARN_BYTES", 4096)
    with pytest.warns(UserWarning, match="index.*warning threshold.*images"):
        build(project)
    monkeypatch.setattr(report_module, "SIZE_LIMIT_BYTES", 4096)
    with pytest.raises(RuntimeError, match="index.*limit.*images"):
        build(project)


@pytest.mark.parametrize(
    ("setting_line", "setting_name"),
    [
        ("max_duration = 30", "max_duration"),
        ("memory = 1024", "memory"),
        ("regions = ['iad1']", "regions"),
    ],
)
def test_build_bundle_route_config_conflict(
    tmp_path,
    isolated_project_imports: None,
    setting_line: str,
    setting_name: str,
):
    project = tmp_path / f"conflict_{setting_name}"
    write_project(
        project,
        {
            "pyproject.toml": '[project]\nname = "conflict"\nversion = "0"\n',
            "app/_console/boundary.py": (
                "from chano import Boundary\nboundary = Boundary(bundle=True)\n"
            ),
            "app/_console/bad/route.py": (
                f"{setting_line}\ndef GET():\n    return {{'ok': True}}\n"
            ),
        },
    )

    with pytest.raises(ValueError) as exc_info:
        build(project)
    msg = str(exc_info.value)
    assert setting_name in msg
    assert "Bundle(" in msg
    assert "isolate = True" in msg
    assert "route.py" in msg
