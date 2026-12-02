"""HTML error recovery for Chano HTMX boundaries."""

from typing import Any

from chano import Failure, Recover, View, recover_view


def html_error_recover(
    view: View[Failure[Any]], *, validation_status: int = 422
) -> Recover:
    """Render failures for HTML requests; leave other representations unchanged."""
    return recover_view("text/html", view, validation_status=validation_status)
