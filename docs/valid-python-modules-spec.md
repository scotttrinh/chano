# Valid Python Module Directories in `app/`

**Date:** 2026-12-01 (revises the 2026-11-30 draft)
**Status:** Draft spec and plan. Awaiting approval before implementation.
**Compatibility:** None. Replaces `(group)`, `[param]`, `[...path]`, and non-identifier static folder names (`status.json`, `sign-in`) outright, with no fallback or shims.

## Goal

Make every directory under `app/` a valid Python module identifier so route modules can colocate views, schemas, and helpers beside `route.py` and import them with standard relative imports (`from .views import ...`, `from ..views import ...`), with no `__init__.py` required.

The same modules must be importable by their real name (`from app._console.incidents.views import ...`) from tests and scripts, and that must be the same module object the running app uses.

## What changed from the first draft

- Dynamic and catch-all segments can be written in the directory name (`incident_id_`, `path__`). `Boundary(segment=...)` remains as the explicit form and the escape hatch.
- Discovery imports `boundary.py`. The AST extraction and the literal-only rule are gone.
- Deployed functions no longer run discovery. `chano build` writes each function's resolved routes into its entrypoint.
- Route modules load under their real package name (`app.…`), not a synthetic hashed package.
- New discovery errors: duplicate URLs, module/directory name collisions, ambiguous underscore shapes.
- The tooling claim is narrowed to what was measured, with required settings listed.

## Empirically verified

Probed with `ty 0.0.104` in this workspace and with `ty 0.0.112`, pyright, mypy, ruff, and pytest in a scratch project shaped like the example tree in section 4:

| Tool | Identifier-only tree | `(group)/[param]` tree |
| --- | --- | --- |
| ty | relative imports resolve, no `__init__.py` | `import-not-found`, even with `__init__.py` everywhere |
| pyright | resolves | resolves |
| mypy | resolves only with `--explicit-package-bases`; otherwise "Duplicate module named `route`" | fails either way |
| ruff | clean by default; `INP001` on every file if the `INP` rules are selected | not run |
| pytest, colocated test using `from .views` | fails by default; passes with `--import-mode=importlib -o consider_namespace_packages=true` | not run |

Also verified:

- `incident_id_/` and `path__/` directories resolve in ty, mypy (`--explicit-package-bases`), and Python.
- A root package registered in `sys.modules` with `__path__ = [app_dir]` is enough for `importlib.import_module` to resolve the whole chain, share module identity between routes, and honour a user-added `__init__.py`.
- Loading under a synthetic package name (`_chano_app_<hash>.…`) while the project root is on `sys.path` gives two module objects for one file, with separate state.
- `incidents/views.py` beside `incidents/views/route.py` fails to import: "`…views` is not a package".
- Chano's static dependency tracer (`packages/chano/src/chano/_trace.py`) already resolves relative imports against the file's directory on disk.

Not prototyped: the entrypoint manifest in section 2.

---

## 1. Directory and routing conventions

Every directory under `app/` along the path to a `route.py`, `boundary.py`, `queue.py`, or `schedule.py` must be a valid, non-keyword Python identifier (`part.isidentifier() and not keyword.iskeyword(part)`). Discovery ignores `.`-prefixed directories and `__pycache__`. The app directory's own name must also be an identifier.

### 1.1 What a directory name means

Classification, checked in this order:

| Directory name | Kind | URL segment | Regex | Rank | Function segment |
| --- | --- | --- | --- | --- | --- |
| `_name` | route group | none | none | none | none |
| `name__` | catch-all | `{name:path}` | `(.+)` | `2` | `[...name]` |
| `name_` | dynamic | `{name}` | `([^/]+)` | `1` | `[name]` |
| `name` | literal | `name` | `re.escape(name)` | `0` | `name` |

`name` is the directory name with the marker removed. It must be a valid, non-keyword identifier that neither starts nor ends with `_`. Inner underscores are ordinary (`sla_check`, `a__b` are literals).

Rejected with `ValueError` at discovery:

- `_` alone, and any name starting with `__`.
- A leading and a trailing marker together (`_x_`, `_x__`).
- Three or more trailing underscores (`x___`).
- A marker whose `name` is a keyword (`class_`, `import__`). The message says to rename the folder and declare `segment="class"` or `segment="{class_id}"`.
- Legacy names (`(group)`, `[param]`, `[...path]`, `status.json`, `sign-in`). The message points to the table above and to `Boundary(segment=...)`.

Route groups are omitted from `url_path` and `route.function`, as `(group)` was, for routes, queues, and schedules alike.

### 1.2 Explicit segments: `Boundary(segment=...)`

A directory's `boundary.py` may declare its URL segment:

```python
# app/sign_in/boundary.py
from chano import Boundary

boundary = Boundary(segment="sign-in")
```

```python
# app/status_json/boundary.py
boundary = Boundary(segment="status.json")
```

```python
# app/_console/incidents/detail/boundary.py: explicit style for a dynamic segment
boundary = Boundary(segment="{incident_id}")
```

Grammar:

| `segment` | Kind | Function segment |
| --- | --- | --- |
| `"{param}"` | dynamic | `[param]` |
| `"{param:path}"` | catch-all | `[...param]` |
| anything else | literal | the literal |

**A marked name is always true; only an unmarked name can be overridden.**

| Directory | Explicit `segment` |
| --- | --- |
| literal (`detail`, `sign_in`) | any valid segment |
| `incident_id_` | allowed only if exactly `"{incident_id}"` |
| `path__` | allowed only if exactly `"{path:path}"` |
| `_console` | not allowed |
| `app/` itself | not allowed (use `base_path` in `[tool.chano]`) |

Any other combination raises `ValueError` naming the directory, the implied segment, and the declared one.

Rules:

- `segment` lives on `boundary.py` only, never `route.py`, so child routes inherit it whether or not the directory has its own `route.py`.
- `segment` is not inherited. It describes its own directory only.
- `param` in `"{param}"` and `"{param:path}"` must be a valid, non-keyword identifier. Partial-segment templates (`"prefix-{id}"`, `"{id}.json"`) and other converters (`"{id:int}"`) are rejected.
- A literal segment must match `[A-Za-z0-9._~-]+` and must not be `.` or `..`.
- `Boundary.__post_init__` validates the grammar, so direct construction fails fast. The name/segment agreement is checked at discovery.
- Literal URL segments that collide with a marker need the explicit form: `/_health` is `health/` with `segment="_health"`.
- A `segment` in a directory with no routes beneath it is unused and not an error.

### 1.3 Discovery checks

Discovery raises `ValueError` for:

- **Duplicate URLs.** Two routes whose `url_path` is equal after resolving names and segments, or that differ only in parameter names (`/items/{id}` and `/items/{item_id}`). The message lists both files.
- **Module/directory collisions.** A directory containing both `x.py` and `x/` where `x/` is on a discovered path. Python can only import one of them.
- **Queues and schedules under a dynamic or catch-all directory**, by name or by `segment` (the existing invariant).

Queue and schedule names are built from directory names with groups omitted. A literal `segment` does not change them.

Discovery warns (does not fail) when a literal directory is named exactly like a parameter of a handler beneath it, with no such parameter in the URL. This catches `incident_id/` written for `incident_id_/`.

### 1.4 Where discovery runs

`discover_routes` and `discover_app_files` import every `boundary.py` on a discovered path to read `segment`. They run only in `chano build`, `chano dev`, `create_app`, and tests, where every dependency is installed. `create_app` already imports every boundary through `_add_route`, so dev behaviour does not change.

Deployed functions never call discovery. See section 2.

---

## 2. Build-resolved entrypoints

Today each generated entrypoint passes a function name to `create_route_app`, which re-runs `discover_routes` over the whole `app/` tree at cold start and keeps the matching route. With `segment` declared in `boundary.py`, that would mean importing sibling boundaries whose dependencies were tree-shaken out of the function.

Instead, `chano build` writes what it already resolved into each entrypoint:

```python
# generated index.py for one route function
import os

from chano.routing import create_resolved_app

app = create_resolved_app(
    os.path.join(os.path.dirname(__file__), "app"),
    routes=[
        {
            "url_path": "/incidents/{incident_id}",
            "function": "incidents/[incident_id]",
            "file": "_console/incidents/incident_id_/route.py",
            "boundaries": [
                "boundary.py",
                "_console/boundary.py",
            ],
        }
    ],
    base_path="",
    after_backend="wait_until",
)
```

- Paths are POSIX and relative to the app directory.
- `pattern` and `rank` are recomputed from `url_path`; they are not serialized.
- A bundle function gets the same call with several entries, in `discover_routes` order.
- The runtime rebuilds `Route` objects from the entries and registers them through the existing `_add_route`. It imports exactly the listed files and walks no directories.
- Queue and schedule entrypoints receive their file path and name the same way, and `create_queue_app` / `create_schedule_app` stop calling `discover_queues` / `discover_schedules` in deployed functions.
- `create_route_app(app_dir, function)` and `create_bundle_app(app_dir, functions)` keep their signatures as discovery-based wrappers for dev and tests.

Function naming is unchanged: `[param]` and `[...param]` in `route.function` regardless of which style declared the segment.

---

## 3. Colocated imports (`load_module`)

Today `load_module(path)` loads each file as a flat module `chano_routes._<sha1>` with no package behind it, so `from .views import ...` raises `ModuleNotFoundError`.

New behaviour, `load_module(path, *, app_dir)`:

- The package name is `app_dir.name` (normally `app`).
- If `sys.modules[<name>]` is missing, or its `__path__` is not exactly `[app_dir]`, every `<name>` and `<name>.*` entry is removed and a root module with `__path__ = [str(app_dir)]` is registered. An existing namespace package that already points at `app_dir` (a test imported `app` first) is reused.
- The file is imported with `importlib.import_module("<name>.<dotted relative path>")`. Intermediate packages are created by the import system, so a user-added `__init__.py` runs normally.
- A failed import removes that module's entry before re-raising, preserving the retry invariant.

What this gives:

- `from .views import ...` and `from ..views import ...` work in `route.py`, `boundary.py`, `queue.py`, `schedule.py`, and in colocated helpers.
- Routes that import the same colocated module share one module object.
- `import app._console.incidents.views` in a test or script is that same object, so monkeypatching it affects the running app.

Constraints:

- One app directory per package name per process. Loading a second project whose app directory has the same name evicts the first project's modules; apps created earlier keep working but must not load further modules. The test suite's `tmp_path` apps rely on this eviction.
- Paths outside any app directory (direct `load_module(path)` calls without `app_dir`) keep the current flat hashed loading and get no relative imports.

### Tooling settings

- **ty, pyright:** none.
- **mypy:** `explicit_package_bases = true` (and `namespace_packages`, on by default).
- **pytest, for tests colocated in `app/`:** `--import-mode=importlib` and `consider_namespace_packages = true`. Tests outside `app/` that import `app.…` need the project root on `pythonpath`.
- **ruff:** do not select `INP001` for `app/`, or add `__init__.py` files; both work.

`docs/guide.md` documents these.

---

## 4. Example tree (`htmx-incidents` shape)

```
app/
  boundary.py                    # root Boundary(recover=..., layouts=...)
  route.py
  views.py
  login/
    route.py
    views.py
  status/
    route.py
    views.py
  status_json/
    boundary.py                  # Boundary(segment="status.json")
    route.py
  _console/
    boundary.py                  # Boundary(guards=..., layouts=..., bundle=...)
    incidents/
      route.py                   # from .views import incidents_page, incident_row
      views.py
      incident_id_/              # /incidents/{incident_id}
        route.py                 # from .views import ...; from ..views import incident_row
        views.py
        updates/
          route.py               # from ..views import timeline_item
        stream/
          route.py               # from ..views import timeline_item
    services/
      route.py
      service_id_/
        route.py
  queues/notifications/queue.py
  schedules/sla_check/schedule.py
```

Docs and examples teach the name markers as the default and `Boundary(segment=...)` as the form for hyphens, dots, and collisions.

---

## 5. Decisions to confirm

1. **Hyphens.** Every hyphenated URL segment needs a `boundary.py`. Alternative: a `[tool.chano]` option that maps `_` to `-` in literal directory names. Spec currently has no such option.
2. **`chano routes` command** printing URL, function, and file for each route (the data is already in `BuildPlan.route_map`). It is the main guard against a missing trailing underscore. It is Phase 5 of the plan; drop it if unwanted.
3. **Real package name in `load_module`.** Section 3 trades cross-project isolation in one process for test/tool coherence. The alternative is the first draft's hashed synthetic root, which keeps isolation but gives every colocated module two identities.
4. **Queue and schedule names ignore literal `segment`.** Alternative: use the alias.
5. **Markers are always on.** A project using only explicit segments still cannot have a plain folder named `foo_` or `_foo` on a discovered path.

Settled in review: keep `[param]` / `[...param]` in function names; `"{path:path}"` as the catch-all syntax; an unused `segment` is not an error.

---

## 6. Implementation plan

See [valid-python-modules-plan.md](valid-python-modules-plan.md): five phases, with colocated imports and build-resolved entrypoints landing before the directory conventions change.
