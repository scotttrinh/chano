# Release audit, 2 December 2026

This is a snapshot of where Chano stood on 2 December 2026, taken to answer two questions: is `main` ready to be cut as the next release, and is the project ready to show to colleagues who know FastAPI, Flask, and Django well?

It is a record of one moment and is not kept up to date. Fixes should cite the finding IDs below (for example "audit H1") instead of editing this file.

## What was audited

| Subject | State |
|---|---|
| `chano` | `main` at `6f7508559975`, `packages/chano`, pyproject version `1.0.0a2` |
| `chano-htmx` | same commit, `packages/chano-htmx`, version `0.1.0`, never published |
| Examples | `examples/hello`, `examples/fullstack`, `examples/htmx-incidents` ("Pulse") |
| Docs | `apps/site` (live at chanochano.com), the READMEs, and the former contents of `docs/` |
| `sqlstruct` | `github.com/scotttrinh/sqlstruct` at `cf28f17`, version `0.1.0`, published to PyPI on 24 November 2026 |

The last tag before this audit was `v1.0.0a2` (22 November 2026). File and line references are to the commits above. Core source paths are given relative to `packages/chano/src/`, so `chano/params.py` means `packages/chano/src/chano/params.py`.

## How it was done

The audit was run in one fx agent session. A lead agent ran the project's checks, read the code, and coordinated six review agents, each with one area: core HTTP, the application layer and HTMX, the build and platform, sqlstruct, packaging and release, and docs accuracy. Reviewers were told to reproduce anything they called a bug by running it. The lead then re-ran the most serious claims independently.

Each finding carries one of these marks, so a reader knows how far to trust it:

| Mark | Meaning |
|---|---|
| L | Reproduced by the lead by running code or fetching the live resource |
| A | Reproduced by a review agent by running code; the lead did not re-run it |
| S | Lead confirmed it by reading the source; the behaviour itself was reproduced by an agent |
| R | Read from source or docs only; not executed |

Severity uses three levels: **Blocker** (holds the release or the review round), **Fix** (fix before or shortly after the release), and **Note**.

### What was not tested

- No deployment to Vercel. Routing at the edge, ISR, queue and workflow delivery, and schedule triggers were checked only as build output, not on the platform.
- No browser run of Pulse. DOM swaps, the SSE reconnect loop, and Hyperscript behaviour were not exercised.
- No PostgreSQL or asyncpg for sqlstruct; SQLite only.
- No Windows, and no native-wheel matrix beyond `msgspec` loading in a Linux x86-64 container.
- PyPI trusted-publisher configuration for `chano-htmx` could not be checked from outside.

## Verdict

**No-go for cutting the release from `main` as it stood, and no-go for sending colleagues to the site as it stood.** The codebase itself is in good shape: the suite is green on three Python versions, and the simple examples behave identically in dev and as built functions. What blocks is a short list of things a reviewer hits in the first ten minutes.

- With blockers B1 to B5 fixed, the core package is ready for an alpha release and a review round.
- `chano-htmx` 0.1.0 should be held until B6 and B7 are fixed.
- Pulse should not be the showcase until B8 is fixed.
- `sqlstruct` should be presented as an experiment, not as the recommended data layer (see the sqlstruct section).

A release is itself part of the remedy. The docs describe `main`, while PyPI carries `1.0.0a2` from before most of the documented features existed, so today nobody can install what the docs describe.

## Baseline checks

All run on 2 December 2026 on macOS arm64 with uv 0.13.10.

| Check | Result | Mark |
|---|---|---|
| `uv run --locked --python 3.13 pytest -q` (clean throwaway env, CPython 3.13.9) | `452 passed in 52.14s` | L |
| `uv run ruff check .` | `All checks passed!` | L |
| `uv run ruff format --check packages examples apps/site/build.py` | `103 files already formatted` | L |
| `uv run ty check` | `All checks passed!` | L |
| `lat check` | `All checks passed` | L |
| CI on `main` | last eight runs succeeded; run `46791659453` passed 3.13, 3.14, 3.15.2, and zizmor | L, A |
| sqlstruct: `pytest`, `ruff check`, `ty check` | `5 passed`; both linters clean | L, A |

One local problem surfaced while running these. Both repositories pin `.python-version` to `3.15`, and the 3.15 installed on the audit machine was `3.15.0b2` from June. On that interpreter `uv run pytest` fails at import with `ModuleNotFoundError: No module named 'hypothesis._native'`, and SQLAlchemy 2.1.9 segfaults in `_cache_key_cy` on the first flush (a plain `DeclarativeBase` control crashes the same way, so it is not a sqlstruct defect). sqlstruct's `tests/conftest.py:17–34` works around the segfault by forcing SQLAlchemy's pure-Python modules, which keeps its tests green while the runtime still crashes. CI uses 3.15.2 and is unaffected. (L, A)

## Blockers

**B1. The documented install gets the wrong package.** (L, A)
PyPI's stable `chano` is still `0.1.0`, a placeholder whose summary is "A tiny Python library that never gives you up". `1.0.0a1` and `1.0.0a2` are pre-releases, so installers skip them by default. The getting-started guide's `dependencies = ["chano"]` (`apps/site/content/guides/getting-started.md:33–52`) therefore installs the placeholder: `uv sync` warns that `chano==0.1.0` has no `dev` extra, and `uv run chano dev` exits 0 with no output and no server. No page mentions pre-release installation.

**B2. The landing page shows directory names the framework rejects.** (L)
`apps/site/build.py:282` renders `app/api/items/[item_id]/route.py` and `:354` renders `app/(admin)/boundary.py`. Both are live on chanochano.com, and both now fail with `ValueError: invalid directory name`. The current names are `item_id_` and `_admin`. The routing reference page is correct.

**B3. `main` still carries an already-published version.** (A)
`packages/chano/pyproject.toml:3` says `1.0.0a2`. The release workflow checks the tag against that version, so a new tag such as `v1.0.0a3` fails until the version and the workspace lock are bumped together.

**B4. Four ordinary requests produce silently wrong results.** (L)
These are H1 to H4 in the core HTTP section: an optional body model that ignores the body, 204 responses that send a body, invalid UTF-8 that returns a 500, and an untagged union that returns a 500 on every request.

**B5. There is no licence.** (L, A)
No `LICENSE` file exists anywhere in the repository, and neither built distribution declares a licence, project URLs, or classifiers.

**B6. A successful build of Pulse produces functions that cannot import Chano.** (A, S)
`chano build` exits 0, but every HTTP function fails in a Linux container with `ModuleNotFoundError: No module named 'chano'`. The cause is in `chano/_vendor.py:78–108`: dependencies are exported with `--no-editable`, but the following `uv pip install` runs without `--no-sources`, so `chano-htmx`'s `chano = { workspace = true }` source makes uv install an editable link (a `.pth` pointing at the build machine's checkout) instead of the package. Adding `--no-sources` to that one command produced working functions. The failure goes unnoticed because the post-build import check is skipped when building on macOS for Linux (`chano/_importcheck.py:172–188`). Any project with a path- or workspace-sourced dependency is exposed, not only Pulse.

**B7. `chano-htmx` cannot be installed on its own.** (A, S)
`packages/chano-htmx/pyproject.toml` declares a bare `chano` dependency. From PyPI that resolves to `0.1.0`, and `import chano_htmx` fails with `No module named 'chano.app'`; pinning `1.0.0a2` fails with `cannot import name 'Recover' from 'chano.app'`. The package also imports the private names `_ERROR_MEDIA_TYPE_ATTR` and `_ERROR_VIEW_ATTR` from `chano.layouts` (`chano_htmx/errors.py:9`), so it needs a tight bound on core, or a public hook in core, before the two are versioned separately. It has no README, and `twine check --strict` fails on the missing long description.

**B8. Pulse cannot be started from its README, and its login redirect is unsafe.** (L, A)
`examples/htmx-incidents/README.md` ends at line 42 with no run section. `chano dev` fails with `Can't resolve 'tailwindcss'` until the Node packages are installed, which nothing mentions, and there is no Node lockfile. Separately, `app/login/route.py:23,36` accepts any `next_url` that starts with `/`. By inspection that admits `//example.com`; the review agent confirmed that `/\example.com` is returned unchanged in `HX-Redirect` and that a WHATWG URL parser resolves it to `https://example.com/`.

## Core HTTP

Scope: `routing.py`, `params.py`, `requests.py`, `responses.py`, `openapi.py`, `security.py`, and the public exports. Requests were sent in-process through `httpx.ASGITransport`.

**H1. Adding `| None` to a body model turns it into a query parameter.** Blocker. `chano/params.py:965–972`. (L)
With `class Item(Struct): name: str`, the handler `def POST(item: Item | None = None)` given the JSON body `{"name": "x"}` returns `200 null`, and OpenAPI lists an optional query parameter with no request body. `Annotated[Item | None, Body()]` behaves correctly. FastAPI users write the bare form routinely.

**H2. Invalid UTF-8 inside a JSON string returns a 500.** Blocker. `chano/params.py:794–805,884–895`. (L)
A JSON string containing the byte `\xff` (for example `b'{"name":"\xff"}'`) sent to a model body, a `dict` body, and a `str` body returns `500 Internal Server Error` in each case, with a `UnicodeDecodeError` in the log. Truncated JSON and a bare `\xff` correctly return 422.

**H3. `Response` and `JSONResponse` send a body with status 204.** Blocker. `chano/responses.py:94–99,195–200`. (L)
`Response("abc", status_code=204)` returns `204` with body `abc`; `JSONResponse({"x": 1}, status_code=204)` returns `204` with body `{"x":1}`. The named `NoContent()` outcome is correct, but callers should not need to know that to emit valid HTTP.

**H4. A union of untagged Structs is accepted at load and fails on every request.** Blocker. `chano/params.py:805`, `chano/openapi.py:393–410`. (L)
`Annotated[One | Two, Body()]` registers without complaint, OpenAPI advertises both models under `anyOf`, and each request returns 500 with msgspec's "all Struct types must be tagged" error. Requiring tags is a reasonable msgspec constraint; the defect is reporting it at request time instead of when the route loads.

**H5. An explicit header alias is rewritten.** Fix. `chano/params.py:974–976`. (L)
`x_id: Annotated[str, Header(alias="x_id")]` returns 422 asking for `x-id` when the client sends `x_id`. Underscore-to-hyphen conversion should apply to the parameter name, not to an alias the author spelled out.

**H6. List-typed headers never bind.** Fix. `chano/requests.py:90–95`, `chano/params.py:612–613`. (A)
`Annotated[list[str], Header()]` with two `x` header lines returns 422 ("Expected array, got str") although OpenAPI declares an array.

**H7. `RedirectResponse` rejects its documented `headers` argument and fails on non-ASCII locations.** Fix. `chano/responses.py:185–192,406–408`. (A)
`RedirectResponse("/x", headers={...})` raises `unexpected keyword argument 'headers'`, contrary to `apps/site/content/reference/requests-and-responses.md:84`. `RedirectResponse("/snowman/☃")` raises `UnicodeEncodeError` during ASGI send.

**H8. A `yield` dependency injects the generator object.** Fix. `chano/params.py:376–381,513–535`. (A)
`def dep(): yield "hello"` used through `Depends` gives the handler a `generator`. Not supporting setup-and-teardown dependencies is a fair design choice, but the function should be rejected with a clear message, as boundary guards already are.

**H9. OpenAPI can drop operations and emit invalid path parameters.** Fix. `chano/openapi.py:526–539,730–748`. (A)
Sibling directories `id_` (GET) and `id__` (POST) share the key `/items/{id}`, and the schema keeps only `post`. A handler that does not bind `{id}` emits no path parameter, and one with a Python default emits `"in": "path", "required": false`, which OpenAPI forbids.

**H10. OpenAPI offers form encoding for bodies the form decoder cannot accept.** Fix. `chano/params.py:821–833`, `chano/openapi.py:545–587`. (A)
`Annotated[int, Body()]` advertises `application/x-www-form-urlencoded`, but the form `x=7` returns 422.

**H11. Pydantic `validation_alias` loses repeated form values.** Fix. `chano/params.py:733–747,758–782`. (A)
A `list[int]` field with `validation_alias="options"` returns 422 for `options=1&options=2`; form preprocessing looks only at `alias`.

**H12. Default `operationId`s collide.** Fix. `chano/openapi.py:497–513`. (A)
`app/a_b/route.py` and a sibling using `Boundary(segment="a-b")` both emit `get__a_b`, which breaks generated clients.

**H13. `Allow` omits the implicit `HEAD`, and there is no automatic `OPTIONS`.** Fix. `chano/app.py:553–557,681–690`. (L, A)
On a GET-only route `HEAD` returns 200, but a 405 response lists `Allow: GET`. `OPTIONS` returns 405 unless a handler is written for it.

**H14. Unsupported handler shapes are not caught when the route loads.** Note. `chano/params.py:526–532,951–955`. (A)
`def GET(x: int, /)` returns 500 at request time.

**H15. The 415 rule is stricter than FastAPI's and invisible.** Note. `chano/params.py:865–881`. (A)
A non-empty body with no `Content-Type`, or with `application/vnd.example+json`, returns 415. This is deliberate and tested, but neither the docs nor the generated operation mention it.

**H16. The core package ships no `py.typed`.** Note. (L)
`chano-htmx` has one; core does not, so installed consumers' type checkers may ignore Chano's annotations. `chano.__all__` has 63 entries mixing the everyday API with build and app-factory helpers, and `NotFound` lives in `chano.status` while `NotAcceptable` is top-level.

### Behaviour that differs from FastAPI by design

These were checked and look intentional. They should be stated in the docs so reviewers do not report them as bugs. (A)

- Return annotations describe the response and do not validate it: `def GET() -> Item: return {"name": 123}` sends `{"name":123}`.
- A trailing slash is a 404, not a redirect.
- A static segment beats a dynamic one even when only the dynamic route handles the method: `POST /items/new` returns 405.
- `request.query_params` is a dict of lists, and a scalar parameter takes the last repeated value.
- A missing checkbox in a URL-encoded form arrives as `False` even when the Python default is `True`.
- `a%2Fb` does not match a single-segment route but binds as `a/b` on a catch-all.

## Representations, layouts, and chano-htmx

Scope: `app.py`, `representations.py`, `layouts.py`, the outcome and boundary machinery, `packages/chano-htmx`, and Pulse. Pulse was served over real localhost HTTP; no browser was used.

The HTMX 4 claim holds. Pulse pins htmx.org 4.0.2 and the 4.0.2 `hx-sse` extension (`examples/htmx-incidents/ui/layouts.py:58–65`), and the review agent checked `chano-htmx`'s header names, `tag#id` targets, `<hx-partial>`, `hx-swap-oob`, `HX-Trigger`, `HX-Redirect`, and SSE framing against the official 4.0.2 reference and the downloaded client source. (A)

**V1. HTML error views rerun dependencies already resolved in the request.** Fix. `chano_htmx/errors.py:29–48`. (A)
A handler and its error view sharing `Depends(shared)` produced `404 call#1 with call#2`. The success path shares one dependency cache across handler, view, and layout; `html_error_recover` starts a new one, which can repeat side effects.

**V2. An exception while laying out a recovered response escapes the boundary.** Fix. `chano/app.py:773–783`, `chano/layouts.py:430–442`. (A)
A `NotFound` was recovered to HTML, the error layout's dependency raised `ValueError`, and the request returned a plain 500 even though a `ValueError` recover hook was registered.

**V3. A route with one representation sends no `Vary: Accept`.** Fix. `chano/app.py:710–725,784–785`. (A)
An HTML-only route returns `200 text/html` by default and `406` for `Accept: application/json`, with no `Vary` on either. A shared cache could serve one in place of the other.

**V4. `Accept` handling drops repeated header lines and ignores media parameters.** Fix. `chano/requests.py:89–95`, `chano/representations.py:350–392`. (A)
`Accept: text/html` followed by a second line `Accept: application/json;q=0.1` selects JSON, because only the last line is kept. `text/html;level=9` is treated as plain `text/html`. Quality-value exclusion works.

**V5. Raw responses opt out of negotiation by annotation, not by what is returned.** Fix. `chano/representations.py:312–347`. (A)
A handler annotated `StreamingResponse | str` that returns a `text/plain` stream answers `406` to `Accept: text/plain` and `200 text/plain` to `Accept: application/json`.

**V6. Pulse's auth guard responses carry no cache policy.** Fix. `examples/htmx-incidents/auth.py:78–97`. (A)
An unauthenticated `GET /incidents` returns `303` normally and `200` with `HX-Redirect` under HTMX. Both have only `Vary: Accept` and no `Cache-Control`, while the authenticated response is personalised HTML.

**V7. Pulse's session is demo-grade without saying so.** Fix. `examples/htmx-incidents/auth.py:24–66`. (A)
The cookie is `HttpOnly; SameSite=Lax` with no `Secure`, the fallback signing key and demo credentials are in the source, and the signed payload has no server-checked expiry. The cross-origin check does work: a login POST with a foreign `Origin` returns 403.

**V8. Pulse returns table-only content inside a full page.** Note. `examples/htmx-incidents/app/_console/incidents/route.py:30–37`. (A)
With `HX-Request-Type: full` and `HX-Target: div#incidents-table`, the response is the full shell around the table fragment. The view tests `hx.targets()` without `hx.is_partial`.

**V9. String escaping differs between neighbouring APIs.** Note. (A)
A view returning `"<i>demo</i>"` emits literal HTML, `Fragment("<i>text</i>")` escapes it, and `sync_sse_fragment("<i>text</i>")` emits it raw. Pulse uses htpy throughout and no unescaped dynamic string was found, but a Django or Jinja reviewer will look for an autoescape default, and the trust boundary is not documented.

**V10. `Partial` accepts markup HTMX will discard.** Note. `chano_htmx/responses.py:233–273`. (A)
`Partial("x")` renders `<hx-partial>x</hx-partial>` with neither `hx-target` nor `id`, which the 4.0.2 client drops silently.

**V11. Recovery covers less than a reader might assume.** Note. `chano/app.py:549–570,684–725`. (A)
Unmatched paths, wrapper exceptions, and errors raised after a streaming response has started are outside `recover`. Each is defensible, and wrapper exceptions are documented as excluded, but an unmatched HTML request in Pulse gets a JSON 404 while a matched missing incident gets an HTML one.

**V12. Coverage of `chano-htmx` is thin for its surface.** Note. (A)
Nine tests cover header serialization, basic request parsing, OOB markup, SSE framing, and error recovery. Pulse has one in-process integration test (`packages/chano/tests/test_layouts.py:65–122`). Nothing drives a real DOM swap.

## Build, CLI, and platform

Scope: `cli.py`, `build.py`, `config.py`, `_vendor.py`, `_importcheck.py`, queues, schedules, and workflows. Built functions were invoked through their `.vc-config.json` handler inside `python:3.13` on `linux/amd64` with networking disabled.

| Example | Build | Dev versus built function |
|---|---|---|
| `hello` | exit 0; three functions, 54.3 MiB each | Six requests matched in status, body, and content type (root, query, dynamic, 422, HEAD, 405). Static file identical. |
| `fullstack` backend | exit 0; three functions, 54.3 MiB each | Four requests matched under the `/api` prefix. Static file identical. |
| Pulse | exit 1 without Node packages; exit 0 after `npm install`; eight functions, about 71.5 MiB each | Every HTTP function failed to import Chano (B6). With the `--no-sources` control, login and the console redirect matched exactly. |

In both passing examples the only dev-versus-build difference was the OpenAPI title: `Chano` in dev, the project name when built (`chano/routing.py:607–612`, `chano/build.py:1122–1129`). (A)

**P1. The build bundles local files that are not dotfiles.** Fix. `chano/build.py:100,987–999,1358–1365`. (A, S)
The whole project directory is copied into each function, excluding only `.*`, `__pycache__`, `*.pyc`, `node_modules`, `uv.lock`, and root-level `public` and `tests`. Pulse's gitignored `pulse.db`, `pulse.db-wal`, and `pulse.db-shm` ended up in every function. Dotfiles such as `.env` are excluded.

**P2. A project-root `index.py` is overwritten.** Fix. `chano/build.py:1290–1295`. (A)
An app importing from its own root `index.py` works in dev, builds with exit 0, and fails in the function with `ImportError`, because the generated entrypoint replaces the file.

**P3. A failed build erases the previous output.** Fix. `chano/build.py:1346–1371`. (A, S)
The output directory is removed before dependencies are resolved, so a missing `uv.lock` leaves neither the old artifact nor a new one.

**P4. Prerendering changes the `Accept` contract.** Fix. `chano/build.py:784–811`. (A)
Pulse's `/` returns 406 for `Accept: application/json` in dev, but the build emits only a static HTML file for `/`, with nothing to produce the 406.

**P5. Dev reload misses new route files and config edits.** Fix. `chano/cli.py:179–196`. (A)
With the default `StatReload`, a newly created `app/new/route.py` stays 404 until an existing Python file is touched, and edits to `pyproject.toml` are ignored.

**P6. Dev says it is running while requests hang.** Fix. `chano/cli.py:24–28,188–196`. (A)
A missing `app/`, a syntax error, or an import-time exception leaves the reloader alive and requests timing out. The real error is in the log, and fixing the file recovers without a restart.

**P7. Validate route settings before emission.** `RouteConfig` rejects invalid `max_duration` values at declaration. Build and dev report the file and setting; `.vc-config.json` only receives whole seconds.

**P8. Part of every bundle is outside the application's lock.** Note. `chano/_vendor.py:92–107`. (A, S)
The build appends unpinned `vercel-runtime` and `vercel>=0.10.0` to the locked requirements, so builds are not reproducible from `uv.lock` alone. Together with their dependencies they are why a one-route app builds to 54.4 MiB and 38 distributions. The CLI labels binary mebibytes as `MB`.

**P9. Expected setup errors arrive as tracebacks.** Note. (A)
A misspelled config key, a missing `uv`, a missing lockfile, and a failed asset command each end in a chained Python traceback around an otherwise clear message. A port already in use exits cleanly with code 3.

**P10. There is no scaffold command.** Note. (A)
`chano --help` lists `dev`, `build`, `routes`, `queue`, and `schedule`. A new project is assembled by hand from the guide.

**P11. Workflows reach into SDK internals.** Note. `chano/workflows.py:308–335,574–590`. (A)
Dev lifespan calls `vercel.workflow._internal.world._get_queue_client`. The locked versions were `vercel-queue` 0.11.2, `vercel-workflow` 0.13.2, and `vercel-runtime` 0.26.0, all pre-1.0, and the emitted trigger types are `queue/v2beta` and `schedule/v1beta`.

Queues and schedules work locally without any Vercel SDK: `chano queue send` and `chano schedule run` dispatch straight to the handler. That is direct dispatch, not an emulation of retries or of a clock. (A)

## Docs

Scope: every code sample in `apps/site/content`, the READMEs, and the former `docs/guide.md`: 44 Python blocks, three landing-page blocks, and seven TOML blocks. The live site was compared page by page with a build of `main` and matched exactly, so every error below is live. (A)

Followed with the dependency pointed at the local checkout, the getting-started guide works: `/`, the dynamic route, a valid and an invalid `PUT`, `/docs`, and `/openapi.json` all behave as described, and `chano routes` prints the expected table. Samples for request streaming, boundaries, `@openapi`, and Pydantic models also ran as written. (A)

**D1. The quickstart promises `/hello.txt` but never creates the file.** Fix. `apps/site/content/guides/getting-started.md:18–29,107–125`. (A)
The request returns 404. The guide also gives no example request or expected response for the `PUT` route.

**D2. Body handling is described as JSON-only.** Fix. `apps/site/content/reference/parameters-and-validation.md:18,25–30,91–118`. (A)
URL-encoded forms, `Body(media_types=...)`, custom `BodyDecoder`s, the 415 rule, and the absence of multipart parsing are all undocumented.

**D3. The default cross-origin policy is undocumented.** Fix. `apps/site/content/reference/routing.md:102–126`. (A)
A JSON `POST` with a foreign `Origin` returns `403 Cross-origin request forbidden`. Nothing public explains `Sec-Fetch-Site`, `trusted_origins`, or that this is not CORS.

**D4. "One function per route" and "filesystem first" are stated as rules.** Fix. `apps/site/build.py:291–304`, `apps/site/content/guides/deploying-to-vercel.md:18–34`, `packages/chano/README.md:81–83`. (R)
They are defaults. Bundles, `RouteConfig(isolate=True)`, prerendering, and ISR change both the output and the routing order, as `lat.md/build.md` records.

**D5. Three documented signatures do not match the code.** Fix. `apps/site/content/reference/requests-and-responses.md:84,97–98,118`. (A)
`RedirectResponse` takes no `headers` (H7); `SSEResponse`'s positional order is `events, ping, status_code, headers`; cookie options are keyword-only.

**D6. Two Outcomes samples do not run as pasted.** Fix. `apps/site/content/guides/outcomes.md:14–48,112–127`. (A)
The first calls an undefined `lookup`, and the checked-`Depends` block uses an undefined `User`.

**D7. The `--explain` example fails under zsh.** Fix. `apps/site/content/guides/deploying-to-vercel.md:55–59`. (A)
`uv run chano build --explain api/items/[item_id]` needs quotes; unquoted it exits with `no matches found`.

**D8. The newer surface has no guide.** Fix. (A)
Representations, layouts, `chano-htmx`, asset hooks, prerendering, and ISR appear only in Pulse's README. Pulse's README also lacks a warning that its SQLite file and SSE fan-out are local to one function instance.

**D9. Workflow docs stop at configuration.** Fix. `apps/site/content/guides/application-structure.md:234–243`. (R)
There is no runnable registry, and no statement that flow and step functions are emitted only for matching registered triggers.

**D10. Small stale details.** Note. (A)
`create_app()` alone does not mount `public/` (`guides/vercel-functions.md:57`); the package README's `examples/hello` link broke in the workspace move (`packages/chano/README.md:100`); `examples/fullstack/README.md:47–49` gives the old path to Chano; the root README omits `packages/chano-htmx` and Pulse.

**D11. Nothing compares Chano with FastAPI on Vercel.** Note. (R)
The landing page gives reasons to choose Chano (isolated functions, smaller per-route dependencies, static API docs) but never against the obvious alternative, and there is no migration note for FastAPI, Flask, or Django users. "Infinite serverless scaling" and "whole ecosystem" are broader than the repository backs up. A minimal app building to 54 MiB per function sits awkwardly beside the small-bundle argument.

### Coverage of implemented features in the user docs

"Covered" means a public page gives a usable contract or example. (A)

| Feature | Coverage |
|---|---|
| Routing and directory conventions | Covered (contradicted by the landing page, B2) |
| Parameters and validation | Covered (body media handling stale, D2) |
| Pydantic support | Covered |
| URL-encoded forms | Mentioned only, in Pulse's README |
| Multipart uploads | Undocumented; not implemented |
| Cookies | Covered (signatures need correcting, D5) |
| Responses, streaming, SSE | Covered |
| Request body streaming | Covered |
| OpenAPI and `@openapi` | Covered |
| `HTTPBearer` | Covered |
| Cross-origin protection | Mentioned only |
| `Depends` and `lazy` | Covered |
| Outcomes and boundaries | Covered |
| `after` hooks | Covered |
| Static assets | Covered; asset hooks and `static_url` mentioned only |
| Prerender and ISR | Mentioned only |
| Queues, schedules | Covered |
| Workflows | Covered in part (D9) |
| Representations | Mentioned only |
| Layouts | Mentioned only |
| `chano-htmx` | Mentioned only |
| Function bundles and `RouteConfig(isolate=True)` | Mentioned only |
| Configuration and CLI | Covered |
| Testing an app | Mentioned only |

### Questions the docs do not answer

These are what a FastAPI, Flask, or Django reader is likely to ask after the landing page. (A)

1. What do I gain over deploying my existing FastAPI app to Vercel, and what does route isolation cost?
2. Can I migrate one router at a time and keep my Pydantic models, middleware, startup hooks, and dependency overrides?
3. When one URL returns JSON, a full page, or an HTMX fragment, how is that chosen, and what is safe to cache?
4. How do I configure CORS and cookie-authenticated writes across origins, and how do I accept file uploads?
5. How do I test an app with fixtures and a database, and then check the built function behaves the same?

## Packaging and release

**K1. Built metadata is bare.** Fix. (A)
Both wheels build and contain no tests or stray files. Neither has licence, classifiers, or project URLs (B5). Core has no `py.typed` (H16). `chano-htmx` has no long description.

**K2. The release workflow does not coordinate the two packages.** Fix. `.github/workflows/release.yml:82–130`. (A)
Each tag builds, publishes, then drafts a GitHub release, in that order and correctly. Nothing ensures a compatible core is on PyPI before `chano-htmx`, and nothing installs the published artifact from the index as a smoke test. The undocumented tag form `chano-v<version>` also resolves to the core package.

**K3. GitHub releases are empty drafts.** Note. (A)
`v1.0.0a1` and `v1.0.0a2` are both still drafts with empty notes and are not marked as pre-releases. There is no changelog.

**K4. `chano-htmx` has never been through the publish path.** Note. (A)
The PyPI project does not exist yet, so trusted publishing for it is unverified. Both earlier release runs predate the workspace layout.

**K5. Untracked leftovers sit at the repository root.** Note. (A)
`src/` and `site/` hold only ignored files from before the workspace reorganisation. Nothing tracked refers to them.

## What reviewers will look for and not find

| Feature | Status | Notes |
|---|---|---|
| Middleware | Under another name | `Boundary(wrap=[...])`, scoped by directory; does not run for unmatched paths, docs, or static files |
| Background work | Under another name | `after()`, backed by `wait_until` when deployed |
| Startup and lifespan | Under another name | `lazy(factory)` per warm instance; `Chano.on_startup` exists programmatically |
| Auth helpers | Partial | `HTTPBearer` with OpenAPI integration; no OAuth flows or session auth |
| CORS | Absent | `CrossOrigin` blocks cross-origin writes; it sets no CORS headers and answers no preflight |
| Sessions | Absent | |
| Multipart uploads | Absent | A multipart request returns 415; `Request.stream()` gives raw bytes |
| Test client | Absent | `httpx.ASGITransport` works; the repo's `make_client` helper is not shipped |
| WebSockets | Absent | SSE and HTTP streaming exist |
| Upload size limits | Absent | `Request.body()` buffers without a configurable limit |
| Project scaffold | Absent | P10 |

## sqlstruct

**Present it as an experiment, not as the recommended data layer.** The parts a newcomer tries first work. The central promise, one object that is both the ORM row and the JSON payload, fails silently in normal use.

Paths in this section are relative to the sqlstruct repository's `src/`.

### What works

Verified on SQLite with CPython 3.13.9. (A)

- Primary keys, nullable and optional columns, unique and index constraints, foreign keys (enforced with the pragma on).
- `select` with `where`, `join`, `order_by`, and `limit`; insert, update, delete; rollback.
- Stock SQLAlchemy `AsyncSession` with aiosqlite.
- Alembic `compare_metadata` detects new tables and indexes, and reports nothing once they exist.
- A table-less base struct shares fields with a table struct, so one definition serves request bodies and tables.
- JSON, datetime, UUID, Enum, and Decimal columns round-trip, except that SQLite drops the timezone.

### Findings

**Q1. A table struct's JSON can disagree with its ORM state.** High. `sqlstruct/_struct.py:19–45,154–187`. (L)
Each field lives in two places: msgspec's slot and SQLAlchemy's attribute state. They are synchronised on assignment, load, and refresh, but not on flush, expire, or rollback.

```python
p = Parent(name="a"); s.add(p); s.flush()
p.id                    # 1
msgspec.json.encode(p)  # b'{"id":null,"name":"a","tags":[]}'
s.commit()
msgspec.json.encode(p)  # still "id":null, until p.id is read from Python
p.name = "edited"; s.rollback()
msgspec.json.encode(p)  # "name":"edited", although p.name returns "a"
```

`expire_on_commit=False` does not help with flush-generated values. Pulse avoids the problem by using client-generated string primary keys.

**Q2. Deferred columns read as `None`.** High. `sqlstruct/_struct.py:25–28,174–179`. (L)
`select(Parent).options(defer(Parent.name))` returns a row whose `name` is `None` with no lazy load issued. New instances are seeded with `None` for every field, so SQLAlchemy believes the column is already loaded.

**Q3. A user `__post_init__` breaks loading.** High. `sqlstruct/_struct.py:174–184,209–210`. (A)
Overriding it without calling `super()` breaks construction and decoding with `UnmappedInstanceError`. Calling `super()` first fixes those, but loading a valid row then runs the user's validation against the all-`None` placeholder.

**Q4. In-place mutation of JSON columns is not tracked.** Medium. (L)
`p.tags.append("t")` leaves the object out of `session.dirty`, and the change is not persisted.

**Q5. Relationships have no declaration syntax.** Medium. (A)
`children: list[Child] = relationship(Child)` silently becomes a JSON column. `Parent.__mapper__.add_property("children", relationship(Child))` works, including many-to-many through a secondary table.

**Q6. Query predicates do not type-check.** Medium. `sqlstruct/_struct.py:91–92,154–163`. (A)
Under ty and basedpyright, `Model.name` is `str`, so `Model.name == "x"` is `bool` and `select(...).where(...)` rejects it. `col(Model.name) == "x"` passes. Instance attributes and `session.exec(...).one()` resolve to `Any`, and the package has no `py.typed`.

**Q7. Struct defaults are not column defaults.** Medium. (A)
`Field(default=...)` applies when constructing an object but not to a Core `insert()`, which fails with `NOT NULL constraint failed`.

**Q8. Object semantics will surprise.** Medium. (A)
Rows compare equal by field values and are unhashable. `copy.copy` yields an object with no ORM state that `Session.add` rejects. Frozen table structs are impossible. Mapped inheritance (`class Leaf(Family, table=True)`) raises `UnmappedInstanceError` on construction.

**Q9. One global registry.** Medium. `sqlstruct/_struct.py:16,139–152`. (A)
Declaring two tables with the same name anywhere in a process fails, and isolating metadata requires overriding the private `_sa_registry`.

**Q10. No serverless guidance, and a heavy import.** Note. (A)
The README lists only development commands. Importing `sqlstruct` took a median 577 ms on the audit machine, almost all of it `sqlalchemy.orm`; this is a local measurement, not a Vercel cold start. Pulse runs `create_all()` and seeding when its store is constructed.

### Before anyone depends on it

Q1 to Q3 come from the two-storage design and would be expensive to change later. Two directions are open: keep one source of truth and project to plain msgspec structs explicitly, or keep the dual design and make it provably consistent, with tests for flush, expire, rollback, and deferred loads, failing loudly when serialising a stale object. Relationship syntax, the typing of class attributes, and whether struct defaults become column defaults are the other choices that become API once people use it.

## What is strong

- **The checks mean something.** 452 tests, written against public entrypoints, pass locally on 3.13, and CI runs the same suite on 3.13, 3.14, and 3.15 along with lint, format, and type checks. (L)
- **Dev and deploy agree where it was measured.** For `hello` and `fullstack`, every request tried gave the same status, body, and content type from the dev server and from the built function in an isolated Linux container. (A)
- **The routing convention fails helpfully.** Old-style names, Python keywords, duplicate URLs, and file-versus-directory collisions each produce a specific message naming the files and the fix. (A)
- **Typed outcomes with `boundary.py` are a real differentiator.** Dependencies can short-circuit with a response, named failures work as returns or as exceptions, and OpenAPI picks up dependency outcomes and security schemes. (A)
- **The representation model reads clearly.** Handler payload, view, and layout are separate, the success path shares one dependency cache, and slot composition works on the wire: Pulse returned a table, a `<title>`, and an `<hx-partial>` without resending the page shell. (A)
- **Local queue and schedule dispatch needs no cloud credentials.** (A)
- **The build explains itself.** It prints the route-to-function map, sizes, and why an import check was skipped, which is how B6 was found quickly. (A)

## Suggested order of work

1. Decide the version and how people will install it (next section), then fix the install instructions and the landing page (B1, B2, B3).
2. Fix the four request-handling bugs (H1 to H4) and add a licence and package metadata (B5, K1).
3. Cut the core release and confirm a fresh project installs it from PyPI.
4. Fix the vendoring step and the build's handling of local files (B6, P1 to P3), then make Pulse runnable and safe (B8, V6, V7).
5. Give `chano-htmx` a bounded dependency on the released core and a README, then publish it (B7, K2, K4).
6. Write the missing guides and the FastAPI comparison before the review round (D8, D11), and tell reviewers which questions you want answered.

## Version options

The audit does not choose a version. These are the options and what each implies.

| Option | Implication |
|---|---|
| `1.0.0a3` | Continues the alpha track and leaves room for breaking changes. `0.1.0` remains the default install, so the docs must pin the pre-release explicitly or `0.1.0` must be yanked. Whether yanking makes installers pick the alpha by default was not tested. |
| `1.0.0b1` or `1.0.0rc1` | Signals that the API is settling or nearly final. Same install caveat as an alpha. |
| `1.0.0` | Becomes the default over `0.1.0` and commits to the current API. Needs migration notes from `1.0.0a2`. |
| `chano-htmx 0.1.0` | A separate first release, after a compatible core is on PyPI and its dependency bound has been tested from the index. |

`1.0.1`, `1.1.0`, and `2.0.0` would each imply a stable `1.0.0` that does not exist.

## Changes since `v1.0.0a2`

There is no changelog, so this list is a seed for release notes. (A)

Breaking:

- Python 3.12 is no longer supported; the minimum is 3.13.
- `Query`, `Header`, `Cookie`, and `Body` must appear inside `Annotated`. `Depends` is a checked default (`x: T = Depends(...)`).
- `HTTPException` and `@raises` are replaced by typed `Outcome` and `Failure` return unions. `HTTPBearer` can return `Unauthorized`.
- Per-directory `middleware.py`, `error.py`, and `dependencies.py` are replaced by `boundary.py`.
- Module-level `include_in_schema` is replaced by the `@openapi` decorator.
- Route directories must be Python identifiers: `_group`, `item_id_`, and `path__` replace `(group)`, `[item_id]`, and `[...path]`. URL segments that are not identifiers use `Boundary(segment=...)`.

Behaviour changes:

- A non-empty body with a missing or unsupported `Content-Type` returns 415.
- An unacceptable `Accept` returns 406 before the handler runs.
- Cross-origin requests with unsafe methods return 403 by default.

Added:

- Vercel Queues, Schedules, and Workflows, with local invocation from the CLI.
- `Request.stream()` and `ClientDisconnect`.
- Route representations for HTML, JSON, and Markdown, selected before the handler runs.
- Nested and slot layouts, URL-encoded form decoding, and custom body decoders.
- Prerendering, ISR, hashed static assets, and opt-in function bundles.
- Colocated relative imports in route directories, and build-resolved function entrypoints.
- The `chano-htmx` package and the Pulse example.

For contributors: the repository is now a uv workspace, with core under `packages/chano` and the site under `apps/site`.

## Design documents removed with this audit

Until this commit `docs/` held nine design and planning documents. They were removed in the same change that added this file, because most described finished or superseded work as pending and three were linked from Pulse's README as if current. `lat.md/` is the description of the implemented state. The removed files remain in version control at `6f7508559975` under `docs/`.

| File | Why it had gone stale |
|---|---|
| `serverless-design.md` | "Future-facing proposals"; describes a `Form` marker with multipart, `request.hx`, `layout.py`, and `error.py`, none of which exist in that form |
| `serverless-spec.md` | Headed "not yet implemented" although its build features shipped; still documents module-level `include_in_schema`; links to a missing wiki page |
| `serverless-plan.md` | Build order for the spec above |
| `outcomes-and-boundary.md` | Headed "not yet implemented" and "Chano is unreleased"; refers to pre-workspace paths |
| `valid-python-modules-spec.md` | Headed "Awaiting approval before implementation"; the convention is implemented |
| `valid-python-modules-plan.md` | Implementation plan for the spec above |
| `htmx-spec.md` | "Agreed design" for what is now implemented; promises a guide warning about cross-instance SSE that was never written |
| `htmx-plan.md` | Implementation plan whose final verification steps (a real Vercel deployment, a browser check) are still recorded as not done |
| `guide.md` | A long-form guide for FastAPI users. Accurate where sampled, but it duplicated the site and repeated the unqualified install (B1), the JSON-only description of bodies (D2), and the unquoted `--explain` command (D7) |

One part of `guide.md` is worth carrying forward: its section 2 has a table mapping FastAPI concepts (app object, route registration, router dependencies, middleware, exception handlers, lifespan, background tasks) to their Chano equivalents. That table is most of the comparison page that D11 says is missing.

