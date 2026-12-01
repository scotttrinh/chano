"""Root Boundary for Pulse.

Applies across the entire application:
- ``html_error_recover(render_error)``: turns 422 validation errors and HTTP
  ``Failure``s into DaisyUI alert fragments when ``request.representation`` is
  ``text/html``, while keeping JSON errors for API clients.
- ``layout(root_shell)``: wraps full ``text/html`` responses in
  ``<!doctype html>`` and automatically skips partial HTMX swaps, JSON,
  Markdown, SSE, and redirects.
"""

from __future__ import annotations

from ui.components import render_error
from ui.layouts import root_shell

from chano import Boundary
from chano_htmx import html_error_recover, layout

boundary = Boundary(
    recover=(html_error_recover(render_error),),
    layouts=(layout(root_shell),),
)
