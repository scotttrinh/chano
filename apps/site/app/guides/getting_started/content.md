---
title: Getting started
description: Create a Chano project with uv, define your first route, and run the local development server.
lede: Set up a Python 3.13+ Chano project with uv, write typed HTTP handlers, and explore the generated Swagger UI locally.
section: guides
order: 1
nav_title: Getting started
---

## Prerequisites

Chano targets **Python 3.13+** and uses [`uv`](https://docs.astral.sh/uv/) for dependency resolution and vendoring during production builds.

## Project layout

A minimal Chano project has a `pyproject.toml`, an `app/` directory for routes, and an optional `public/` directory for static assets:

```text
my-app/
├── pyproject.toml
├── app/
│   ├── route.py
│   └── api/
│       └── items/
│           └── item_id_/
│               └── route.py
└── public/
    └── hello.txt
```

Create the directories and the static file, then stay in `my-app` for the rest of the guide:

```sh
mkdir -p my-app/app/api/items/item_id_ my-app/public
cd my-app
printf 'Hello from public!\n' > public/hello.txt
```

## Configure `pyproject.toml`

This guide targets **Chano 1.0.0a3**, a prerelease. Pin it explicitly: an unqualified install can select the unrelated `0.1.0` placeholder. Save this as `pyproject.toml`:

```toml
[project]
name = "my-app"
version = "0.1.0"
requires-python = ">=3.13"
dependencies = ["chano==1.0.0a3"]

[dependency-groups]
dev = ["chano[dev]==1.0.0a3"]
```

Keeping `chano[dev]` in `[dependency-groups].dev` installs `uvicorn` for `chano dev` without vendoring it into deployed Vercel functions, which run on `vercel-runtime`.

If your package index does not yet carry `1.0.0a3`, use a checkout of this version instead of downgrading. With the `chano` repository next to `my-app`, append the following to `pyproject.toml` so uv uses the local framework package:

```toml
[tool.uv.sources]
chano = { path = "../chano/packages/chano", editable = true }
```

Install dependencies and create a lockfile:

```sh
uv sync --prerelease=allow
```

## Write your first routes

Each `route.py` exports top-level functions named after HTTP methods (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `HEAD`). Handlers can be sync (`def`) or async (`async def`).

Start with a root endpoint in `app/route.py`:

```python
# app/route.py
def GET():
    return {"message": "Hello from Chano"}
```

Add a dynamic route with typed validation in `app/api/items/item_id_/route.py`:

```python
# app/api/items/item_id_/route.py
from typing import Annotated

from msgspec import Meta, Struct

from chano import Cookie, Header


class Item(Struct):
    name: str
    price: Annotated[float, Meta(gt=0)]
    tags: list[str] = []


def GET(item_id: int, verbose: bool = False):
    """Fetch an item."""
    return {"item_id": item_id, "verbose": verbose}


async def PUT(
    item_id: int,
    item: Item,
    x_trace_id: Annotated[str | None, Header()] = None,
    session: Annotated[str | None, Cookie()] = None,
) -> Item:
    """Update an item."""
    return item
```

Chano infers where each parameter comes from based on its name, type, and markers:

- `item_id` matches the `item_id_` folder, so it comes from the URL path.
- `verbose` is a scalar not in the path, so it defaults to a query parameter.
- `item` is a `msgspec.Struct`, so it is decoded and validated from the JSON body.
- `x_trace_id` and `session` use explicit `Header()` and `Cookie()` markers.

Invalid inputs automatically return `422 Unprocessable Entity` with field-level error locations.

## Run locally

Start the development server with hot reload:

```sh
uv run chano dev
```

Your local server exposes:

- API routes at `http://127.0.0.1:8000`
- Interactive Swagger UI at `http://127.0.0.1:8000/docs`
- OpenAPI 3.1 schema at `http://127.0.0.1:8000/openapi.json`, titled and versioned from `[project]` `name` and `version` in `pyproject.toml`
- Files from `public/` at the root path (for example, `http://127.0.0.1:8000/hello.txt`)

From a second terminal, try the static file, then update an item. Each request returns `200 OK`:

```sh
curl -sS http://127.0.0.1:8000/hello.txt
# Hello from public!

curl -sS -X PUT http://127.0.0.1:8000/api/items/42 \
  -H 'Content-Type: application/json' \
  -d '{"name":"tea","price":3.5,"tags":["drink"]}'
# {"name":"tea","price":3.5,"tags":["drink"]}
```

## Next steps

- Read the [Vercel Functions model](/guides/vercel-functions) to see how Chano maps familiar Python API patterns to isolated Vercel Functions.
- Learn how to organize shared auth, middleware, and error handling in [Application structure](/guides/application-structure).
