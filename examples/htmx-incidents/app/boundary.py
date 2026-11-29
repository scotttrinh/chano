"""Root Boundary for Pulse.

Applies across the entire application:
- ``negotiate(renderer)``: serves HTML fragments for HTMX 4 requests,
  HTML documents for browsers, JSON for API clients, and 406 otherwise.
- ``html_error_recover(renderer)``: turns 422 validation errors and HTTP
  ``Failure``s into DaisyUI alert fragments for HTML/HTMX clients while keeping
  JSON errors for API clients.
- ``layout(root_shell)``: wraps full HTML responses in ``<!doctype html>`` and
  automatically passes through partial HTMX swaps, JSON, SSE, and redirects.
"""

from __future__ import annotations

from ui.layouts import root_shell
from ui.renderer import renderer

from chano import Boundary
from chano_htmx import html_error_recover, layout, negotiate

boundary = Boundary(
    negotiate=(negotiate(renderer),),
    recover=(html_error_recover(renderer),),
    wrap=(layout(root_shell),),
)
