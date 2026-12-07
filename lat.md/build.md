# Deployment and build output

`chano build` compiles the app into Vercel Build Output API v3: static files, independently loadable Python functions, and routing configuration. It does not deploy the development server.

## Decide what serves each URL

[[packages/chano/src/chano/build/__init__.py#plan_build|Build planning]] reads [[packages/chano/src/chano/config.py#load_config|project settings from `pyproject.toml`]], runs asset builds, discovers and imports route modules, and assembles the app for OpenAPI, prerendering, and not-found pages.

The build defaults to `app/` for routes and `public/` for assets. Relative paths resolve from the project root, and the application directory must be inside the project. An explicitly selected public directory must exist once asset builds have run.

Route imports therefore run at build time, not just at function startup. [[packages/chano/src/chano/cli.py#_cmd_dev|The dev server]] instead starts configured asset watchers and stops them when it exits.

By default each HTTP route has its own function. [[packages/chano/src/chano/build/bundles.py#resolve_route_bundle|An ancestor bundle]] can group routes; a nearer boundary can replace or disable it. Bundled routes share function settings. [[packages/chano/src/chano/module_config.py#RouteConfig|`RouteConfig(isolate=True)`]] keeps a route independent, as in [[examples/htmx-incidents/app/_console/incidents/incident_id_/stream/route.py#GET|Pulse’s longer-running event stream]]. The runtime loads [[packages/chano/src/chano/routing.py#create_resolved_app|build-resolved routes and boundaries]], without walking sibling directories.

[[packages/chano/src/chano/build/prerender.py#_prerender_route|Prerendering]] runs a static-path GET through the app and writes its 200 response body as a file, byte for byte, whether text or binary. GET and HEAD reuse those bytes. Negotiated pages share a [[packages/chano/src/chano/_prerender.py#snapshot_app|snapshot function]] that enforces `Accept` without running the application handler again; it reads body bytes from separate files inside the function. Other methods on the same URL retain their application function. In contrast, [[packages/chano/src/chano/module_config.py#Revalidate|revalidation]] keeps a dedicated function with an expiration for Vercel’s cache. The modes are mutually exclusive and follow the [[representations#One cached URL, one representation|same representation constraint]].

## Not-found pages

[[packages/chano/src/chano/build/static.py#plan_not_found|Build planning]] probes root recovery for HTML and JSON and captures complete response bodies. Without a root recovery response, deployment keeps the platform’s 404.

An HTML recovery can supply a static page alongside a custom or default JSON body. A sole variant serves all misses. The [[packages/chano/src/chano/build/static.py#not_found_routes|error phase]] serves these files after normal routing, scoped to the base path and without invoking a function. It cannot replace a function’s own 404. When both files exist, it uses the same first-preference rule as [[routing#Unmatched paths|local routing]] and sends `Vary: Accept`.

A probe must return status 404 and render without incoming request data. Generated files reserve their output paths to prevent overlaps with public assets and routes.

## The documentation site

The [[apps/site/README.md|documentation app]] uses one prerendered HTML route per public page, such as the [[apps/site/app/guides/getting_started/route.py#GET|getting-started guide]]. Markdown articles and the landing page use the same document layout; navigation and article text are available without a client-side render.

The [[vercel.toml|repository build command]] runs in `apps/site` and emits to the root `.vercel/output`. A browser with a compatible, comma-separated `Accept` header receives the same complete HTML through the shared snapshot function as a client on the static-file path. Neither path renders Markdown at request time. Framework-generated `/docs` and `/openapi.json` are separate from the site's 13 documents.

Chano matches the literal index paths `/guides` and `/reference`. In production, [[vercel.toml|Vercel’s trailing-slash policy]] redirects the legacy `/guides/` and `/reference/` URLs. For local development, the [[apps/site/site_dev.py#create_app|site factory]] registers just those two aliases as Chano routes; their [[apps/site/site_dev.py#_canonical_index|308 redirect]] preserves the query string. Stock `chano dev` serves the canonical paths without the aliases.

The [[apps/site/tests/inventory.json|reader-facing inventory]] defines the documents and navigation checked by the [[apps/site/tests/test_site.py|site contract]]. The pre-merge preview also checks the actual Vercel routes, including the trailing-slash section links, against the final commit.

## Emit and route the artifacts

[[packages/chano/src/chano/build/emit.py#emit_build|Emission]] stages project code and dependencies once, then links them into each function. Build and import checks run against the staged tree; `.vercel/output` is replaced only after that tree is complete.

Each [[packages/chano/src/chano/build/spec.py#FunctionSpec|function plan]] emits the same `_chano_entrypoint.py` and a typed `_chano_function.json`. [[packages/chano/src/chano/_runtime.py#load|The runtime loader]] uses the manifest kind to select routes, a queue, a schedule, a workflow, or a snapshot. The manifest and snapshot body directory are reserved at the function root, so emission cannot overwrite a project file.

A caller of [[packages/chano/src/chano/build/__init__.py#build]] may supply a directory of installed distributions in place of the uv install, and may turn off the import check. The build then needs no lockfile or network and vendors exactly what that directory holds.

[[packages/chano/src/chano/build/payload.py#plan_payload|The payload plan]] records every project file's size and deciding rule. Functions receive that shared project tree, including data files and `uv.lock`, except for structural defaults: dot-entries, caches, `node_modules`, public assets, root `dist` and `tests`, and build or staging output. A traced import or nested app directory keeps an otherwise excluded root directory. Ordered `[tool.chano] exclude` patterns can override the defaults, but cannot restore output or staging files. Chano does not read `.gitignore` or emit empty directories. The summary and file listing use the payload plan; large included files trigger warnings because they count against every function's limit. When the native import check cannot find a module the project itself provides, [[packages/chano/src/chano/build/emit.py#_project_module_hint|the error]] points to file exclusions, not `include`, which only adds distributions.

[[packages/chano/src/chano/_vendor.py#resolve_runtime_pins|Runtime pinning]] installs exact `vercel-runtime` and `vercel` versions from the workspace lock, including dev-only entries, or from Chano's release pins if absent. `--explain` identifies each pin's source.

The [[packages/chano/src/chano/_vendor.py#DEFAULT_PYTHON|default build target]] pins the Python patch used for dependency selection and native import checks. The [[packages/chano/src/chano/build/entrypoints.py#base_vc_config|function runtime identifier]] specifies only the major and minor version. Vercel manages the deployed patch.

[[packages/chano/src/chano/_trace.py#resolve_distributions|Dependency tracing]] selects third-party distributions per function, not individual application source files. The `include` field on a typed declaration covers imports the tracer cannot see; a bundle merges includes from its member routes. Turning tree shaking off packages the entire dependency store.

[[packages/chano/src/chano/build/routes.py#plan_routes|Routing order]] puts prerender rewrites for GET/HEAD before the filesystem lookup. For a negotiated page, [[packages/chano/src/chano/build/prerender.py#negotiated_prerender_rules|the edge rules]] serve the file directly when `Accept` is absent, `*/*`, or the declared media type. Other values reach the snapshot function for full negotiation: it returns the same bytes or 406. Both paths set `Vary: Accept`. Static assets and literal function paths can then resolve directly; rewrites after the lookup serve `/docs`, dynamic routes and bundle members. [[packages/chano/src/chano/build/static.py#plan_static|Static output]] includes the OpenAPI document and docs page. [[packages/chano/src/chano/responses.py#static_url|Asset URLs]] use the build’s digest manifest so prerendered pages and functions agree even when `public/` is not available at runtime.

## Failing clearly

[[packages/chano/src/chano/_errors.py#UserError|`UserError`]] marks problems the project's author can fix: missing files, invalid settings or declarations, unknown queue or schedule targets, and failed build steps. Its subclasses keep the fitting builtin base, such as `ValueError`.

[[packages/chano/src/chano/cli.py#main|The command]] prints such an error as one `chano: error:` line plus an optional hint and exits 1. Any other exception is a bug in Chano or in project code and keeps its traceback; `CHANO_DEBUG=1` shows it for user errors too.
