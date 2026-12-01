# Chano

A serverless-first Python web framework and supporting ecosystem, managed as a `uv` workspace monorepo.

## Repository Structure

- [`packages/chano`](packages/chano): Core `chano` framework package (file-system routing, `msgspec` validation, OpenAPI generation, and Vercel Build Output API v3 bundling).
- [`apps/site`](apps/site): Static documentation site for Chano (`chanochano.com`).
- [`examples`](examples): Standalone example applications (`hello`, `fullstack`).

## Development

Tooling is [uv](https://docs.astral.sh/uv/), [ruff](https://docs.astral.sh/ruff/), and [ty](https://docs.astral.sh/ty/):

```sh
uv sync                                                      # install workspace dependencies
uv run pytest                                                # run tests
uv run ruff format --check packages examples apps/site/build.py  # check formatting
uv run ruff check .                                          # lint
uv run ty check                                              # type check
```

## Releases

- Core `chano` releases are tagged `v<version>` (e.g. `v1.0.0a2`).
- Additional packages under `packages/<name>` are tagged `<name>-v<version>`.
