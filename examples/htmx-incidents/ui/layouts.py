# ruff: noqa: E501
"""Nested Boundary layouts for Pulse (HTMX 4 + Hyperscript + DaisyUI v5).

- ``root_shell`` lives in ``app/boundary.py`` (outermost ``<html>`` document).
- ``console_shell`` lives in ``app/(console)/boundary.py`` with
  ``target="#console-shell"`` so partial swaps targeting ``#console-main`` pass
  through unwrapped, swaps targeting ``#console-shell`` wrap only in
  ``console_shell``, and direct navigation / ``HX-Boosted`` requests wrap all
  the way out to ``root_shell``.
"""

from __future__ import annotations

from pathlib import Path

import htpy as h
from auth import SESSION_COOKIE, verify_session
from markupsafe import Markup
from store import store

from chano import Request, static_url
from ui.components import open_incident_badge

_PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"


def root_shell(body: str, request: Request) -> str:
    """Outermost HTML5 document layout."""
    css_href = static_url(
        "/app.css", base_path=request.base_path, public_dir=_PUBLIC_DIR
    )
    doc = h.html(
        lang="en",
        data_theme="corporate",
        _=(
            "on load "
            "if localStorage.pulseTheme set my @data-theme to localStorage.pulseTheme"
        ),
    )[
        h.head[
            h.meta(charset="utf-8"),
            h.meta(name="viewport", content="width=device-width, initial-scale=1"),
            h.title["Pulse — Serverless Incident Command"],
            h.link(rel="stylesheet", href=css_href),
            # HTMX 4.0.2 core + hx-sse extension + Hyperscript
            h.script(
                src="https://cdn.jsdelivr.net/npm/htmx.org@4.0.2/dist/htmx.min.js",
                defer=True,
            ),
            h.script(
                src="https://cdn.jsdelivr.net/npm/htmx.org@4.0.2/dist/ext/hx-sse.min.js",
                defer=True,
            ),
            h.script(
                src="https://unpkg.com/hyperscript.org@0.9.14",
                defer=True,
            ),
        ],
        h.body(class_="min-h-screen bg-base-200 text-base-content antialiased")[
            Markup(body),
            # Global OOB toast target (populated via Fragment(..., OOB(toast(...), target="#toast-container")))
            h.div(
                id="toast-container",
                class_="toast toast-end toast-bottom z-50",
                aria_live="polite",
            ),
        ],
    ]
    return f"<!doctype html>\n{doc}"


def _command_palette_modal() -> h.Element:
    """Global Cmd+K / Ctrl+K command palette powered by Hyperscript + HTMX 4."""
    return h.dialog(
        id="cmd-palette",
        class_="modal",
        _=(
            "on keydown[key=='k' and (metaKey or ctrlKey)] from window "
            "halt the event then call me.showModal() then call #cmd-search.focus()"
        ),
    )[
        h.div(class_="modal-box p-0 max-w-lg overflow-hidden")[
            h.div(class_="p-3 border-b border-base-300 flex items-center gap-2")[
                h.input(
                    id="cmd-search",
                    type="search",
                    name="q",
                    placeholder="Jump to incident or filter by service...",
                    class_="input input-ghost input-sm w-full focus:outline-none",
                    hx_get="/incidents",
                    hx_target="#console-main",
                    hx_push_url="true",
                    hx_trigger="keyup[key=='Enter']",
                    _="on keyup[key=='Enter'] call #cmd-palette.close()",
                ),
                h.kbd(class_="kbd kbd-xs")["ESC"],
            ],
            h.ul(class_="menu menu-sm p-2")[
                h.li(class_="menu-title")["Quick Actions"],
                h.li[
                    h.button(
                        type="button",
                        _=(
                            "on click call #cmd-palette.close() "
                            "then call #declare-incident-modal.showModal()"
                        ),
                    )["Declare new incident"]
                ],
                h.li[
                    h.a(
                        href="/incidents",
                        hx_get="/incidents",
                        hx_target="#console-main",
                        hx_push_url="true",
                        _="on click call #cmd-palette.close()",
                    )["View all incidents"]
                ],
                h.li[
                    h.a(
                        href="/services",
                        hx_get="/services",
                        hx_target="#console-main",
                        hx_push_url="true",
                        _="on click call #cmd-palette.close()",
                    )["Manage service catalog"]
                ],
                h.li[h.a(href="/status")["Open public /status page (ISR)"]],
            ],
        ],
        h.form(method="dialog", class_="modal-backdrop")[h.button["close"]],
    ]


async def console_shell(body: str, request: Request) -> str:
    """Inner authenticated console layout (DaisyUI drawer + navbar + Cmd+K)."""
    stats = await store.stats()
    user = verify_session(request.cookies.get(SESSION_COOKIE))
    current_path = request.path

    def _nav_link(href: str, label: str, extra: h.Element | None = None) -> h.Element:
        active = current_path.startswith(href)
        cls = "active font-semibold" if active else ""
        return h.li[
            h.a(
                href=href,
                hx_get=href,
                hx_target="#console-main",
                hx_push_url="true",
                class_=f"flex items-center justify-between {cls}",
                _="on click set #console-drawer.checked to false",
            )[h.span[label], extra]
        ]

    shell = h.div(id="console-shell", class_="drawer lg:drawer-open min-h-screen")[
        h.input(id="console-drawer", type="checkbox", class_="drawer-toggle"),
        h.div(class_="drawer-content flex flex-col")[
            # Top navbar
            h.header(
                class_="navbar bg-base-100 border-b border-base-300 px-4 sticky top-0 z-30"
            )[
                h.div(class_="flex-none lg:hidden")[
                    h.label(
                        for_="console-drawer",
                        aria_label="Open navigation",
                        class_="btn btn-square btn-ghost btn-sm",
                    )["☰"]
                ],
                h.div(class_="flex-1 gap-2")[
                    h.button(
                        type="button",
                        class_="btn btn-ghost btn-sm font-normal opacity-70 border border-base-300",
                        _="on click call #cmd-palette.showModal() then call #cmd-search.focus()",
                    )[
                        h.span["Quick search..."],
                        h.kbd(class_="kbd kbd-xs ml-4")["⌘K"],
                    ]
                ],
                h.div(class_="flex-none flex items-center gap-2")[
                    # DaisyUI theme switcher persisted via Hyperscript
                    h.select(
                        aria_label="Theme",
                        class_="select select-bordered select-xs",
                        _=(
                            "on load if localStorage.pulseTheme set my.value to localStorage.pulseTheme "
                            "on change set localStorage.pulseTheme to my.value "
                            "then set <html/>'s @data-theme to my.value"
                        ),
                    )[
                        h.option(value="corporate")["Corporate"],
                        h.option(value="night")["Night"],
                        h.option(value="light")["Light"],
                        h.option(value="dark")["Dark"],
                    ],
                    (
                        h.span(class_="text-xs opacity-70 hidden sm:inline")[user.name]
                        if user
                        else None
                    ),
                    h.button(
                        type="button",
                        class_="btn btn-ghost btn-xs",
                        hx_post="/logout",
                    )["Sign out"],
                ],
            ],
            # Inner swap pane (partial swaps targeting #console-main pass through console_shell)
            h.main(id="console-main", class_="p-6 max-w-6xl mx-auto w-full flex-1")[
                Markup(body)
            ],
        ],
        # Sidebar drawer
        h.aside(class_="drawer-side z-40")[
            h.label(
                for_="console-drawer",
                aria_label="Close navigation",
                class_="drawer-overlay",
            ),
            h.div(
                class_="w-64 min-h-full bg-base-100 border-r border-base-300 flex flex-col justify-between p-4"
            )[
                h.div(class_="space-y-4")[
                    h.a(
                        href="/",
                        class_="flex items-center gap-2 px-2 text-lg font-bold tracking-tight",
                    )[
                        h.span(class_="w-2.5 h-2.5 rounded-full bg-error"),
                        "Pulse",
                        h.span(class_="badge badge-xs badge-ghost font-mono")["htmx 4"],
                    ],
                    h.ul(class_="menu menu-sm gap-1 p-0")[
                        h.li(class_="menu-title")["Operations"],
                        _nav_link(
                            "/incidents",
                            "Incidents",
                            open_incident_badge(stats.open_count),
                        ),
                        _nav_link("/services", "Services"),
                        h.li(class_="menu-title mt-4")["External"],
                        h.li[h.a(href="/status")["Public Status (ISR) ↗"]],
                        h.li[h.a(href="/docs")["OpenAPI Spec ↗"]],
                    ],
                ],
                h.div(class_="text-xs opacity-50 px-2 font-mono")["Chano · chano-htmx"],
            ],
        ],
        _command_palette_modal(),
    ]
    return str(shell)
