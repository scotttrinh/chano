# ruff: noqa: E501
"""Views for cookie session sign-in (``/login``)."""

from __future__ import annotations

import htpy as h
from models import LoginPage, LoginResult
from ui.components import error_alert
from ui.meta import PageMeta

from chano import Depends, Rendered
from chano_htmx import Htmx, HxHeaders, get_htmx


def login_page_view(page: LoginPage) -> Rendered[PageMeta]:
    return Rendered(login_view(page), meta=PageMeta(title="Sign in"))


def login_success_view(
    result: LoginResult,
    hx: Htmx = Depends(get_htmx),
) -> Rendered[PageMeta]:
    target = hx.url(result.next_url)
    if hx.request:
        return Rendered(
            "",
            meta=PageMeta(title="Signed in"),
            headers=HxHeaders().redirect(target),
        )
    content = h.div(class_="min-h-[80vh] flex items-center justify-center px-4")[
        h.div(
            class_="card bg-base-100 border border-base-300 shadow-md w-full max-w-md"
        )[
            h.div(class_="card-body space-y-3 text-center")[
                h.h1(class_="text-xl font-bold")[f"Signed in as {result.user.name}"],
                h.a(href=target, class_="btn btn-primary btn-sm")[
                    "Continue to Console →"
                ],
            ]
        ]
    ]
    return Rendered(content, meta=PageMeta(title="Signed in"))


def login_view(page: LoginPage) -> h.Element:
    return h.div(class_="min-h-[80vh] flex items-center justify-center px-4")[
        h.div(
            class_="card bg-base-100 border border-base-300 shadow-md w-full max-w-md"
        )[
            h.div(class_="card-body space-y-4")[
                h.div[
                    h.h1(class_="card-title text-2xl")["Sign in to Pulse"],
                    h.p(class_="text-sm opacity-70")[
                        "Incident Command Console — demo password is ",
                        h.code(class_="font-mono")["pulse"],
                    ],
                ],
                h.div(id="login-errors")[
                    error_alert(page.error) if page.error else None
                ],
                h.form(
                    {
                        "id": "login-form",
                        "method": "post",
                        "action": "/login",
                        "hx-post": "/login",
                        "hx-target": "#login-errors",
                        "hx-swap": "innerHTML",
                        "hx-status:401": "target:#login-errors swap:innerHTML",
                        "hx-status:422": "target:#login-errors swap:innerHTML",
                        "class": "space-y-3",
                    }
                )[
                    h.input(type="hidden", name="next_url", value=page.next_url),
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[h.span(class_="label-text")["Email"]],
                        h.input(
                            id="login-email",
                            type="email",
                            name="email",
                            required=True,
                            placeholder="maya@pulse.dev",
                            class_="input input-bordered w-full",
                        ),
                    ],
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[h.span(class_="label-text")["Password"]],
                        h.input(
                            id="login-password",
                            type="password",
                            name="password",
                            required=True,
                            placeholder="•••••",
                            class_="input input-bordered w-full",
                        ),
                    ],
                    h.button(type="submit", class_="btn btn-primary w-full")[
                        "Sign In",
                        h.span(
                            class_="loading loading-spinner loading-xs htmx-indicator"
                        ),
                    ],
                ],
                h.div(class_="divider text-xs opacity-60")["Quick-fill demo account"],
                h.div(class_="flex flex-wrap gap-2")[
                    h.button(
                        type="button",
                        class_="btn btn-xs btn-outline flex-1",
                        _=(
                            "on click set #login-email.value to 'maya@pulse.dev' "
                            "then set #login-password.value to 'pulse'"
                        ),
                    )["Maya (Commander)"],
                    h.button(
                        type="button",
                        class_="btn btn-xs btn-outline flex-1",
                        _=(
                            "on click set #login-email.value to 'alex@pulse.dev' "
                            "then set #login-password.value to 'pulse'"
                        ),
                    )["Alex (Responder)"],
                ],
            ]
        ]
    ]
