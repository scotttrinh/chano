# Chano

A Python framework for seamless serverless usage

## Design

Chano combines typed handlers, `Depends`, and generated OpenAPI with Vercel's [Build Output API](https://vercel.com/docs/build-output-api). Dynamic routes are separate functions by default; routes that should deploy together can share a bundle.

## Install

In a Python 3.13+ project, pin the framework prerelease explicitly so uv does not select the `0.1.0` placeholder:

```sh
uv add --prerelease=allow 'chano==1.0.0a3'
uv add --dev --prerelease=allow 'chano[dev]==1.0.0a3'
```

The dev extra installs the local server and reloader without shipping them in your functions. If your index does not yet have this prerelease, see the local-checkout instructions in [Getting started](../../apps/site/content/guides/getting-started.md).

## Usage

Routes live in an `app/` directory where every folder is a valid Python
identifier. Each `route.py` exports functions named after HTTP methods:

```
app/route.py                      ->  /
app/api/hello/route.py            ->  /api/hello
app/api/items/item_id_/route.py   ->  /api/items/{item_id}
app/files/path__/route.py         ->  /files/{path:path}
app/_group/about/route.py         ->  /about
Boundary(segment="status.json")   ->  /status.json (in app/status_json/boundary.py)
public/                           ->  static files
```

```python
# app/api/items/item_id_/route.py
from typing import Annotated

from chano import Depends, HTTPBearer
from chano.status import Unauthorized
from msgspec import Meta, Struct


class Item(Struct):
    name: str
    price: Annotated[float, Meta(gt=0)]


bearer = HTTPBearer()


def current_user(token: str = Depends(bearer)) -> str | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return "scott"


def GET(item_id: int, verbose: bool = False):
    return {"item_id": item_id, "verbose": verbose}


async def PUT(item_id: int, item: Item, user: str = Depends(current_user)) -> Item:
    return item
```

A handler's signature declares its inputs, which are validated with
[msgspec](https://jcristharif.com/msgspec/) (invalid requests get a `422`):

- a parameter named after a dynamic segment (`item_id_/` or `Boundary(segment="{item_id}")`) comes from the path
- a model (a msgspec `Struct`, dataclass or attrs class) comes from the JSON
  body, decoded and validated in a single pass
- `user: User = Depends(fn)` is the result of calling `fn`, whose own signature is resolved
  the same way and whose `Response` branches short-circuit the request
- a `Request` annotation receives the raw request
- anything else is a query parameter; `Annotated[T, Query()]`, `Annotated[T, Header()]`,
  `Annotated[T, Cookie()]`, and `Annotated[T, Body()]` override the default

`token: str = Depends(HTTPBearer())` returns the token from `Authorization: Bearer <token>`
(or returns `Unauthorized`) and documents an HTTP bearer security scheme and `401` response in
`openapi.json`. Return types using `Outcome`, `Failure`, and `chano.status` declare status codes
and error responses directly for both static type checkers and OpenAPI.

Handlers can be sync or async, and return JSON-serializable data or a
`Response`.

```sh
uv run chano dev      # local server with reload
uv run chano build    # writes .vercel/output (Build Output API v3)
vercel deploy --prebuilt
```

By default, `chano build` emits one function per dynamic route. Use
`Boundary(bundle=True)` to group routes into one function or `isolate = True`
to keep a route out of its parent's bundle. A route with `prerender = True`
serves a build-time snapshot on GET/HEAD; `revalidate = 60` instead keeps a
dedicated function for incremental static regeneration. Prerender GET/HEAD
rewrites run before the filesystem lookup; ordinary dynamic rewrites run after it.

An independent route can set per-function options as module-level values:

```python
max_duration = 30  # seconds
memory = 1024  # MB
regions = ["iad1"]
```

Framework features that assume one long-lived app are adapted to this model
rather than run inside a function. The API docs are the first example: the
OpenAPI schema and Swagger UI are rendered at build time and served as static
files at `/openapi.json` and `/docs`, straight from the CDN.

The build vendors dependencies from `uv.lock` and serves `public/` as static
files. See the runnable [`examples/hello`](../../examples/hello) application.

## Development

Tooling is [uv](https://docs.astral.sh/uv/), [ruff](https://docs.astral.sh/ruff/) and [ty](https://docs.astral.sh/ty/):

```sh
uv sync                 # install dependencies
uv run pytest           # tests
uv run ruff format .    # format
uv run ruff check .     # lint
uv run ty check         # type check
```
