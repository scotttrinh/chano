"""Valid Outcomes and checked Depends usage — must pass `ty check`."""

from __future__ import annotations

import msgspec

from chano import (
    Boundary,
    CallNext,
    ClientDisconnect,
    Depends,
    ErrorDetail,
    HTTPBearer,
    Layout,
    LayoutMatch,
    Rendered,
    Representation,
    Request,
    RequestValidationError,
    Response,
    StreamingResponse,
    SupportsHtml,
    View,
    lazy,
    represent,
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
    NotModified,
    SeeOther,
    Unauthorized,
    UnprocessableContent,
)


class Item(msgspec.Struct):
    id: int
    name: str


class User(msgspec.Struct):
    name: str


class Problem(msgspec.Struct):
    title: str
    status: int


class Document[T](msgspec.Struct):
    data: T


class ItemNotFound(NotFound[Problem]):
    """No item has this ID."""


class ApiCreated[T](Created[Document[T]]):
    def __init__(self, data: T, *, headers: dict[str, str] | None = None) -> None:
        super().__init__(Document(data), headers=headers)


class ApiNotFound(NotFound[Problem]):
    media_type = "application/problem+json"

    def __init__(self, title: str) -> None:
        super().__init__(Problem(title=title, status=self.status))


bearer = HTTPBearer()


def current_user(token: str = Depends(bearer)) -> User | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return User(name="scott")


async def async_user(token: str = Depends(bearer)) -> User | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return User(name="scott")


def redirect_guard(request: Request) -> User | SeeOther:
    if not request.headers.get("x-session"):
        return SeeOther("/login")
    return User(name="scott")


def make_config() -> dict[str, str]:
    return {"env": "prod"}


get_config = lazy(make_config)


def get_item(item_id: int, user: User = Depends(current_user)) -> Item | ItemNotFound:
    if item_id == 0:
        return ItemNotFound(Problem(title="No such item", status=404))
    return Item(id=item_id, name=user.name)


async def get_item_async(
    item_id: int,
    user: User = Depends(async_user),
    cfg: dict[str, str] = Depends(get_config),
) -> OK[Item] | NotFound:
    if item_id == 0:
        return NotFound("gone")
    return OK(Item(id=item_id, name=f"{user.name}:{cfg['env']}"))


def create_item(item: Item) -> Created[Item]:
    return Created(item, headers={"location": f"/items/{item.id}"})


def create_enveloped(item: Item) -> ApiCreated[Item] | ApiNotFound:
    if not item.name:
        return ApiNotFound("missing name")
    return ApiCreated(item)


def delete_item(item_id: int) -> NoContent | NotFound:
    if item_id == 0:
        raise NotFound("gone")
    return NoContent()


def accept_job(item: Item) -> Accepted[Item] | Accepted[None]:
    if item.id == 0:
        return Accepted()
    return Accepted(item)


def check_etag() -> NotModified | Forbidden:
    return NotModified()


def guarded(user: User = Depends(redirect_guard)) -> User:
    return user


def explicit_error_detail() -> NotFound[ErrorDetail]:
    return NotFound(ErrorDetail(detail="gone"))


class ApiUnprocessable(UnprocessableContent[Problem]):
    def __init__(self, title: str) -> None:
        super().__init__(Problem(title=title, status=self.status))


def require_admin(user: User = Depends(current_user)) -> None | Forbidden:
    if user.name != "scott":
        return Forbidden("admins only")
    return None


def recover_invalid(
    request: Request, error: RequestValidationError
) -> ApiUnprocessable:
    return ApiUnprocessable("bad input")


async def recover_missing(request: Request, error: LookupError) -> ApiNotFound:
    return ApiNotFound(str(error))


async def request_id(request: Request, call_next: CallNext) -> Response:
    response = await call_next(request)
    response.headers["x-request-id"] = request.id
    return response


valid_boundary = Boundary(
    guards=[require_admin],
    recover=[recover_invalid, recover_missing],
    wrap=[request_id],
)


async def stream_upload(request: Request) -> int:
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
    except ClientDisconnect:
        return total
    return total


def echo_stream(request: Request) -> StreamingResponse:
    return StreamingResponse(request.stream())


# --- Representations, views, stacking, third-party protocols, and Rendered[M] ---


class Incident(msgspec.Struct):
    id: str
    title: str


class IncidentList(msgspec.Struct):
    items: list[Incident]


class RequestMeta(msgspec.Struct):
    host: str


class PageMeta(msgspec.Struct):
    title: str
    nav: str = ""


class HtmlNode:
    def __init__(self, html: str) -> None:
        self._html = html

    def __html__(self) -> str:
        return self._html


_html_node: SupportsHtml = HtmlNode("<p>ok</p>")


def get_meta() -> RequestMeta:
    return RequestMeta(host="example.com")


def incidents_page(data: IncidentList) -> HtmlNode:
    return HtmlNode(f"<h1>{len(data.items)}</h1>")


def incidents_md(data: IncidentList) -> str:
    return f"# {len(data.items)}"


def incidents_rendered(data: IncidentList) -> Rendered:
    return Rendered(
        f"items={len(data.items)}", headers={"X-Count": str(len(data.items))}
    )


def incidents_page_with_page_meta(data: IncidentList) -> Rendered[PageMeta]:
    return Rendered(
        HtmlNode(f"<p>{len(data.items)}</p>"),
        meta=PageMeta(title="Incidents"),
    )


async def incidents_async_str(data: IncidentList) -> str:
    return f"async: {len(data.items)}"


async def incidents_async_rendered(data: IncidentList) -> Rendered:
    return Rendered(f"async-rendered={len(data.items)}")


async def incidents_async_page_meta(data: IncidentList) -> Rendered[PageMeta]:
    return Rendered("<p>x</p>", meta=PageMeta(title="Incidents"))


def incidents_page_with_meta(
    data: IncidentList,
    meta: RequestMeta = Depends(get_meta),
) -> str:
    return f"{meta.host}: {len(data.items)}"


def incidents_md_with_opts(
    data: IncidentList,
    include_ids: bool = False,
    meta: RequestMeta = Depends(get_meta),
) -> str:
    return f"{meta.host}: {len(data.items)} (ids={include_ids})"


# Third-party representation patterns
represent_csv = representation("text/csv")


def csv_rep[T](view: View[T]) -> Representation[T]:
    return Representation("text/csv", view)


def incidents_csv(data: IncidentList) -> str:
    return "\n".join(i.id for i in data.items)


# Q1: Stacking (2 and 3 deep, different orders, async & sync, unions, bodyless)
@represent_html(incidents_page)
@represent_markdown(incidents_md)
async def stack2_async(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_markdown(incidents_md)
@represent_html(incidents_page)
def stack2_sync(
    q: str = "",
) -> OK[IncidentList] | Created[IncidentList] | BadRequest:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(incidents_md)
@represent_csv(incidents_csv)
async def stack3_async(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_csv(incidents_csv)
@represent_html(incidents_page)
@represent_markdown(incidents_md)
def stack3_sync(
    q: str = "",
) -> OK[IncidentList] | Created[IncidentList] | BadRequest:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(incidents_md)
async def stack_bodyless(
    q: str = "",
) -> OK[IncidentList] | Accepted[None] | NoContent | NotModified | SeeOther | NotFound:
    return Accepted()


# Q2: View-less bare @represent_json at top, middle, bottom, and standalone
@represent_json
@represent_html(incidents_page)
@represent_markdown(incidents_md)
async def json_top(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_json
@represent_markdown(incidents_md)
async def json_middle(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page)
@represent_markdown(incidents_md)
@represent_json
async def json_bottom(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_json
def json_only_sync(q: str = "") -> OK[IncidentList] | BadRequest:
    return OK(IncidentList(items=[]))


# Q3: Third-party protocols (factory and Representation object)
@represent_csv(incidents_csv)
@represent_html(incidents_page)
async def third_party_factory(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent(Representation("text/csv", incidents_csv))
@represent_html(incidents_page)
async def third_party_object(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent(csv_rep(incidents_csv), Representation("text/markdown", incidents_md))
async def third_party_multi_object(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Q4: Calling 3-deep stacked handlers with valid arguments
async def call_stacked_ok() -> None:
    _ = await stack3_async("outage")
    _ = stack3_sync(q="outage")


# Q5: Views with extra parameters (including defaults) under stacking
@represent_html(incidents_page_with_meta)
@represent_markdown(incidents_md_with_opts)
async def extra_params_stack(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


# Q6: Async views and Rendered[M] metadata
@represent_html(incidents_async_str)
@represent_markdown(incidents_rendered)
@represent_json
async def async_and_rendered_stack(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_async_rendered)
async def async_rendered_only(q: str = "") -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_page_with_page_meta)
async def rendered_meta_sync() -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


@represent_html(incidents_async_page_meta)
async def rendered_meta_async() -> OK[IncidentList] | NotFound:
    return OK(IncidentList(items=[]))


def inspect_rendered_meta() -> PageMeta:
    r = incidents_page_with_page_meta(IncidentList(items=[]))
    return r.meta


def inspect_request_representation(request: Request) -> tuple[str, str] | None:
    if request.representation is None:
        return None
    return (request.representation.media_type, request.representation.name)


# Layouts
def shell_layout(content: str, meta: PageMeta, request: Request) -> HtmlNode:
    return HtmlNode(f"<title>{meta.title}</title><main>{content}</main>")


async def shell_on_slot(
    meta: PageMeta, req_meta: RequestMeta = Depends(get_meta)
) -> str:
    return f"<title>{meta.title} ({req_meta.host})</title>"


def shell_matcher(request: Request) -> LayoutMatch:
    if request.headers.get("x-mode") == "slot":
        return LayoutMatch.SLOT
    return LayoutMatch.FULL


valid_layout_boundary = Boundary(
    layouts=(
        Layout(
            shell_layout,
            media_type="text/html",
            match=shell_matcher,
            on_slot=shell_on_slot,
            vary=("X-Mode",),
        ),
    )
)
