from __future__ import annotations

import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from chano import create_app
from tests.helpers import (
    EXAMPLE,
    PREFIXED_FILES,
    make_client,
    write_project,
)

sys.dont_write_bytecode = True

_INSTALLED_ROOTS = tuple(
    {
        *(Path(sysconfig.get_path(k)).resolve() for k in ("stdlib", "platstdlib")),
        *(
            Path(p).resolve()
            for p in sys.path
            if p and Path(p).name in ("site-packages", "dist-packages")
        ),
    }
)


def _is_under_installed_roots(path_str: str) -> bool:
    path = Path(path_str).resolve()
    return any(path.is_relative_to(root) for root in _INSTALLED_ROOTS)


def _is_installed_module(mod: object) -> bool:
    spec = getattr(mod, "__spec__", None)
    if spec is None:
        return False
    if spec.origin in ("built-in", "frozen"):
        return True
    if spec.has_location and isinstance(spec.origin, str):
        return _is_under_installed_roots(spec.origin)
    if spec.submodule_search_locations:
        paths = list(spec.submodule_search_locations)
        return bool(paths) and all(_is_under_installed_roots(p) for p in paths)
    return False


def _isolated_project_imports():
    """Undo the imports a test project makes, so the next project starts clean.

    Loading a project puts its directory on ``sys.path`` and imports modules
    with names every test project shares (``app``, ``app.route``, ...). Left in
    place, a later test would get this project's cached modules instead of its
    own. On teardown this restores ``sys.path`` and evicts every module that
    was imported or replaced during the test, except installed ones (stdlib
    and site-packages), which are safe and expensive to re-import.

    Request ``isolated_project_imports`` in any test that loads or builds a
    project written to a temporary directory; ``isolated_module_imports`` is
    the same cleanup run once per test module.
    """
    before_path = list(sys.path)
    before_modules = dict(sys.modules)
    try:
        yield
    finally:
        # Classify before mutating sys.path or sys.modules: namespace packages
        # evaluate submodule_search_locations dynamically via their parent.
        to_evict = [
            name
            for name, mod in list(sys.modules.items())
            if (name not in before_modules or mod is not before_modules[name])
            and not _is_installed_module(mod)
        ]
        sys.path[:] = before_path
        for name in to_evict:
            sys.modules.pop(name, None)


isolated_project_imports = pytest.fixture(_isolated_project_imports)
isolated_module_imports = pytest.fixture(scope="module")(_isolated_project_imports)


@pytest.fixture
def offline_build(
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[..., dict[str, Any]]:
    """Build options that vendor fake dependencies instead of running uv.

    ``offline_build(store_files)`` writes ``store_files`` (see ``make_dist``)
    to a fresh directory and returns keyword arguments for ``build`` or
    ``plan_build``: that directory as ``dependency_store``, and
    ``check_imports=False`` because fake distributions cannot be imported.
    Called with no files, the build vendors nothing.

        out = build(project, **offline_build(make_dist("images", "images")))

    Use it for tests about what the build emits. Tests that invoke the built
    function need real dependencies: leave these options out and mark the test
    ``slow``.
    """

    def options(store_files: dict[str, str] | None = None) -> dict[str, Any]:
        store = tmp_path_factory.mktemp("dependency-store")
        write_project(store, store_files or {})
        return {"dependency_store": store, "check_imports": False}

    return options


@pytest.fixture
def worker_broker(monkeypatch: pytest.MonkeyPatch):
    """An in-process Vercel Queues broker that deployed worker apps answer to.

    Send with ``worker_broker.get_async_client()``, then post each delivery
    from ``worker_broker.iter_push_deliveries(topic, consumer)`` to the worker
    app, as the platform would. The clock is manual: advance it with
    ``worker_broker.server.shift(seconds)`` to reach a retry.
    """
    import vercel.queue as vq
    from vercel.queue.embedded import create_embedded_queue_app

    broker = create_embedded_queue_app(manual_clock=True)
    # The runtime has no broker argument; point its real accept/ack client in-process.
    monkeypatch.setattr(
        vq, "accept_and_handle", broker.get_async_client().accept_and_handle
    )
    return broker


@pytest.fixture
def workflow_data_dir(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Give the Workflow SDK a private local data directory for this test.

    Sets ``WORKFLOW_LOCAL_DATA_DIR`` to a fresh directory outside the project,
    so runs do not leak between tests or into a build, and clears
    ``WORKFLOW_SEQUENTIAL_REPLAYS`` so the developer's shell cannot change the
    emitted triggers. A test that wants sequential replays sets it itself.
    """
    data_dir = tmp_path_factory.mktemp("workflow-data")
    monkeypatch.setenv("WORKFLOW_LOCAL_DATA_DIR", str(data_dir))
    monkeypatch.delenv("WORKFLOW_SEQUENTIAL_REPLAYS", raising=False)
    return data_dir


@pytest.fixture(scope="module")
def example_app():
    return create_app(EXAMPLE / "app", public_dir=EXAMPLE / "public")


@pytest.fixture(scope="module")
def client(example_app):
    return make_client(example_app)


@pytest.fixture(scope="module")
def prefixed_project(tmp_path_factory: pytest.TempPathFactory):
    project = tmp_path_factory.mktemp("prefixed")
    write_project(project, PREFIXED_FILES)
    return project
