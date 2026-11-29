"""Console route-group Boundary (``app/(console)/``).

- ``require_console_auth`` redirects unauthenticated HTML/HTMX requests to
  ``/login`` and returns ``401`` for JSON API clients.
- ``layout(console_shell, target="#console-shell")`` wraps direct navigations
  and ``HX-Boosted`` requests in the DaisyUI drawer shell, wraps targeted swaps
  of ``#console-shell`` without re-wrapping in ``root_shell``, and passes
  through partial swaps targeting elements inside ``#console-main``.
"""

from __future__ import annotations

from auth import require_console_auth
from ui.layouts import console_shell

from chano import Boundary
from chano_htmx import layout

boundary = Boundary(
    guards=(require_console_auth,),
    wrap=(layout(console_shell, target="#console-shell"),),
)
