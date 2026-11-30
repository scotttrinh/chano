"""Console route-group Boundary (``app/(console)/``).

- ``require_console_auth`` redirects unauthenticated HTML/HTMX requests to
  ``/login`` and returns ``401`` for JSON API clients.
- ``layout(console_shell, slot="#console-main", on_slot=console_updates)``
  wraps direct navigations and ``HX-Boosted`` requests in the DaisyUI drawer
  shell, skips both layouts on partial swaps targeting ``#console-main`` while
  appending ``<title>`` and ``#console-nav`` updates via ``on_slot``, and
  passes through all other partial swaps bare.
- ``bundle=Bundle(max_duration=30, memory=1024)`` deploys the console routes
  as one shared Vercel serverless function (except routes setting
  ``isolate = True``, such as the SSE stream).
"""

from __future__ import annotations

from auth import require_console_auth
from ui.layouts import console_shell, console_updates

from chano import Boundary, Bundle
from chano_htmx import layout

boundary = Boundary(
    guards=(require_console_auth,),
    layouts=(
        layout(
            console_shell,
            slot="#console-main",
            on_slot=console_updates,
        ),
    ),
    bundle=Bundle(max_duration=30, memory=1024),
)
