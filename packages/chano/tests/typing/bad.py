"""Rejected Outcomes and checked Depends mistakes — each marked line must fail `ty`."""

from __future__ import annotations

from datetime import timedelta

import msgspec

from chano import (
    Boundary,
    Bundle,
    CallNext,
    Depends,
    GenericRepresentation,
    HTTPBearer,
    MultipartBodyDecoder,
    Prerender,
    QueueConfig,
    Rendered,
    Representation,
    Request,
    Response,
    Revalidate,
    RouteConfig,
    ScheduleConfig,
    ServerSentEvent,
    SSEResponse,
    Upload,
    View,
    represent_html,
    represent_json,
    represent_markdown,
    representation,
)
from chano.status import (
    OK,
    Accepted,
    BadRequest,
    Created,
    Forbidden,
    NoContent,
    NotFound,
    Unauthorized,
)


class Item(msgspec.Struct):
    id: int
    name: str


class User(msgspec.Struct):
    name: str


class Problem(msgspec.Struct):
    title: str


class Document[T](msgspec.Struct):
    data: T


class ItemNotFound(NotFound[Problem]):
    """No item has this ID."""


class ApiCreated[T](Created[Document[T]]):
    def __init__(self, data: T, *, headers: dict[str, str] | None = None) -> None:
        super().__init__(Document(data), headers=headers)


bearer = HTTPBearer()


def current_user(token: str = Depends(bearer)) -> User | Unauthorized:
    return User(name="scott")


def undeclared_failure(item_id: int) -> Item | ItemNotFound:
    if item_id == 0:
        return Forbidden("nope")  # type-error
    return Item(id=item_id, name="x")


def wrong_status_class(item: Item) -> Created[Item]:
    return NotFound("wrong")  # type-error


def wrong_body_for_status(item_id: int) -> Item | ItemNotFound:
    if item_id == 0:
        return ItemNotFound("not a Problem")  # type-error
    return Item(id=item_id, name="x")


def body_paired_with_wrong_status(item: Item) -> Created[Item] | NotFound[Problem]:
    return Created(Problem(title="wrong branch"))  # type-error


def bare_value_where_created_declared(item: Item) -> Created[Item]:
    return item  # type-error


def raw_created_where_envelope_declared(item: Item) -> ApiCreated[Item]:
    return Created(item)  # type-error


def wrong_depends_param_type(user: str = Depends(current_user)) -> str:  # type-error
    return user


def bad_recover_return(request: Request, error: Exception) -> str:
    return str(error)


def bad_sync_wrap(request: Request, call_next: CallNext) -> Response:
    return NotFound("sync")


bad_boundary_recover = Boundary(recover=[bad_recover_return])  # type-error
bad_boundary_wrap = Boundary(wrap=[bad_sync_wrap])  # type-error
bad_boundary_guard = Boundary(guards=[123])  # type-error


# --- Representations, views, stacking, third-party protocols, and Rendered[M] ---


class Incident(msgspec.Struct):
    id: str
    title: str


class IncidentList(msgspec.Struct):
    items: list[Incident]


class OtherModel(msgspec.Struct):
    name: str


class RequestMeta(msgspec.Struct):
    host: str


class PageMeta(msgspec.Struct):
    title: str
    nav: str = ""


class OtherMeta(msgspec.Struct):
    crumb: str


def get_meta() -> RequestMeta:
    return RequestMeta(host="example.com")


def incidents_page(data: IncidentList) -> str:
    return f"<h1>{len(data.items)}</h1>"


def incidents_md(data: IncidentList) -> str:
    return f"# {len(data.items)}"


def other_page(data: OtherModel) -> str:
    return data.name


def other_md(data: OtherModel) -> str:
    return data.name


def other_page_with_meta(
    data: OtherModel,
    meta: RequestMeta = Depends(get_meta),
) -> str:
    return f"{meta.host}: {data.name}"


def bad_return_sync(data: IncidentList) -> int:
    return 42


async def bad_return_async(data: IncidentList) -> int:
    return 42


represent_csv = representation("text/csv")


def csv_rep[T](view: View[T]) -> Representation[T]:
    return Representation("text/csv", view)


def incidents_csv(data: IncidentList) -> str:
    return "\n".join(i.id for i in data.items)


def other_csv(data: OtherModel) -> str:
    return data.name


# Q1: Stacking negative cases (pins against the bounded-type-variable return trap)
@represent_html(other_page)  # type-error
@represent_markdown(incidents_md)
async def neg_stack2_top_wrong(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(other_md)  # type-error
def neg_stack2_bottom_wrong_sync(
    q: str = "",
) -> OK[IncidentList] | Created[IncidentList] | BadRequest:
    return OK(IncidentList(items=[]))


@represent_html(other_page)  # type-error
@represent_markdown(incidents_md)
async def neg_stack_bodyless_wrong(
    q: str = "",
) -> OK[IncidentList] | Accepted[None] | NoContent | NotFound:
    return NoContent()


@represent_html(incidents_page)
@represent_markdown(incidents_md)  # type-error
async def neg_mixed_ok() -> OK[IncidentList] | OK[OtherModel]:
    return OK(IncidentList(items=[]))


# Q2: View-less representations
Representation("application/json")  # type-error


@represent_json  # type-error
async def neg_json_non_outcome_async() -> str:
    return "hi"


@represent_json  # type-error
def neg_json_non_outcome_sync() -> int:
    return 1


@represent_json
@represent_html(other_page)  # type-error
@represent_markdown(incidents_md)
async def neg_json_top_masks_nothing(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(other_page)  # type-error
@represent_json
@represent_markdown(incidents_md)
async def neg_json_middle_masks_nothing(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(other_md)  # type-error
@represent_json
async def neg_json_bottom_masks_nothing(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Q3: Third-party negative cases
@represent_html(incidents_page)
@represent_csv(other_csv)  # type-error
async def neg_third_party_factory_stacked(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@csv_rep(other_csv)  # type-error
async def neg_third_party_object_stacked(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Q4: Calling 3-deep stacked handler with wrong argument type
@represent_html(incidents_page)
@represent_markdown(incidents_md)
@represent_csv(incidents_csv)
async def _stack3_async(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


async def neg_call_wrong_arg() -> None:
    _ = await _stack3_async(123)  # type-error


# Q5: View with extra parameters + wrong payload under stacking
@represent_html(other_page_with_meta)  # type-error
@represent_markdown(incidents_md)
async def neg_extra_params_wrong_payload(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Q6: View returning int (sync and async) rejected
@represent_html(bad_return_sync)  # type-error
async def neg_bad_return_sync() -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(bad_return_async)  # type-error
async def neg_bad_return_async() -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Q7: Error quality in 3-deep stack (wrong at top, middle, bottom)
@represent_html(other_page)  # type-error
@represent_markdown(incidents_md)
@represent_csv(incidents_csv)
async def neg_stack3_top_wrong(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(other_md)  # type-error
@represent_csv(incidents_csv)
async def neg_stack3_middle_wrong(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(incidents_md)
@represent_csv(other_csv)  # type-error
async def neg_stack3_bottom_wrong(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Rendered[M] metadata checks (pins the two-overload __init__ against silent regression)
def page_wrong_meta(data: IncidentList) -> Rendered[PageMeta]:
    return Rendered("<p>x</p>", meta=OtherMeta(crumb="a"))  # type-error


def page_missing_meta(data: IncidentList) -> Rendered[PageMeta]:
    return Rendered("<p>x</p>")  # type-error


QueueConfig()  # type-error
QueueConfig(topic="jobs", max_concurency=10)  # type-error
QueueConfig(topic="jobs", retry_after=1.5)  # type-error
ScheduleConfig()  # type-error
ScheduleConfig(cron=timedelta(minutes=30))  # type-error
ScheduleConfig(cron="0 * * * *", timezone=timedelta())  # type-error
RouteConfig(isloate=True)  # type-error
RouteConfig(cache=True)  # type-error
RouteConfig(max_duration=1.5)  # type-error
Bundle(1.5)  # type-error
Prerender(bypass_token="secret")  # type-error
Revalidate()  # type-error
Revalidate(after="30 seconds")  # type-error
ServerSentEvent(retry=1.5)  # type-error
SSEResponse([], ping="1 second")  # type-error
Response().set_cookie("example", max_age=1.5)  # type-error
cache_seconds: float = Revalidate(after=1).after  # type-error
retry_milliseconds: int | None = ServerSentEvent(retry=1500).retry  # type-error


def invalid_upload(file: Upload) -> str:
    return file.content  # type-error


invalid_uploads: list[Upload] = [b"not an Upload"]  # type-error
invalid_decoder = MultipartBodyDecoder(max_parts="many")  # type-error


def shape_other(data: OtherModel) -> dict[str, OtherModel]:
    return {"data": data}


Representation("application/json", other_page, shape=shape_other)  # type-error


@Representation("application/json", shape=shape_other)  # type-error
async def neg_shape_payload() -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


def to_document[X](data: X) -> dict[str, X]:
    return {"data": data}


represent_document = GenericRepresentation(
    "application/vnd.document+json", shape=to_document
)


@represent_html(other_page)  # type-error
@represent_document
async def neg_envelope_masks_nothing() -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))
