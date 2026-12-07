from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec

from chano._errors import BuildFailedError, ProjectError
from chano._importcheck import ImportCheckError, _check_function_imports
from chano._manifest import MANIFEST_FILE
from chano._report import (
    FunctionExplanation,
    FunctionReport,
    _dir_size,
    _report_functions,
    explain_function,
)
from chano._store import StoreIndex, index_store
from chano._trace import (
    resolve_distributions,
    traced_project_files,
)
from chano._vendor import (
    ENTRYPOINT,
    ENTRYPOINT_MODULE,
    VENDOR_DIR,
    _install_dependencies,
)
from chano.build.artifacts import dump_json
from chano.build.entrypoints import ENTRYPOINT_SOURCE, HANDLER_MODULE, TRAMPOLINE_SOURCE
from chano.build.layout import validate_output_dir
from chano.build.names import check_function_file_collisions
from chano.build.spec import FunctionSpec
from chano.build.static import write_static
from chano.responses import ASSET_MANIFEST_FILE

if TYPE_CHECKING:
    from chano.build import BuildPlan


IGNORE = shutil.ignore_patterns(
    ".*",
    "__pycache__",
    "*.pyc",
    "node_modules",
    "uv.lock",
    "*.sqlite*",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.db-journal",
)
ROOT_IGNORE = frozenset({"dist", "tests"})


def _project_exclusions(plan: BuildPlan) -> set[Path]:
    """Skip build artifacts, assets and tests unless application code uses them."""
    root = plan.project_dir
    public = plan.public_dir if plan.public_dir is not None else root / "public"
    candidates = {root / name for name in ROOT_IGNORE}
    if public.is_relative_to(root):
        candidates.add(public)
    excluded = {path for path in candidates if not plan.app_dir.is_relative_to(path)}
    for spec in plan.functions:
        if not any(path.is_dir() for path in excluded):
            break
        imported = traced_project_files(spec, root)
        excluded = {
            path
            for path in excluded
            if not any(file.is_relative_to(path) for file in imported)
        }
    return excluded


def _project_ignore(
    plan: BuildPlan, work: Path
) -> Callable[[str, list[str]], set[str]]:
    excluded = _project_exclusions(plan)
    output_paths = (plan.output_dir.resolve(), work.resolve())
    app_path = plan.app_dir

    def ignore(src: str, names: list[str]) -> set[str]:
        directory = Path(src)
        ignored = {
            name
            for name in IGNORE(src, names)
            if not app_path.is_relative_to(directory / name)
        }
        ignored.update(path.name for path in excluded if directory == path.parent)
        resolved = directory.resolve()
        ignored.update(path.name for path in output_paths if resolved == path.parent)
        return ignored

    return ignore


def _link_distributions(
    store_dir: Path,
    vendor_dest: Path,
    distributions: tuple[str, ...],
    store: StoreIndex,
) -> None:
    """Hard-link every ``RECORD`` file and ``.dist-info`` directory for
    ``distributions`` from ``store_dir`` into ``vendor_dest``."""
    if not store_dir.is_dir():
        return
    vendor_dest.mkdir(parents=True, exist_ok=True)
    linked: set[str] = set()

    def link_file(rel: str) -> None:
        if rel in linked:
            return
        src = store_dir / rel
        if src.is_symlink():
            dest = vendor_dest / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(src), dest)
            linked.add(rel)
        elif src.is_file():
            dest = vendor_dest / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.link(src, dest)
            linked.add(rel)

    for name in distributions:
        dist = store.distributions.get(name)
        if dist is None:
            continue
        for rel in dist.files:
            link_file(rel)
        dist_info_dir = store_dir / dist.dist_info
        if dist_info_dir.is_dir():
            for root, _dirs, filenames in os.walk(dist_info_dir, followlinks=False):
                root_path = Path(root)
                for filename in filenames:
                    rel = (root_path / filename).relative_to(store_dir).as_posix()
                    link_file(rel)


def _project_module_hint(module: str | None, project_dir: Path) -> str | None:
    """Explain a failed import of a module the project itself provides, which
    no ``include`` setting can fix because it is not a distribution."""
    if not module:
        return None
    top = module.split(".", 1)[0]
    if (project_dir / f"{top}.py").is_file():
        source = f"{top}.py"
    elif (project_dir / top).is_dir():
        source = f"{top}/"
    else:
        return None
    return (
        f"`{top}` is this project's own {source}, which was not copied into "
        "the function. Functions leave out dotfiles, database files and the "
        "public assets and the root dist and tests directories unless a route "
        "imports them with an ordinary `import` statement."
    )


def _write_function(spec: FunctionSpec, shared: Path, functions_dir: Path) -> Path:
    func_dir = functions_dir / f"{spec.name}.func"
    func_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(shared, func_dir, copy_function=os.link)
    (func_dir / ENTRYPOINT).write_text(ENTRYPOINT_SOURCE, encoding="utf-8")
    with (func_dir / MANIFEST_FILE).open("x", encoding="utf-8") as manifest:
        manifest.write(dump_json(msgspec.to_builtins(spec.manifest), indent=2))
    for relative, content in spec.extra_files:
        path = func_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as body:
            body.write(content)
    (func_dir / ".vc-config.json").write_text(
        dump_json(spec.vc_config, indent=2), encoding="utf-8"
    )
    if spec.prerender_config is not None:
        prerender_path = functions_dir / f"{spec.name}.prerender-config.json"
        prerender_path.write_text(
            dump_json(spec.prerender_config, indent=2), encoding="utf-8"
        )
    return func_dir


def _resolve_explain_target(plan: BuildPlan, explain: str) -> str:
    """Prefer an emitted function name, then match a route directory under app/."""
    names = tuple(spec.name for spec in plan.functions)
    if explain in names:
        return explain
    normalized = explain.strip().removesuffix(".func")
    if normalized in names:
        return normalized
    for spec in plan.functions:
        for route in spec.routes:
            if (
                explain.strip()
                == route.file.parent.relative_to(plan.app_dir).as_posix()
            ):
                return spec.name
    available = ", ".join(names) if names else "(none)"
    raise ProjectError(
        f"unknown function {explain!r} for --explain; available functions: {available}"
    )


def emit_build(plan: BuildPlan, *, explain: str | None = None) -> Path:
    """Write ``plan`` to its output directory and return that path."""
    explain_target = (
        _resolve_explain_target(plan, explain) if explain is not None else None
    )
    output = plan.output_dir.resolve()
    validate_output_dir(output, plan.project_dir, plan.app_dir, plan.public_dir)
    check_function_file_collisions(plan.project_dir, plan.functions)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not output.is_dir():
        raise ProjectError(f"output path exists and is not a directory: {output}")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".chano-build-") as tmp:
        work = Path(tmp)
        staged = work / "output"
        staged.mkdir()
        _emit_staged(plan, staged, work, explain_target)
        previous = work / "previous"
        try:
            if output.exists():
                output.rename(previous)
            staged.rename(output)
        except BaseException:
            if previous.exists() and not output.exists():
                previous.rename(output)
            raise
    return output


def _emit_staged(
    plan: BuildPlan, output: Path, work: Path, explain_target: str | None
) -> None:
    func_dirs: list[tuple[str, Path]] = []
    explanation: FunctionExplanation | None = None
    shared = work / "shared"
    shutil.copytree(
        plan.project_dir,
        shared,
        ignore=_project_ignore(plan, work),
        ignore_dangling_symlinks=True,
    )
    for module in (ENTRYPOINT_MODULE, HANDLER_MODULE):
        for name in (f"{module}.py", module):
            if (shared / name).exists():
                raise ProjectError(
                    f"project path {name!r} is reserved for a generated handler"
                )
    (shared / f"{HANDLER_MODULE}.py").write_text(TRAMPOLINE_SOURCE, encoding="utf-8")
    manifest_dir = shared / plan.app_dir.relative_to(plan.project_dir).parent
    (manifest_dir / ASSET_MANIFEST_FILE).write_text(
        dump_json(dict(plan.asset_manifest), indent=2), encoding="utf-8"
    )
    store_dir = work / "store"
    if plan.dependency_store is not None:
        # Copied, not used in place: functions hard-link out of the store.
        shutil.copytree(plan.dependency_store, store_dir)
    else:
        _install_dependencies(
            plan.workspace_root,
            store_dir,
            plan.python,
            plan.platform,
            plan.package,
        )
    store = index_store(store_dir)
    all_distributions = tuple(store.distributions)
    reports: list[FunctionReport] = []
    for spec in plan.functions:
        missing_required = [
            dist
            for dist in spec.required_distributions
            if dist not in store.distributions
        ]
        if missing_required:
            names = ", ".join(repr(dist) for dist in missing_required)
            raise BuildFailedError(
                f"Function {spec.name!r} requires {names} in the build "
                "dependency store.",
                hint=(
                    "Add the missing package(s) to your project dependencies "
                    "(for example `vercel-queue`, `vercel-workflow`, or "
                    "`vercel>=0.10.0`)."
                ),
            )
        func_dir = _write_function(spec, shared, output / "functions")
        vendor_dest = func_dir / VENDOR_DIR
        if plan.config.tree_shake:
            distributions = resolve_distributions(
                spec, plan.project_dir, plan.config, store
            )
            _link_distributions(store_dir, vendor_dest, distributions, store)
        else:
            distributions = all_distributions
            if store_dir.is_dir():
                shutil.copytree(
                    store_dir,
                    vendor_dest,
                    copy_function=os.link,
                    dirs_exist_ok=True,
                )
        if spec.name == explain_target:
            explanation = explain_function(spec, plan.project_dir, plan.config, store)
        func_dirs.append((spec.name, func_dir))
        reports.append(
            FunctionReport(
                name=spec.name,
                size=_dir_size(func_dir),
                distributions=distributions,
            )
        )

    _report_functions(reports, store, route_map=plan.route_map, explanation=explanation)
    if plan.check_imports:
        try:
            _check_function_imports(
                plan.platform, plan.python, plan.workspace_root, func_dirs
            )
        except ImportCheckError as exc:
            hint = _project_module_hint(exc.module, plan.project_dir)
            if hint is None:
                raise
            raise ImportCheckError(str(exc), module=exc.module, hint=hint) from exc

    write_static(
        output / "static",
        plan.config.base_path,
        plan.public_dir,
        plan.static_files,
        plan.output_dir,
    )
    config_json: dict[str, object] = {"version": 3, "routes": list(plan.routes)}
    if plan.schedules:
        config_json["schedules"] = dict(plan.schedules)
    (output / "config.json").write_text(
        dump_json(config_json, indent=2), encoding="utf-8"
    )
