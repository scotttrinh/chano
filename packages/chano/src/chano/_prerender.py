"""Serve immutable build snapshots for prerender requests requiring negotiation."""

from collections.abc import Callable

from chano.app import Chano
from chano.representations import _ViewlessRepresentation, select_representation
from chano.requests import Request
from chano.responses import Response
from chano.status import NotAcceptable


def _page(
    media_type: str, content_type: str, content: bytes
) -> Callable[[Request], Response]:
    candidates = (_ViewlessRepresentation(media_type, media_type),)
    body = content

    def serve(request: Request) -> Response:
        accept = ", ".join(request.header_values("accept"))
        if select_representation(accept, candidates) is None:
            return NotAcceptable(
                f"Cannot satisfy Accept header {accept!r}", headers={"vary": "Accept"}
            )
        return Response(body, headers={"content-type": content_type, "vary": "Accept"})

    return serve


def snapshot_app(pages: dict[str, tuple[str, str, bytes]]) -> Chano:
    app = Chano(docs=False)
    for path, (media_type, content_type, content) in pages.items():
        app.add_route(path, _page(media_type, content_type, content), ["GET"])
    return app
