---
title: Representations and layouts
description: Serve HTML and JSON from one handler, wrap full pages or HTMX fragments, and choose how to cache a public page.
lede: A representation decides what the client receives. A layout decides how much of the surrounding page to include. Neither requires a second route for the same data.
section: guides
order: 5
nav_title: Representations and layouts
---

## Serve HTML and JSON at the same URL

In a [Chano project](/guides/getting-started), create `app/greeting/route.py`. Return the value once and put the HTML-specific work in a view. The view receives the successful outcome’s payload, not the `OK` wrapper:

```python
# app/greeting/route.py
from html import escape

from chano import represent_html, represent_json
from chano.status import OK


def greeting_html(name: str) -> str:
    return f"<h1>Hello, {escape(name)}!</h1>"


@represent_html(greeting_html)
@represent_json
def GET(name: str = "Ada") -> OK[str]:
    return OK(name)
```

With `uv run chano dev` running, try both clients:

```sh
curl -H 'Accept: text/html' 'http://127.0.0.1:8000/greeting?name=Ada'
curl -H 'Accept: application/json' 'http://127.0.0.1:8000/greeting?name=Ada'
```

The first response is `<h1>Hello, Ada!</h1>`; the second is the JSON string `"Ada"`. Explicit declarations **replace** implicit JSON, so keep `@represent_json` if API clients need it. The top decorator wins when the client has no preference. For a weighted `Accept` header, the most specific matching range sets each candidate’s quality; `q=0` excludes it. If none is acceptable, this route returns 406. If a handler's return type also allows a raw `Response`, the handler still runs: a raw response passes through, while a negotiated result is rejected with 406. Negotiated responses vary on `Accept`.

Use `@represent_markdown(view)` for Markdown or `representation("text/csv")(view)` for another media type. A view may return a string, an HTML-safe object, or `Rendered(content, headers=..., meta=...)` to pass headers and layout metadata. String views are markup: escape user data or use an HTML builder that does so. Raw responses, failures, and bodyless outcomes do not pass through success views.

For an error page, import `recover_view` from `chano` and register `Boundary(recover=[recover_view("text/html", error_view)])`. The error view receives the `Failure`, shares dependencies with the handler, and can supply layout metadata. The hook runs only for the selected media type and preserves the failure’s status and cookies. `chano_htmx.html_error_recover(error_view)` is the HTML shorthand.

## Shape JSON with a reusable envelope

Use `Representation(media_type, shape=...)` when a client needs a different JSON structure, not pre-rendered text. A shape receives the successful payload and can be sync or async. It can take a `Request` or use `Depends` and `Query` like a handler. Chano encodes the returned value, preserves the outcome’s status, headers, and cookies, and uses the representation’s media type. Layouts never wrap shaped responses. A returned `Failure` goes through error recovery instead.

Pass exactly one of `view` and `shape`. A `str` returned by a shape becomes a JSON string, while a `str` returned by a view is sent as text. Shapes must return data, not `Rendered`, HTML-safe objects, or a `Response`.

For a package that supplies an envelope for any payload, build the decorator with `GenericRepresentation`. It binds the payload type when applied to a handler, so type checking still catches a mismatched view stacked above it:

```python
from chano import GenericRepresentation
from chano.status import OK
from msgspec import Struct


class Document[T](Struct):
    data: T


def to_document[T](data: T) -> Document[T]:
    return Document(data)


represent_document = GenericRepresentation(
    "application/vnd.example+json", shape=to_document
)


@represent_document
def GET() -> OK[str]:
    return OK("Ada")
```

This route returns `{"data":"Ada"}`; `/openapi.json` documents the schema for `Document[str]` under `application/vnd.example+json`. If the shape only accepts one payload type, use `Representation` instead so the type checker can enforce that constraint.

## Wrap a full page; omit the shell for a partial request

A `boundary.py` applies to the routes below it. For ordinary HTML, `Boundary(layouts=(Layout(shell),))` wraps the HTML view; nested shells wrap from the innermost boundary out. JSON is unaffected. With the optional `chano-htmx` package, use its `layout()` helper instead to let HTMX 4 request headers choose a document or fragment:

```python
# app/greeting/boundary.py
from chano import Boundary
from chano_htmx import layout


def shell(body: str) -> str:
    return f'<!doctype html><title>Greeting</title><main id="greeting">{body}</main>'


boundary = Boundary(layouts=(layout(shell, slot="#greeting"),))
```

Repeat the HTML request: a normal navigation now gets the document with `<main id="greeting">`. To request just that element’s contents, send the headers an HTMX partial swap would send:

```sh
curl -H 'Accept: text/html' -H 'HX-Request: true' -H 'HX-Target: main#greeting' \
  http://127.0.0.1:8000/greeting
```

The response is `<h1>Hello, Ada!</h1>` without a second `<main>`. A matching slot can append an `on_slot` update; a partial request without a matching slot gets the view alone. Boosted requests, history restoration, and explicit `HX-Request-Type: full` get a full document. The helper declares the relevant `Vary` headers. It does not install a browser script: load HTMX 4 in your own shell if you want the browser to issue swaps. See [Pulse’s HTMX example](https://github.com/scotttrinh/chano/tree/main/examples/htmx-incidents) for `Depends(get_htmx)`, targeted fragments, response headers, and SSE updates.

## Build and link static assets

Write generated assets under `public/`. If you use a compiler, configure the command you already run in `pyproject.toml`. For example, a project with the Tailwind CLI installed and a `styles/app.css` input can use:

```toml
[[tool.chano.assets]]
build = "npx @tailwindcss/cli -i styles/app.css -o public/app.css --minify"
dev = "npx @tailwindcss/cli -i styles/app.css -o public/app.css --watch"
```

`chano build` runs the build command before prerendering and copying assets. `chano dev` starts the optional watcher and stops it on exit. You can skip both commands for a hand-written `public/app.css`.

Use `static_url("/app.css")` from `chano` when rendering a link. It returns `/app.css?v=<content digest>`: in development it hashes the file on disk, and built functions use the generated manifest. For a prefixed app, pass `base_path=request.base_path` from the view or layout. A missing file can produce an unversioned URL in development; a missing manifest entry with hashing enabled raises `FileNotFoundError` in a build or deployed function.

## Cache a single public representation

Choose a **separate, public** URL for a cached document. Do not cache the personalized greeting above or a page that varies by user. Cached GET/HEAD routes support at most one representation and must agree if both methods are declared. They render full layouts, not HTMX fragments.

| Route setting | When the document is made | What serves it on Vercel |
| --- | --- | --- |
| `RouteConfig(cache=Prerender())` | The build runs GET on a static path and requires a 200. | GET/HEAD reuse the frozen bytes. Simple `Accept` values go to the static file; a shared snapshot function handles other values and can return 406. |
| `RouteConfig(cache=Revalidate(after=60))` | Vercel caches the function response with a 60-second expiration. | A dedicated ISR function generates the single representation. In production it does not negotiate another format or reject an incompatible `Accept`; local dev still negotiates. |

Export the selected config as `route` in `route.py`. Pass a `timedelta` to `Revalidate(after=...)` for explicit units, or a number in seconds. For HTML and JSON that must both be cached, give each format a distinct URL, such as `/status` and `/status.json`. See [Deploying to Vercel](/guides/deploying-to-vercel) for routing precedence and the emitted artifacts.
