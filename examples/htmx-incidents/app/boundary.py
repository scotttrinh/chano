"""Root Boundary for Pulse.

Applies across the entire application:
- ``html_error_recover(render_error)``: turns 422 validation errors and HTTP
  ``Failure``s into DaisyUI alerts for HTML clients.
- ``recover_as(render_problem)``: serves RFC 9457 Problem JSON for JSON clients.
  The root recoveries also produce the static HTML and JSON 404 pages at build time.
- ``layout(root_shell)``: wraps full ``text/html`` responses in
  ``<!doctype html>`` and automatically skips partial HTMX swaps, JSON,
  Markdown, SSE, and redirects.
"""

from __future__ import annotations

from ui.components import render_error, render_problem
from ui.layouts import root_shell

from chano import Boundary, recover_as
from chano_htmx import html_error_recover, layout

boundary = Boundary(
    recover=(
        html_error_recover(render_error),
        recover_as(
            render_problem,
            media_type="application/problem+json",
            when=("application/json",),
        ),
    ),
    layouts=(layout(root_shell),),
)
