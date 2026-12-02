# Chano

A serverless-first Python web framework and supporting ecosystem, managed as a `uv` workspace monorepo.

## Install

For a new Python 3.13+ app, install the 1.0 alpha explicitly. A bare `chano` requirement can select the old `0.1.0` placeholder.

```sh
uv add --prerelease=allow 'chano==1.0.0a3'
uv add --dev --prerelease=allow 'chano[dev]==1.0.0a3'
```

If your package index does not yet have the alpha, follow the [getting-started guide](apps/site/content/guides/getting-started.md) to install from this checkout instead.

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
