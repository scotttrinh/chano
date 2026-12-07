import subprocess

import pytest

from chano.build import build
from tests.helpers import EXAMPLE, HOST_PYTHON
from tests.helpers import project as make_project


@pytest.mark.slow
@pytest.mark.parametrize(
    ("failure", "diagnostic", "include_hint"),
    [
        pytest.param(
            'ImportError("plugin initialization failed")',
            "plugin initialization failed",
            True,
            id="import-error-without-module-name",
        ),
        pytest.param(
            'RuntimeError("plugin startup crashed")',
            "RuntimeError: plugin startup crashed",
            False,
            id="unexpected-startup-error",
        ),
    ],
)
def test_cli_reports_startup_failure_from_the_built_function(
    tmp_path, failure, diagnostic, include_hint
):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(EXAMPLE.parents[1] / "packages/chano")
    project = make_project(
        tmp_path / "examples/service",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text(),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "app/route.py": f"""
                import sys

                # Fail only when imported by the isolated deployment check.
                if sys.flags.no_site:
                    raise {failure}

                def GET():
                    return "ready"
            """,
        },
    )
    result = subprocess.run(
        ["chano", "build", "--platform", "native", "--python", HOST_PYTHON],
        cwd=project,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "Build-time import check failed for function 'index'" in result.stderr
    assert diagnostic in result.stderr
    assert "missing module" not in result.stderr
    assert ("[tool.chano] include" in result.stderr) is include_hint
    assert not (project / ".vercel/output").exists()


@pytest.mark.parametrize(
    ("platform", "python", "diagnostic"),
    [
        pytest.param(
            "aarch64-linux-android",
            HOST_PYTHON,
            "target platform 'aarch64-linux-android' does not match host",
            id="platform-mismatch",
        ),
        pytest.param(
            None,
            "999.0",
            "no Python 999.0 interpreter found via `uv python find 999.0`",
            id="interpreter-unavailable",
        ),
    ],
)
def test_build_publishes_functions_when_import_check_cannot_run(
    tmp_path,
    isolated_project_imports,
    offline_build,
    capsys,
    platform,
    python,
    diagnostic,
):
    project = make_project(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/route.py": """
                def GET():
                    return "ready"
            """,
        },
    )
    options = offline_build() | {"check_imports": True}
    out = build(project, platform=platform, python=python, **options)

    assert f"Skipping build-time import check: {diagnostic}" in capsys.readouterr().out
    assert (out / "config.json").is_file()
    assert (out / "functions/index.func/.vc-config.json").is_file()
