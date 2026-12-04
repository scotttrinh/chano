# Chano

A serverless-first Python web framework for Vercel. You write typed handlers in an `app/` directory; `chano dev` serves them locally as one ASGI app, and `chano build` compiles them into Vercel's [Build Output API](https://vercel.com/docs/build-output-api), with one tree-shaken function per dynamic route and static files served from the CDN.

```python
# app/api/items/item_id_/route.py  ->  GET/PUT /api/items/{item_id}
from typing import Annotated

from msgspec import Meta, Struct


class Item(Struct):
    name: str
    price: Annotated[float, Meta(gt=0)]


def GET(item_id: int, verbose: bool = False):
    return {"item_id": item_id, "verbose": verbose}


async def PUT(item_id: int, item: Item) -> Item:
    return item
```

The signature is the contract. `item_id` comes from the path, `verbose` from the query string and `item` from the JSON body, all validated with [msgspec](https://jcristharif.com/msgspec/). Invalid input gets a `422`, and the same types generate the OpenAPI schema and Swagger UI, which are prerendered as static files.

Beyond routing, Chano provides:

- **Typed outcomes:** `Outcome`, `Failure` and `chano.status` declare status codes and error bodies in return types, so type checkers and the OpenAPI document both see them.
- **Folder-scoped policies:** `boundary.py` applies guards, error recovery and wrappers to a subtree of routes.
- **Content negotiation:** one handler can serve JSON, full HTML pages and HTMX fragments through views and layouts.
- **Vercel primitives:** `queue.py`, `schedule.py` and Vercel Workflows run as private functions, with matching `chano queue` and `chano schedule` commands for local runs.

## Install

For a new Python 3.13+ app, install the 1.0 alpha explicitly. A bare `chano` requirement can select the old `0.1.0` placeholder.

```sh
uv add --prerelease=allow 'chano==1.0.0a3'
uv add --dev --prerelease=allow 'chano[dev]==1.0.0a3'
```

Then follow the [getting-started guide](apps/site/app/guides/getting_started/content.md), which also covers installing from this checkout if your package index does not yet have the alpha. The [`examples/hello`](examples/hello) app is the smallest runnable project.

## Repository Structure

- [`packages/chano`](packages/chano): Core `chano` framework package (file-system routing, `msgspec` validation, OpenAPI generation, and Vercel Build Output API v3 bundling).
- [`packages/chano-htmx`](packages/chano-htmx): HTMX request helpers, response headers, HTML fragments, and layouts for Chano.
- [`apps/site`](apps/site): The Chano app behind `chanochano.com`; its guides and reference pages are prerendered as complete HTML documents.
- [`examples/hello`](examples/hello): A minimal Chano service.
- [`examples/fullstack`](examples/fullstack): A Next.js frontend and Chano backend deployed together.
- [`examples/htmx-incidents`](examples/htmx-incidents): Pulse, an incident console built with Chano, HTMX, and SQLite.

## Development

Tooling is [uv](https://docs.astral.sh/uv/), [ruff](https://docs.astral.sh/ruff/), and [ty](https://docs.astral.sh/ty/):

```sh
uv sync                                          # install workspace dependencies
uv run pytest                                    # run tests
uv run ruff format --check packages examples apps/site
uv run ruff check .                              # lint
uv run ty check                                  # type check
```

To preview the docs with Markdown reload and redirects for the legacy `/guides/` and `/reference/` links, run:

```sh
cd apps/site && uv run --package chano-docs uvicorn site_dev:create_app --factory --reload --reload-include '*.md'
```

See the [site README](apps/site/README.md) for local and deployed routing, the production build, how to add a page, and pre-merge preview checks.

## Releases

- Core `chano` releases are tagged `v<version>` (e.g. `v1.0.0a3`).
- Additional packages under `packages/<name>` are tagged `<name>-v<version>`.
