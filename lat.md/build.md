# Deployment and build output

`chano build` compiles the app into Vercel Build Output API v3: static files, independently loadable Python functions, and routing configuration. It does not deploy the development server.

## Decide what serves each URL

[[packages/chano/src/chano/build.py#plan_build|Build planning]] reads [[packages/chano/src/chano/config.py#load_config|project settings from `pyproject.toml`]], runs asset builds, discovers and imports route modules, and assembles the app for OpenAPI and prerendering.

Route imports therefore run at build time, not just at function startup. [[packages/chano/src/chano/cli.py#_cmd_dev|The dev server]] instead starts configured asset watchers and stops them when it exits.

By default each HTTP route has its own function. [[packages/chano/src/chano/build.py#_resolve_route_bundle|An ancestor bundle]] can group routes; a nearer boundary can replace or disable it. Bundled routes share function settings. `isolate = True` keeps a route independent, as in [[examples/htmx-incidents/app/_console/incidents/incident_id_/stream/route.py#GET|Pulse’s longer-running event stream]]. Each generated entrypoint loads [[packages/chano/src/chano/routing.py#create_resolved_app|build-resolved routes and boundaries]], without walking sibling directories.

[[packages/chano/src/chano/build.py#_prerender_route|Prerendering]] runs a static-path GET through the app and writes its 200 response as a file. A prerendered GET/HEAD-only route needs no function; other methods on that URL retain one. In contrast, [[packages/chano/src/chano/build.py#_read_prerender_config|revalidation]] keeps a dedicated function with an expiration for Vercel’s cache. The modes are mutually exclusive and follow the [[representations#One cached URL, one representation|same representation constraint]].

## Emit and route the artifacts

[[packages/chano/src/chano/build.py#emit_build|Emission]] rebuilds `.vercel/output`, stages project code and dependencies once, and links them into each function.

[[packages/chano/src/chano/_trace.py#resolve_distributions|Dependency tracing]] selects third-party distributions per function, not individual application source files. Explicit includes cover imports the tracer cannot see; turning tree shaking off packages the entire dependency store.

[[packages/chano/src/chano/build.py#_plan_routes|Routing order]] puts prerender rewrites for GET/HEAD before the filesystem lookup. Static assets and literal function paths can then resolve directly; rewrites after the lookup serve `/docs`, dynamic routes and bundle members. [[packages/chano/src/chano/build.py#_plan_static|Static output]] includes the OpenAPI document and docs page. [[packages/chano/src/chano/responses.py#static_url|Asset URLs]] use the build’s digest manifest so prerendered pages and functions agree even when `public/` is not available at runtime.
