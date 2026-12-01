# ruff: noqa: E501
"""Views for sign-out (``POST /logout``)."""

from __future__ import annotations

import htpy as h
from models import LogoutResult
from ui.meta import PageMeta

from chano import Depends, Rendered
from chano_htmx import Htmx, HxHeaders, get_htmx


def logout_success_view(
    result: LogoutResult,
    hx: Htmx = Depends(get_htmx),
) -> Rendered[PageMeta]:
    login_url = hx.url(result.redirect_to)
    if hx.request:
        return Rendered(
            "",
            meta=PageMeta(title="Signed out"),
            headers=HxHeaders().redirect(login_url),
        )
    content = h.div(class_="min-h-[80vh] flex items-center justify-center px-4")[
        h.div(
            class_="card bg-base-100 border border-base-300 shadow-md w-full max-w-md"
        )[
            h.div(class_="card-body space-y-3 text-center")[
                h.h1(class_="text-xl font-bold")["Signed out"],
                h.a(href=login_url, class_="btn btn-primary btn-sm")["Sign in again"],
            ]
        ]
    ]
    return Rendered(content, meta=PageMeta(title="Signed out"))
