# Chano

> A lightweight Vercel serverless Python framework

## Required skills

- Jujutsu for version control: ./.agents/skills/jujutsu/SKILL.md
- lat.md for project wiki: ./.agents/skills/lat-md/SKILL.md

## Choosing tests

Start with what an app author or client can observe: send a request, run `chano`, or invoke the built function. When dev and deployment promise the same behavior, exercise both against the same expected result. Use Hypothesis for invariants over many inputs; keep a specific example when its failure would explain a distinct behavioral regression. A refactor that preserves those behaviors should not require rewriting assertions about private objects or call sequences.

## Useful commands

- uv run pytest
- uv run pytest -m "not slow"
- uv run ty check
- uv run ruff check .
- uv run ruff format --check packages examples apps/site/build.py
- lat check
- gh actions-lock (updates `.github/workflows/actions.lock` after editing GitHub Actions pins)
- uvx zizmor . (audits `.github/workflows/` and the lockfile)
