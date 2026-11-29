# First-Class HTMX Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Version control:** This repo uses Jujutsu (`jj`) with the Squash Workflow (see `.agents/skills/jujutsu/SKILL.md`). Keep a described task commit (`TASK`) beneath an undescribed scratch working child (`@`), and squash verified changes into `TASK`.

**Goal:** Set up a `uv` workspace containing `chano` and `chano-htmx`, add minimal HTMX-agnostic core affordances to `chano`, and implement the `chano-htmx` companion package with request helpers, HTML outcomes, fluent response headers, `HtmxRenderer`, content negotiation, error recovery, and nested `Boundary` layouts.

**Architecture:** `chano` core stays dependency-minimal (`msgspec>=0.22.0` only) and gains format-agnostic primitives: content-type-aware `Body` decoding (415), `Boundary.negotiate` with strict `Accept` enforcement (406), OpenAPI `Outcome.media_type` support, `[[tool.chano.assets]]` build/dev hooks + `static_url()`, and `prerender`/`revalidate` ISR build output. `chano-htmx` lives in `packages/chano-htmx` inside a `uv` workspace and layers `Htmx`, `HTMLOutcome`, `Fragment`/`OOB`, `HxHeaders`, `HtmxRenderer`, `negotiate`, `html_error_recover`, and `layout` on top of `chano`.

**Tech Stack:** Python `>=3.13`, `msgspec>=0.22.0`, `uv` workspaces, `hatchling`, `pytest`, `httpx`, `ruff`, `ty`, `lat`.

**Spec:** [htmx-spec.md](htmx-spec.md)

## Global Constraints

- `requires-python = ">=3.13"` across all workspace packages.
- `chano` core runtime dependencies remain `["msgspec>=0.22.0"]` only — never add HTML/templating libraries to `chano` core.
- `chano-htmx` depends only on `chano` (and `msgspec` transitively).
- Every task must pass `uv run pytest -m "not slow"`, `uv run ty check`, `uv run ruff check .`, and `uv run ruff format --check src tests packages`.
- Whenever behavior changes, update `lat.md/` and verify with `lat check`.

---

## File Structure

- **Workspace & packaging:**
  - Modify: `pyproject.toml` (add `[tool.uv.workspace]`, `[tool.uv.sources]`, pytest/ruff/ty coverage for `packages/chano-htmx`)
  - Create: `packages/chano-htmx/pyproject.toml`
  - Create: `packages/chano-htmx/src/chano_htmx/__init__.py`
  - Create: `packages/chano-htmx/src/chano_htmx/py.typed`
  - Create: `packages/chano-htmx/tests/test_smoke.py`
- **`chano` core:**
  - Modify: `src/chano/status.py`, `src/chano/__init__.py` (`NotAcceptable`, `UnsupportedMediaType`)
  - Modify: `src/chano/params.py` (content-type-aware `_decode_body`, `Body(media_types=...)`)
  - Modify: `src/chano/app.py` (`Negotiate`, `Boundary.negotiate`, `Chano` negotiation + strict `Accept` 406 check)
  - Modify: `src/chano/openapi.py` (`Outcome.media_type`, `application/x-www-form-urlencoded` body schema)
  - Modify: `src/chano/config.py`, `src/chano/build.py`, `src/chano/cli.py`, `src/chano/responses.py` (`[[tool.chano.assets]]`, `static_url()`, `prerender`, `revalidate` ISR)
  - Tests: `tests/test_params_form.py`, `tests/test_negotiate.py`, `tests/test_openapi_media_type.py`, `tests/test_assets_and_isr.py`
- **`chano-htmx` package:**
  - Create: `packages/chano-htmx/src/chano_htmx/request.py` (`Htmx`, `get_htmx`)
  - Create: `packages/chano-htmx/src/chano_htmx/responses.py` (`HTMLOutcome`, `Ok`, `Created`, `Accepted`, `Fragment`, `OOB`, `HxResponseHeaders`, `HxHeaders`, header helpers, `sse_fragment`)
  - Create: `packages/chano-htmx/src/chano_htmx/renderer.py` (`HtmxRenderer`)
  - Create: `packages/chano-htmx/src/chano_htmx/negotiate.py` (`negotiate`, `html_error_recover`)
  - Create: `packages/chano-htmx/src/chano_htmx/layout.py` (`layout`)
  - Tests: `packages/chano-htmx/tests/test_request.py`, `packages/chano-htmx/tests/test_responses.py`, `packages/chano-htmx/tests/test_renderer.py`, `packages/chano-htmx/tests/test_negotiate.py`, `packages/chano-htmx/tests/test_layout.py`

---

### Task 1: Set Up `uv` Workspace and `chano-htmx` Subpackage Scaffold

**Files:**
- Modify: `pyproject.toml:36-59`
- Create: `packages/chano-htmx/pyproject.toml`
- Create: `packages/chano-htmx/src/chano_htmx/__init__.py`
- Create: `packages/chano-htmx/src/chano_htmx/py.typed`
- Test: `packages/chano-htmx/tests/test_smoke.py`

**Interfaces:**
- Produces: `uv` workspace member `chano-htmx` at `packages/chano-htmx` importable as `chano_htmx` with `__version__: str`.

- [ ] **Step 1: Write the failing smoke test**

```python
# packages/chano-htmx/tests/test_smoke.py
def test_chano_htmx_imports_chano():
    import chano
    import chano_htmx

    assert chano_htmx.__version__ == "0.1.0"
    assert hasattr(chano, "Boundary")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest packages/chano-htmx/tests/test_smoke.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'chano_htmx'`.

- [ ] **Step 3: Configure root `pyproject.toml` and `packages/chano-htmx`**

Update `pyproject.toml` to add the `uv` workspace and include `packages/chano-htmx/tests` in `testpaths` and `chano-htmx` in `[dependency-groups].dev`:

```toml
# pyproject.toml (additions)
[tool.uv.workspace]
members = ["packages/*"]

[tool.uv.sources]
chano-htmx = { workspace = true }

[tool.pytest.ini_options]
testpaths = ["tests", "packages/chano-htmx/tests"]
```

Create `packages/chano-htmx/pyproject.toml`:

```toml
[project]
name = "chano-htmx"
version = "0.1.0"
description = "First-class HTMX support for Chano"
requires-python = ">=3.13"
dependencies = [
    "chano",
]

[tool.uv.sources]
chano = { workspace = true }

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/chano_htmx"]
```

Create `packages/chano-htmx/src/chano_htmx/__init__.py`:

```python
"""First-class HTMX support for Chano."""

__version__ = "0.1.0"

__all__ = ["__version__"]
```

Create an empty `packages/chano-htmx/src/chano_htmx/py.typed`.

- [ ] **Step 4: Sync workspace and run tests + static checks**

Run: `uv sync && uv run pytest packages/chano-htmx/tests/test_smoke.py -v && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj new -m "chore: set up uv workspace with packages/chano-htmx"
# (or squash from scratch child into the task commit)
jj squash --into @- --use-destination-message
```

---

### Task 2: `406`/`415` Status Failures & Content-Type-Aware `Body` Decoding (`chano` core)

**Files:**
- Modify: `src/chano/status.py:80-122`
- Modify: `src/chano/__init__.py`
- Modify: `src/chano/params.py:528-545`
- Test: `tests/test_params_form.py`

**Interfaces:**
- Consumes: `Failure` in `src/chano/responses.py`.
- Produces:
  - `NotAcceptable` (`status = 406`) and `UnsupportedMediaType` (`status = 415`) in `src/chano/status.py` and `chano`.
  - `_decode_body(raw: bytes, annotation: Any, errors: list[dict[str, Any]], *, adapter: Any = None, content_type: str | None = None, allowed_media_types: tuple[str, ...] | None = None) -> Any` in `src/chano/params.py`.
  - `Body(..., media_types: Sequence[str] | None = None)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_params_form.py
from typing import Annotated

import msgspec
from chano import Body, Chano, Request
from chano.responses import Response


class TodoIn(msgspec.Struct):
    title: str
    priority: int = 1
    done: bool = False
    tags: list[str] = []


async def test_form_urlencoded_body_decodes_scalars_lists_and_coerces():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", "POST", create)
    client = TestClient(app)  # use repo's ASGI test helper
    res = await client.post(
        "/todos",
        content=b"title=Buy+milk&priority=3&done=true&tags=home&tags=errand",
        headers={"content-type": "application/x-www-form-urlencoded; charset=utf-8"},
    )
    assert res.status_code == 200
    assert res.json() == {
        "title": "Buy milk",
        "priority": 3,
        "done": True,
        "tags": ["home", "errand"],
    }


async def test_unsupported_content_type_returns_415():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", "POST", create)
    res = await client.post(
        "/todos",
        content=b"<todo><title>x</title></todo>",
        headers={"content-type": "application/xml"},
    )
    assert res.status_code == 415
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_params_form.py -v`
Expected: FAIL with `422` (JSON decode error) instead of `200`/`415`.

- [ ] **Step 3: Implement `NotAcceptable`, `UnsupportedMediaType`, and form decoding**

In `src/chano/status.py`:

```python
class NotAcceptable[T = ErrorDetail](Failure[T]):
    status = 406


class UnsupportedMediaType[T = ErrorDetail](Failure[T]):
    status = 415
```

Export both in `src/chano/status.py:__all__` and `src/chano/__init__.py`.

In `src/chano/params.py`:
- Strip parameters from `Content-Type` (`media_type = raw_ct.split(";", 1)[0].strip().lower()`).
- Treat absent `Content-Type` or `"application/json"` as JSON.
- On `"application/x-www-form-urlencoded"`, decode UTF-8 and call `urllib.parse.parse_qs(text, keep_blank_values=True)`. Inspect the target type's fields (`msgspec.structs.fields(annotation)` or Pydantic `model_fields` / dict): fields typed as `list`/`Sequence`/`set`/`tuple` receive the full list, scalar fields receive `values[-1]`. Convert via `msgspec.convert(data, annotation, strict=False)` (or Pydantic `validate_python(..., strict=False)`).
- On any other `Content-Type` (or one excluded by `Body(media_types=...)`), raise `UnsupportedMediaType(f"Unsupported media type: {media_type}")`.

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest tests/test_params_form.py tests/ -m "not slow" && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 3: Response `negotiate` Hook & Strict `Accept` Enforcement (`chano` core)

**Files:**
- Modify: `src/chano/app.py:47-60, 480-495`
- Modify: `src/chano/__init__.py`
- Test: `tests/test_negotiate.py`

**Interfaces:**
- Consumes: `NotAcceptable` from `src/chano/status.py`, `Outcome` / `Failure` / `Response` / `JSONResponse` from `src/chano/responses.py`.
- Produces:
  - `Negotiate = Callable[[Request, Any], Response | Awaitable[Response] | None]` exported from `chano.app` and `chano`.
  - `Boundary(..., negotiate: Sequence[Negotiate] = ())`.
  - `Chano(..., negotiate: Sequence[Negotiate] = ())`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_negotiate.py
import msgspec
from chano import Boundary, Chano, OK, Request
from chano.responses import HTMLResponse, Response


class Item(msgspec.Struct):
    name: str


async def test_negotiate_leaf_to_root_and_outcome_content_preserved():
    seen: list[str] = []

    def root_neg(req: Request, result: object) -> Response | None:
        seen.append("root")
        return None

    def leaf_neg(req: Request, result: object) -> Response | None:
        seen.append("leaf")
        if isinstance(result, OK) and isinstance(result.content, Item):
            return HTMLResponse(f"<p>{result.content.name}</p>", status_code=result.status_code)
        return None

    app = Chano(negotiate=(root_neg,))
    # Mount route under leaf Boundary(negotiate=(leaf_neg,))
    # Assert seen == ["leaf"] and response is 200 text/html "<p>widget</p>"


async def test_strict_accept_returns_406_when_json_excluded():
    app = Chano()

    async def get_item() -> Item:
        return Item(name="widget")

    app.add_route("/item", "GET", get_item)
    res = await client.get("/item", headers={"accept": "application/xml"})
    assert res.status_code == 406
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_negotiate.py -v`
Expected: FAIL (`TypeError: Boundary.__init__() got an unexpected keyword argument 'negotiate'` / `200` instead of `406`).

- [ ] **Step 3: Implement `Negotiate`, `Boundary.negotiate`, and strict `Accept` checking**

In `src/chano/app.py`:
- Add `Negotiate = Callable[[Request, Any], Response | Awaitable[Response] | None]`.
- Add `negotiate: Sequence[Negotiate] = ()` to `Boundary` (normalized to `tuple` in `__post_init__`) and `Chano.__init__`.
- In endpoint execution:
  1. `if isinstance(result, Failure): raise result`
  2. Run `negotiate` hooks from leaf `Boundary` to root, then `Chano.negotiate`; first hook returning a non-`None` `Response` (awaiting if awaitable) wins.
  3. Fallback: `result` if `isinstance(result, Response)` else `JSONResponse(result)`.
  4. Check `request.headers.get("accept")`: if present and non-empty, parse media ranges and `q` values; if no range with `q > 0` matches `response.media_type` (`*/*`, `type/*`, or exact `type/subtype`), raise `NotAcceptable(...)` so it flows through `Boundary.recover`.

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest tests/test_negotiate.py tests/ -m "not slow" && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 4: OpenAPI `Outcome.media_type` & Form Request Body Support (`chano` core)

**Files:**
- Modify: `src/chano/openapi.py`
- Test: `tests/test_openapi_media_type.py`

**Interfaces:**
- Consumes: `Outcome.media_type` from `src/chano/responses.py` and `Body.media_types` from `src/chano/params.py`.
- Produces: OpenAPI response `content[media_type]` for non-JSON `Outcome` subclasses and `application/x-www-form-urlencoded` requestBody entries for `Body` parameters.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_openapi_media_type.py
from typing import Annotated

import msgspec
from chano import Body, Chano, Outcome


class HtmlOk[T](Outcome[T]):
    status = 200
    media_type = "text/html"


class TodoIn(msgspec.Struct):
    title: str


def test_openapi_emits_outcome_media_type_and_form_body():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> HtmlOk[TodoIn]:
        return HtmlOk(body)

    app.add_route("/todos", "POST", create)
    spec = app.openapi()
    op = spec["paths"]["/todos"]["post"]
    assert "application/json" in op["requestBody"]["content"]
    assert "application/x-www-form-urlencoded" in op["requestBody"]["content"]
    assert "text/html" in op["responses"]["200"]["content"]
    assert op["responses"]["200"]["content"]["text/html"] == {
        "schema": {"type": "string"}
    }
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_openapi_media_type.py -v`
Expected: FAIL (`"text/html"` missing from `responses["200"]["content"]` and `"application/x-www-form-urlencoded"` missing from `requestBody["content"]`).

- [ ] **Step 3: Update `src/chano/openapi.py`**

- When inspecting `Outcome` return annotations, read `outcome_cls.media_type`. If `media_type != "application/json"`, emit `content[media_type] = {"schema": {"type": "string"}}` instead of JSON schema.
- When building `requestBody["content"]` for a `Body` parameter, emit schemas for `body.media_types or ("application/json", "application/x-www-form-urlencoded")`.

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest tests/test_openapi_media_type.py tests/ -m "not slow" && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 5: Build-Time Asset Hooks (`[[tool.chano.assets]]`) & `static_url()` (`chano` core)

**Files:**
- Modify: `src/chano/config.py:80-130`
- Modify: `src/chano/build.py`
- Modify: `src/chano/cli.py`
- Modify: `src/chano/responses.py`
- Modify: `src/chano/__init__.py`
- Test: `tests/test_assets_and_isr.py`

**Interfaces:**
- Produces:
  - `AssetConfig(msgspec.Struct, frozen=True)` (`build: str`, `dev: str | None = None`) and `ChanoConfig.assets: tuple[AssetConfig, ...] = ()`.
  - `static_url(path: str, *, base_path: str = "", public_dir: str | Path | None = "public", hash: bool = True) -> str` exported from `chano.responses` and `chano`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_assets_and_isr.py
from pathlib import Path

from chano.config import load_config
from chano.responses import static_url


def test_assets_config_parses_and_static_url_hashes(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        '[[tool.chano.assets]]\nbuild = "echo ok"\ndev = "echo watch"\n'
    )
    cfg = load_config(tmp_path / "pyproject.toml")
    assert len(cfg.assets) == 1
    assert cfg.assets[0].build == "echo ok"
    assert cfg.assets[0].dev == "echo watch"

    public = tmp_path / "public"
    public.mkdir()
    (public / "app.css").write_text("body { color: red; }")
    url = static_url("/app.css", base_path="/web", public_dir=public)
    assert url.startswith("/web/app.css?v=")
    assert len(url.split("?v=")[1]) == 8
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_assets_and_isr.py -v`
Expected: FAIL (`ImportError: cannot import name 'static_url'` / `ChanoConfig` has no `assets`).

- [ ] **Step 3: Implement `AssetConfig`, asset hooks in `build.py`/`cli.py`, and `static_url`**

- In `src/chano/config.py`: add `AssetConfig` (`forbid_unknown_fields=True`), parse `[[tool.chano.assets]]`, validate `build` is non-empty string.
- In `src/chano/build.py`: before copying `public/` to `.vercel/output/static/<base_path>/`, run each `asset.build` command with `subprocess.run(..., shell=True, cwd=project_dir, check=True)`.
- In `src/chano/cli.py`: in `chano dev`, spawn each `asset.dev` with `subprocess.Popen(..., shell=True, cwd=project_dir)` and terminate them in `finally`.
- In `src/chano/responses.py`: implement `static_url(path, *, base_path="", public_dir="public", hash=True)` computing `hashlib.sha256(file.read_bytes()).hexdigest()[:8]` when the file exists.

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest tests/test_assets_and_isr.py tests/ -m "not slow" && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 6: Static Prerendering (`prerender = True`) & ISR (`revalidate`) (`chano` core)

**Files:**
- Modify: `src/chano/build.py`
- Modify: `tests/test_assets_and_isr.py`

**Interfaces:**
- Produces: Build-time recognition of module-level `prerender: bool = True` and `revalidate: int | float` (+ optional `bypass_token: str`) in `route.py` modules, emitting static files under `.vercel/output/static/` or `<route>.prerender-config.json` in `.vercel/output/functions/`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_assets_and_isr.py (append)
import json
from chano.build import build


def test_prerender_and_isr_build_outputs(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "isr-demo"\nversion = "0.1.0"\n')
    app_dir = tmp_path / "app"
    (app_dir / "about").mkdir(parents=True)
    (app_dir / "about" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "prerender = True\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<h1>About</h1>')\n"
    )
    (app_dir / "posts").mkdir(parents=True)
    (app_dir / "posts" / "route.py").write_text(
        "from chano.responses import HTMLResponse\n"
        "revalidate = 60\n"
        "async def GET() -> HTMLResponse:\n"
        "    return HTMLResponse('<h1>Posts</h1>')\n"
    )

    out = tmp_path / ".vercel" / "output"
    build(tmp_path, output_dir=out, vendor=False)
    assert (out / "static" / "about.html").read_text() == "<h1>About</h1>"
    isr_cfg = json.loads((out / "functions" / "posts.prerender-config.json").read_text())
    assert isr_cfg["expiration"] == 60
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_assets_and_isr.py::test_prerender_and_isr_build_outputs -v`
Expected: FAIL (`FileNotFoundError` for `static/about.html` and `posts.prerender-config.json`).

- [ ] **Step 3: Implement `prerender` and `revalidate` in `src/chano/build.py`**

- Read `prerender`, `revalidate`, and `bypass_token` metadata during route discovery/planning.
- For `prerender = True` (`GET` routes without dynamic path params): invoke the route through the ASGI app at build time and emit the resulting body to `static/<prefix><route_path>.html` (or `index.html` for `/`) when `text/html`, or `<route_path>.json` when `application/json`, with a rewrite if needed, and skip emitting a serverless function for a `GET`-only prerendered route.
- For `revalidate = <seconds>`: emit `<function_base>.prerender-config.json` with `{"expiration": revalidate}` (and `"bypassToken": bypass_token` when provided).

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest tests/test_assets_and_isr.py tests/ -m "not slow" && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 7: `chano-htmx` Request Primitives (`Htmx`, `get_htmx`, `url()`)

**Files:**
- Create: `packages/chano-htmx/src/chano_htmx/request.py`
- Modify: `packages/chano-htmx/src/chano_htmx/__init__.py`
- Test: `packages/chano-htmx/tests/test_request.py`

**Interfaces:**
- Consumes: `Request` from `chano.requests`.
- Produces:
  - `Htmx(msgspec.Struct, frozen=True)` with fields `request: bool`, `request_type: Literal["partial", "full"] | None`, `boosted: bool`, `history_restore: bool`, `target: str | None`, `source: str | None`, `current_url: str | None`, `base_path: str = ""`, property `is_partial: bool`, and method `url(self, path: str) -> str`.
  - `get_htmx(request: Request) -> Htmx`.

- [ ] **Step 1: Write the failing test**

```python
# packages/chano-htmx/tests/test_request.py
from chano.requests import Request
from chano_htmx.request import Htmx, get_htmx


def _make_request(headers: dict[str, str], root_path: str = "") -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": root_path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    return Request(scope)


def test_get_htmx_parses_headers_and_builds_base_path_urls():
    req = _make_request(
        {
            "HX-Request": "true",
            "HX-Boosted": "true",
            "HX-Target": "todo-list",
            "HX-Trigger": "add-btn",
        },
        root_path="/web",
    )
    hx = get_htmx(req)
    assert isinstance(hx, Htmx)
    assert hx.request is True
    assert hx.boosted is True
    assert hx.history_restore is False
    assert hx.target == "todo-list"
    assert hx.trigger == "add-btn"
    assert hx.url("/todos/1") == "/web/todos/1"
    assert hx.url("/") == "/web/"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest packages/chano-htmx/tests/test_request.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'chano_htmx.request'`.

- [ ] **Step 3: Implement `packages/chano-htmx/src/chano_htmx/request.py`**

```python
from __future__ import annotations

import msgspec
from chano.requests import Request


class Htmx(msgspec.Struct, frozen=True):
    """Typed HTMX request headers and base-path-aware URL helper."""

    request: bool = False
    boosted: bool = False
    history_restore: bool = False
    target: str | None = None
    trigger: str | None = None
    trigger_name: str | None = None
    current_url: str | None = None
    prompt: str | None = None
    base_path: str = ""

    def url(self, path: str) -> str:
        clean = "/" + path.lstrip("/")
        if not self.base_path:
            return clean
        return f"{self.base_path.rstrip('/')}{clean}"


def get_htmx(request: Request) -> Htmx:
    """Extract HTMX headers from the incoming request for ``Depends(get_htmx)``."""
    h = request.headers
    return Htmx(
        request=h.get("hx-request") == "true",
        boosted=h.get("hx-boosted") == "true",
        history_restore=h.get("hx-history-restore-request") == "true",
        target=h.get("hx-target"),
        trigger=h.get("hx-trigger"),
        trigger_name=h.get("hx-trigger-name"),
        current_url=h.get("hx-current-url"),
        prompt=h.get("hx-prompt"),
        base_path=request.base_path,
    )
```

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest packages/chano-htmx/tests/test_request.py -v && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 8: `HTMLOutcome`, `Fragment`, `OOB`, `HxHeaders` Builder, and `sse_fragment`

**Files:**
- Create: `packages/chano-htmx/src/chano_htmx/responses.py`
- Modify: `packages/chano-htmx/src/chano_htmx/__init__.py`
- Test: `packages/chano-htmx/tests/test_responses.py`

**Interfaces:**
- Consumes: `Outcome`, `ServerSentEvent` from `chano.responses`.
- Produces:
  - `HTMLOutcome[T](Outcome[T])`, `Ok[T]`, `Created[T]`, `Accepted[T]` (`media_type = "text/html"`).
  - `Fragment(*parts: Any)`, `Partial(content: Any, *, target: str | None = None, id: str | None = None, swap: str | None = None)`, `OOB(content: Any, *, swap: str = "outerHTML", target: str | None = None)`.
  - `HxResponseHeaders(TypedDict, total=False)` and `HxHeaders(dict[str, str])` fluent builder (`trigger`, `retarget`, `reswap`, `reselect`, `redirect`, `refresh`, `push_url`, `replace_url`, `location`, `build()`).
  - Standalone helpers `hx_trigger(...)`, `hx_redirect(...)`, `hx_refresh()`, `hx_retarget(...)`, `hx_reswap(...)`, `hx_push_url(...)`.
  - `sse_fragment(event: str, data: Any, *, renderer: RendererProtocol | None = None, id: str | None = None, retry: int | None = None) -> ServerSentEvent` and `async_sse_fragment(...)`.

- [ ] **Step 1: Write the failing test**

```python
# packages/chano-htmx/tests/test_responses.py
from chano_htmx.responses import (
    Created,
    Fragment,
    HxHeaders,
    HxResponseHeaders,
    OOB,
    Ok,
    hx_trigger,
    sse_fragment,
)


class SafeHtml:
    def __init__(self, raw: str) -> None:
        self._raw = raw

    def __html__(self) -> str:
        return self._raw


def test_hx_headers_builder_and_typed_dict():
    headers: HxResponseHeaders = (
        HxHeaders()
        .trigger("todo-created", {"id": 1})
        .retarget("#list")
        .reswap("beforeend")
        .build()
    )
    assert headers["HX-Trigger"] == '{"todo-created":{"id":1}}'
    assert headers["HX-Retarget"] == "#list"
    assert headers["HX-Reswap"] == "beforeend"
    assert hx_trigger("saved") == {"HX-Trigger": "saved"}


def test_fragment_oob_and_html_outcome():
    frag = Fragment(SafeHtml("<li>1</li>"), OOB(SafeHtml("<span>2</span>"), target="#count"))
    res = Ok(frag).render()
    assert res.status_code == 200
    assert res.media_type == "text/html"
    assert b"<li>1</li>" in res.body
    assert b'hx-swap-oob="outerHTML:#count"' in res.body

    created = Created("<script>alert(1)</script>").render()
    assert created.status_code == 201
    assert b"&lt;script&gt;" in created.body


def test_sse_fragment_formats_event():
    ev = sse_fragment("todo", SafeHtml("<li>new</li>"), id="42")
    assert ev.event == "todo"
    assert ev.id == "42"
    assert ev.data == "<li>new</li>"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest packages/chano-htmx/tests/test_responses.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'chano_htmx.responses'`.

- [ ] **Step 3: Implement `packages/chano-htmx/src/chano_htmx/responses.py`**

Implement `HxResponseHeaders`, `HxHeaders`, standalone header helpers, `Fragment`, `OOB` (injecting `hx-swap-oob` on the root element or wrapping in `<div hx-swap-oob="...">` when needed), `HTMLOutcome[T]` / `Ok` / `Created` / `Accepted` (HTML-escaping plain `str`, honoring `__html__()`), and `sse_fragment`.

- [ ] **Step 4: Run tests and static checks**

Run: `uv run pytest packages/chano-htmx/tests/test_responses.py -v && uv run ty check && uv run ruff check .`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 9: `HtmxRenderer`, `negotiate`, `html_error_recover`, and Nested `layout`

**Files:**
- Create: `packages/chano-htmx/src/chano_htmx/renderer.py`
- Create: `packages/chano-htmx/src/chano_htmx/negotiate.py`
- Create: `packages/chano-htmx/src/chano_htmx/layout.py`
- Modify: `packages/chano-htmx/src/chano_htmx/__init__.py`
- Test: `packages/chano-htmx/tests/test_renderer.py`
- Test: `packages/chano-htmx/tests/test_negotiate.py`
- Test: `packages/chano-htmx/tests/test_layout.py`

**Interfaces:**
- Consumes: `Outcome`, `Failure`, `Response`, `HTMLResponse`, `JSONResponse`, `StreamingResponse`, `SSEResponse` from `chano.responses`; `RequestValidationError` from `chano.exceptions`; `NotAcceptable` from `chano.status`; `Boundary`, `Chano`, `Wrap` from `chano.app`.
- Produces:
  - `HtmxRenderer` with `register(type_or_origin)`, `async render(value: Any) -> str`, `async render_response(value: Any, *, status_code: int = 200, headers: Mapping[str, str] | None = None) -> HTMLResponse`.
  - `negotiate(renderer: HtmxRenderer, *, layout: Callable[[str, Request], str | Awaitable[str]] | None = None) -> Negotiate`.
  - `html_error_recover(renderer: HtmxRenderer, *, validation_status: int = 422) -> Recover`.
  - `layout(fn: Callable[[str, Request], str | Awaitable[str]], *, target: str | None = None) -> Wrap`.

- [ ] **Step 1: Write the failing tests**

```python
# packages/chano-htmx/tests/test_renderer.py
import msgspec
from chano_htmx.renderer import HtmxRenderer


class Todo(msgspec.Struct):
    title: str


async def test_renderer_registry_html_protocol_and_escape():
    renderer = HtmxRenderer()

    @renderer.register(Todo)
    def render_todo(todo: Todo) -> str:
        return f"<li>{todo.title}</li>"

    assert await renderer.render(Todo(title="Ship")) == "<li>Ship</li>"
    assert await renderer.render("<b>x</b>") == "&lt;b&gt;x&lt;/b&gt;"
```

```python
# packages/chano-htmx/tests/test_negotiate.py
import msgspec
from chano import Boundary, Chano, OK
from chano_htmx import HtmxRenderer, html_error_recover, negotiate


class Todo(msgspec.Struct):
    title: str


async def test_negotiate_matrix_and_vary_header():
    renderer = HtmxRenderer()

    @renderer.register(Todo)
    def render_todo(todo: Todo) -> str:
        return f"<li>{todo.title}</li>"

    app = Chano(
        negotiate=(negotiate(renderer, layout=lambda body, _req: f"<main>{body}</main>"),),
        recover=(html_error_recover(renderer),),
    )

    async def get_todo() -> OK[Todo]:
        return OK(Todo(title="Test"))

    app.add_route("/todo", "GET", get_todo)

    # 1. HX-Request: true -> fragment + Vary: HX-Request, Accept
    res_hx = await client.get("/todo", headers={"hx-request": "true"})
    assert res_hx.status_code == 200
    assert res_hx.text == "<li>Test</li>"
    assert res_hx.headers["vary"] == "HX-Request, Accept"

    # 2. Accept: text/html -> layout-wrapped + Vary: HX-Request, Accept
    res_html = await client.get("/todo", headers={"accept": "text/html"})
    assert res_html.status_code == 200
    assert res_html.text == "<main><li>Test</li></main>"

    # 3. Accept: application/json -> JSON + Vary: HX-Request, Accept
    res_json = await client.get("/todo", headers={"accept": "application/json"})
    assert res_json.status_code == 200
    assert res_json.json() == {"title": "Test"}

    # 4. Accept: application/xml -> 406
    res_406 = await client.get("/todo", headers={"accept": "application/xml"})
    assert res_406.status_code == 406
```

```python
# packages/chano-htmx/tests/test_layout.py
from chano import Boundary, Chano
from chano.responses import HTMLResponse, JSONResponse
from chano_htmx.layout import layout


async def test_nested_layouts_direct_boosted_targeted_and_passthrough():
    # Root Boundary(wrap=(layout(lambda body, _req: f"<html>{body}</html>"),))
    # Child Boundary(wrap=(layout(lambda body, _req: f"<section id='dash'>{body}</section>", target="#dash"),))
    res_direct = await client.get("/dash/stats")
    assert res_direct.text == "<html><section id='dash'><p>ok</p></section></html>"

    res_partial = await client.get(
        "/dash/stats", headers={"hx-request": "true", "hx-target": "#dash"}
    )
    assert res_partial.text == "<section id='dash'><p>ok</p></section>"

    res_frag = await client.get(
        "/dash/stats", headers={"hx-request": "true", "hx-target": "#other"}
    )
    assert res_frag.text == "<p>ok</p>"

    res_boosted = await client.get(
        "/dash/stats", headers={"hx-request": "true", "hx-boosted": "true"}
    )
    assert res_boosted.text == "<html><section id='dash'><p>ok</p></section></html>"

    res_json = await client.get("/dash/json")
    assert res_json.headers["content-type"].startswith("application/json")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest packages/chano-htmx/tests/test_renderer.py packages/chano-htmx/tests/test_negotiate.py packages/chano-htmx/tests/test_layout.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `renderer.py`, `negotiate.py`, and `layout.py` and re-export in `__init__.py`**

- `HtmxRenderer`: lookup exact type then generic origin (e.g. `list[Todo]`) in registry, await if coroutine, else check `hasattr(v, "__html__")`, else `html.escape(str(v))`. Handle `Fragment` and `OOB` recursively.
- `negotiate(renderer, *, layout=None)`: unwrap `Outcome.content` preserving `status_code` and `headers`, set `Vary: HX-Request, Accept`, dispatch on `HX-Request == "true"`, `Accept` containing `text/html`, `Accept` containing `application/json` or `*/*`, else raise `NotAcceptable`.
- `html_error_recover(renderer, *, validation_status=422)`: only intercept when `HX-Request == "true"` or `Accept` prefers `text/html`; return `None` otherwise.
- `layout(fn, *, target=None)`: wrap only `Response` with `media_type == "text/html"`, skipping `StreamingResponse`, `SSEResponse`, `204`/`304`, `HX-Redirect`, `HX-Location`. Track layout depth / stop condition on `request` state so `HX-Target == target` stops wrapping above that layout, `HX-Request` without matching target skips all layouts, and `HX-Boosted: true` wraps to root.

- [ ] **Step 4: Run all tests and static checks**

Run: `uv run pytest -m "not slow" && uv run ty check && uv run ruff check . && uv run ruff format --check src tests packages`
Expected: PASS

- [ ] **Step 5: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```

---

### Task 10: Update `lat.md/` & Final Verification

**Files:**
- Modify: `lat.md/responses.md`, `lat.md/config.md`, `lat.md/overview.md`, `lat.md/tests.md` (as needed)

- [ ] **Step 1: Update `lat.md/` to reflect shipped core affordances and `chano-htmx` tests**
- [ ] **Step 2: Run full verification suite**

Run:
```sh
uv run pytest
uv run ty check
uv run ruff check .
uv run ruff format --check src tests examples site/build.py packages
lat check
```
Expected: All pass with 0 errors.

- [ ] **Step 3: Squash into task commit (`jj`)**

```sh
jj squash --into TASK --use-destination-message
```
