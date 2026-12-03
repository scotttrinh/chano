"""Run the docs locally with the same section-index redirects as Vercel."""

from pathlib import Path

import chano
from chano import Chano, RedirectResponse, Request

SITE = Path(__file__).resolve().parent


def _canonical_index(request: Request) -> RedirectResponse:
    location = request.path.removesuffix("/")
    if query := request.scope.get("query_string"):
        location += "?" + query.decode("ascii")
    return RedirectResponse(location, status_code=308)


def create_app(site: Path = SITE) -> Chano:
    app = chano.create_app(site / "app", public_dir=site / "public")
    for path in ("/guides/", "/reference/"):
        app.add_route(path, _canonical_index, ["GET"], include_in_schema=False)
    return app
