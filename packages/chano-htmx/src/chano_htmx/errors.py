"""HTML error recovery for Chano HTMX boundaries."""

from __future__ import annotations

from typing import Any

from chano.app import Recover
from chano.exceptions import RequestValidationError
from chano.layouts import _ERROR_MEDIA_TYPE_ATTR, _ERROR_VIEW_ATTR
from chano.params import Endpoint
from chano.representations import View, render_view_result
from chano.requests import Request
from chano.responses import Failure, Response


def html_error_recover(
    view: View[Failure[Any]],
    *,
    validation_status: int = 422,
) -> Recover:
    """Create a Chano ``Recover`` hook that renders failures with ``view`` for HTML.

    When ``request.representation`` is ``text/html``, invokes ``view(failure, ...)``
    (sharing the handler's request-scoped dependencies) and preserves the failure's
    status code (or ``validation_status`` for ``RequestValidationError``) and
    headers. Otherwise re-raises the failure so Chano's default JSON error
    handling runs.
    """
    view_endpoint = Endpoint(view, set(), leading_params=1)
    view_name = f"{view.__module__}.{getattr(view, '__qualname__', repr(view))}"

    async def _recover(request: Request, exc: Failure[Any]) -> Response:
        if (
            request.representation is None
            or request.representation.media_type != "text/html"
        ):
            raise exc

        status_code = (
            validation_status
            if isinstance(exc, RequestValidationError)
            else exc.status_code
        )
        headers = dict(exc.headers)
        headers.pop("content-type", None)
        headers.pop("content-length", None)

        result = await view_endpoint.call_with(exc, request=request)
        return render_view_result(
            result,
            status_code=status_code,
            headers=headers,
            appended_headers=list(exc._appended_headers),
            media_type="text/html",
            view_name=view_name,
        )

    setattr(_recover, _ERROR_VIEW_ATTR, view)
    setattr(_recover, _ERROR_MEDIA_TYPE_ATTR, "text/html")
    return _recover
