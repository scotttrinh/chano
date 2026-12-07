from __future__ import annotations

import glob
import os
import re
import shutil
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from errno import ELOOP
from pathlib import Path

from chano._trace import traced_project_files
from chano.build.spec import FunctionSpec


@dataclass(frozen=True)
class PayloadFile:
    """Decision for a project file, with a POSIX path relative to the project."""

    path: str
    included: bool
    rule: str
    size: int


@dataclass(frozen=True)
class _Rule:
    text: str
    include: bool
    directories_only: bool
    anchored: bool
    match: re.Pattern[str]


def _compile_rule(text: str, *, literal: bool = False) -> _Rule:
    include = text.startswith("!")
    pattern = text[1:] if include else text
    directories_only = pattern.endswith("/")
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    pattern = pattern.strip("/")
    if literal:
        pattern = glob.escape(pattern)
    else:
        pattern = re.sub(r"\\(.)", lambda match: glob.escape(match[1]), pattern)
    return _Rule(
        text,
        include,
        directories_only,
        anchored,
        re.compile(
            glob.translate(pattern, recursive=True, include_hidden=True, seps="/")
        ),
    )


def _excluded_roots(
    project_dir: Path,
    app_dir: Path,
    public_dir: Path | None,
    functions: Sequence[FunctionSpec],
) -> tuple[Path, ...]:
    candidates = [project_dir / name for name in ("public", "dist", "tests")]
    if (
        public_dir is not None
        and public_dir.is_relative_to(project_dir)
        and public_dir not in candidates
    ):
        candidates.append(public_dir)
    excluded = [
        path
        for path in candidates
        if path.is_dir() and not app_dir.is_relative_to(path)
    ]
    for spec in functions:
        if not excluded:
            break
        imported = traced_project_files(spec, project_dir)
        excluded = [
            path
            for path in excluded
            if not any(file.is_relative_to(path) for file in imported)
        ]
    return tuple(excluded)


# @lat: [[build#Emit and route the artifacts]]
def plan_payload(
    project_dir: Path,
    app_dir: Path,
    public_dir: Path | None,
    output_dir: Path,
    functions: Sequence[FunctionSpec],
    exclude: tuple[str, ...],
) -> tuple[PayloadFile, ...]:
    roots = _excluded_roots(project_dir, app_dir, public_dir, functions)
    defaults = (
        *(
            _compile_rule(pattern)
            for pattern in (".*", "__pycache__", "*.pyc", "node_modules")
        ),
        *(
            _compile_rule(f"/{root.relative_to(project_dir).as_posix()}/", literal=True)
            for root in roots
        ),
    )
    rules = (
        *defaults,
        *(_compile_rule(pattern) for pattern in exclude if not pattern.startswith("#")),
    )
    output = output_dir.resolve()
    files: list[PayloadFile] = []
    ancestors: set[tuple[int, int]] = set()

    def walk(directory: Path, physical: Path, inherited: int) -> None:
        status = physical.stat()
        key = (status.st_dev, status.st_ino)
        if key in ancestors:
            return
        ancestors.add(key)
        # A restored directory supplies the fallback, not a cutoff for child rules.
        first_rule = (
            inherited + 1 if inherited >= 0 and not rules[inherited].include else 0
        )
        with os.scandir(directory) as entries:
            for entry in entries:
                source = Path(entry.path)
                path = source.relative_to(project_dir).as_posix()
                real = physical / entry.name
                try:
                    status = entry.stat()
                    if entry.is_symlink():
                        real = source.resolve()
                except FileNotFoundError:
                    files.append(
                        PayloadFile(
                            path,
                            False,
                            "missing symlink target",
                            entry.stat(follow_symlinks=False).st_size,
                        )
                    )
                    continue
                except OSError as exc:
                    if exc.errno != ELOOP:
                        raise
                    files.append(
                        PayloadFile(
                            path,
                            False,
                            "symlink cycle",
                            entry.stat(follow_symlinks=False).st_size,
                        )
                    )
                    continue

                is_dir = stat.S_ISDIR(status.st_mode)
                decision = inherited
                for index in range(first_rule, len(rules)):
                    rule = rules[index]
                    if rule.directories_only and not is_dir:
                        continue
                    if index < len(defaults) and app_dir.is_relative_to(source):
                        continue
                    if rule.match.fullmatch(path if rule.anchored else entry.name):
                        decision = index
                if is_dir:
                    walk(source, real, decision)
                    continue
                if source.is_relative_to(output) or real.is_relative_to(output):
                    included, reason = False, "build output"
                elif not stat.S_ISREG(status.st_mode):
                    included, reason = False, "not a regular file"
                elif decision < 0:
                    included, reason = True, "default include"
                else:
                    rule = rules[decision]
                    included, reason = rule.include, rule.text
                files.append(PayloadFile(path, included, reason, status.st_size))
        ancestors.remove(key)

    walk(project_dir, project_dir, -1)
    return tuple(sorted(files, key=lambda file: file.path))


def stage_payload(
    project_dir: Path, shared: Path, files: Sequence[PayloadFile]
) -> None:
    shared.mkdir()
    for file in files:
        if file.included:
            destination = shared / file.path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(project_dir / file.path, destination)
