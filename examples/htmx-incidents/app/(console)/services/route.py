"""Service catalog list and creation (``/services``)."""

from __future__ import annotations

from models import CreateServiceForm, Service, ServiceCatalog
from store import store
from ui.components import service_card, toast

import chano_htmx as htmx
from chano import Depends
from chano.status import OK, Conflict, Created
from chano_htmx import Fragment, Htmx, Partial, get_htmx


async def GET() -> OK[ServiceCatalog]:
    return OK(await store.list_services())


async def POST(
    form: CreateServiceForm,
    hx: Htmx = Depends(get_htmx),
) -> Created[Service] | htmx.Created[Fragment] | Conflict:
    try:
        svc = await store.create_service(form)
    except ValueError as exc:
        return Conflict(str(exc))

    if not hx.request:
        return Created(svc)

    return htmx.Created(
        Fragment(
            service_card(svc, 0),
            Partial(
                toast(f"Registered service {svc.name}"),
                target="#toast-container",
                swap="beforeend",
            ),
        )
    )
