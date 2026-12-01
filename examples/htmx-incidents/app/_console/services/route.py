"""Service catalog list and creation (``/services``)."""

from __future__ import annotations

from models import CreateServiceForm, Service, ServiceCatalog
from store import store
from ui.components import toast
from ui.meta import PageMeta

from chano import Rendered, represent_html, represent_json
from chano.status import OK, Conflict, Created
from chano_htmx import Fragment, Partial

from .views import service_card, service_catalog_view


def _services_html_view(catalog: ServiceCatalog) -> Rendered[PageMeta]:
    return Rendered(
        service_catalog_view(catalog),
        meta=PageMeta(title="Services", active_nav="services"),
    )


def _created_service_view(svc: Service) -> Rendered[PageMeta]:
    return Rendered(
        Fragment(
            service_card(svc, 0),
            Partial(
                toast(f"Registered service {svc.name}"),
                target="#toast-container",
                swap="beforeend",
            ),
        ),
        meta=PageMeta(title="Services", active_nav="services"),
    )


@represent_html(_services_html_view)
@represent_json
async def GET() -> OK[ServiceCatalog]:
    return OK(await store.list_services())


@represent_html(_created_service_view)
@represent_json
async def POST(form: CreateServiceForm) -> Created[Service] | Conflict:
    try:
        svc = await store.create_service(form)
    except ValueError as exc:
        return Conflict(str(exc))
    return Created(svc)
