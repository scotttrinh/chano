# Overview

Chano is a serverless-first Python web framework with FastAPI-style typed handler signatures, built around one-function-per-route deployments for Vercel.

## Serverless-First Model

Chano adapts web framework features to isolated serverless functions rather than assuming a single long-lived process.

In production builds ([[packages/chano/src/chano/build.py#build]]), each `route.py` becomes an independent function running [[packages/chano/src/chano/routing.py#create_route_app]] with docs disabled, while `queue.py` consumers, `schedule.py` jobs, and `[[tool.vercel.workflows]]` entrypoints compile into isolated private functions ([[vercel-primitives]]) and static assets and pre-rendered API docs are served from the platform CDN. In local development, [[packages/chano/src/chano/routing.py#create_app]] combines all routes, interactive docs, `public/` static files, local queue/schedule triggers, and optional workflow endpoints into one [[packages/chano/src/chano/app.py#Chano]] ASGI application.

## Key Design Decisions

Chano intentionally replaces general-purpose ASGI/validation stacks with a minimal core tailored to cold-start size and build-time generation.

- **Typed outcomes and checked `Depends`**: [[packages/chano/src/chano/responses.py#Outcome]] and [[packages/chano/src/chano/responses.py#Failure]] (with named statuses in [[packages/chano/src/chano/status.py]]) put status codes and error payloads into handler and dependency return unions, checked statically by `ty` and read directly by OpenAPI. Dependencies use default-value [[packages/chano/src/chano/params.py#Depends]] so parameter types are verified against dependency return types and any returned [[packages/chano/src/chano/responses.py#Response]] short-circuits the request.
- **Minimal ASGI core**: [[packages/chano/src/chano/app.py#Chano]] implements ASGI HTTP and no-op lifespan handling directly instead of depending on FastAPI or Starlette, keeping vendored function payloads small.
- **msgspec over Pydantic**: Request body decoding, parameter conversion, JSON serialization ([[packages/chano/src/chano/responses.py#JSONResponse]]), and OpenAPI 3.1 schema generation ([[packages/chano/src/chano/openapi.py#openapi_schema]]) all use `msgspec` for single-pass validation without Pydantic.
- **Config without imports**: `[tool.chano]` is parsed with `tomllib` before any route loads; its `base_path` prefixes every URL in dev and in the build ([[config]]).
- **Static API docs**: [[packages/chano/src/chano/build.py#_plan_static]] renders `/openapi.json` and `/docs` (`docs.html`) at build time so deployed functions carry zero docs overhead.
- **Optional dev server (`chano[dev]`)**: `uvicorn` lives in `[project.optional-dependencies].dev` ([[packages/chano/pyproject.toml]]) rather than runtime dependencies because deployed functions run on `vercel-runtime`. Apps add `chano[dev]` to `[dependency-groups].dev`; [[packages/chano/src/chano/cli.py#main]] exits with a `chano[dev]` install message if `uvicorn` is missing when running `chano dev`.

*Note on inferred intent*: The commit history confirms the framework migrated from FastAPI/Pydantic to a custom ASGI + `msgspec` core, but specific cold-start/size benchmarks or plans for non-Vercel deployment targets are not documented in the repository.
