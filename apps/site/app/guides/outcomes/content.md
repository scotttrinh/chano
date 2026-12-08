---
title: Outcomes and typed errors
description: Declare HTTP statuses, structured error payloads, envelopes, and checked dependencies directly in Python return annotations.
lede: Put status codes and errors in your handler and dependency return types so static type checkers verify every branch and OpenAPI stays in sync automatically.
section: guides
order: 4
nav_title: Outcomes
---

## Why outcomes

In Chano, every step of a request is a typed function, and returning a `Response` short-circuits the request; a `Failure` can also be raised. Rather than pairing a runtime `raise` with a separate documentation decorator, you declare status codes and errors directly in the return annotation using `Outcome`, `Failure`, and the status classes in `chano.status`.

For this example, put the handlers in `app/items/route.py`. The in-memory catalog is for demonstration only; it is not shared across serverless instances.

```python
import msgspec

from chano.status import Created, NoContent, NotFound


class Item(msgspec.Struct):
    id: int
    name: str


class Problem(msgspec.Struct):
    title: str


class ItemNotFound(NotFound[Problem]):
    """No item has this ID."""


catalog = {1: Item(id=1, name="Notebook")}


def GET(item_id: int) -> Item | ItemNotFound:
    item = catalog.get(item_id)
    if item is None:
        return ItemNotFound(Problem(title="No such item"))
    return item


def POST(item: Item) -> Created[Item]:
    catalog[item.id] = item
    return Created(item, headers={"location": f"/items?item_id={item.id}"})


def DELETE(item_id: int) -> NoContent | NotFound:
    if catalog.pop(item_id, None) is None:
        raise NotFound("gone")
    return NoContent()
```

- A plain return value (`Item`) is sent as `200 OK` JSON.
- `Created(item)` sends `201 Created` JSON and documents `201` in OpenAPI without inventing a `200`.
- `NoContent()` sends `204 No Content` with no body, no `content-type`, and no `content-length`.
- `NotFound("gone")` wraps the string in `ErrorDetail(detail="gone")` and sends `{"detail": "gone"}` with status `404`.
- A `Failure` is both a `Response` and an `Exception`: return it for static checking against the return union, or raise it from deep helper code. On HTTP routes, both flow identically through `boundary.py` `recover` functions and `wrap` chains; in queue consumers, returning or raising a `Failure` triggers a retry.

## Named statuses in `chano.status`

`Outcome`, `Failure`, and `ErrorDetail` are exported from `chano`. Named status classes live in `chano.status`:

- **Success and redirects**: `OK` (`200`), `Created` (`201`), `Accepted` (`202`), `NoContent` (`204`), `SeeOther` (`303`), `NotModified` (`304`).
- **Failures**: `BadRequest` (`400`), `Unauthorized` (`401`), `Forbidden` (`403`), `NotFound` (`404`), `MethodNotAllowed` (`405`), `Conflict` (`409`), `Gone` (`410`), `UnprocessableContent` (`422`), `TooManyRequests` (`429`), `InternalServerError` (`500`), `ServiceUnavailable` (`503`).

Any other status code is a one-line subclass:

```python
from chano import Failure, Outcome


class Teapot(Failure):
    status = 418
```

## Envelopes and custom error formats

An API envelope or RFC 9457 Problem Details format is an ordinary `Outcome` or `Failure` subclass whose constructor builds the wire payload:

```python
import msgspec

from chano.status import Created, NotFound


class Document[T](msgspec.Struct):
    data: T


class Problem(msgspec.Struct):
    title: str
    status: int


class ApiCreated[T](Created[Document[T]]):
    def __init__(self, data: T, *, headers: dict[str, str] | None = None) -> None:
        super().__init__(Document(data), headers=headers)


class ApiNotFound(NotFound[Problem]):
    """Resource not found."""

    media_type = "application/problem+json"

    def __init__(self, title: str) -> None:
        super().__init__(Problem(title=title, status=self.status))
```

When a handler is annotated `-> ApiCreated[Item] | ApiNotFound`, OpenAPI follows the generic base classes to document `201` with `Document[Item]` and `404` with `application/problem+json` and `Problem`—and your type checker rejects returning a raw `Created(item)` there.

## Share an error format with `recover_as`

Use an `Outcome` or `Failure` subclass in a handler's return annotation to declare which statuses it can produce and what those responses contain. Use `recover_as` in `boundary.py` when a folder of routes should share one error format, including errors from guards, dependencies, and request validation. Keep returning or raising `Failure` from each route; the boundary changes how the error is sent, not what went wrong.

```python
from typing import Any

from msgspec import Struct

from chano import Boundary, Failure, recover_as


class Problem(Struct):
    title: str
    status: int


def to_problem(error: Failure[Any]) -> Problem:
    return Problem(title=type(error).__name__, status=error.status_code)


boundary = Boundary(
    recover=[recover_as(
        to_problem,
        media_type="application/problem+json",
        when="application/json",
    )],
)
```

The gate selects requests that would normally get JSON, including plain JSON routes; an HTML request can use a separate `recover_view`. OpenAPI documents the `Problem` body for the matching failure responses, without changing their statuses. Use `Exception` or a union in the first parameter to handle ordinary exceptions as well as `Failure` subclasses.

## Checked `Depends` and short-circuiting

Dependencies declare their failures or redirects in their own return union, and parameters receive them using default-value `Depends(...)`:

```python
from msgspec import Struct

from chano import Depends, HTTPBearer
from chano.status import Unauthorized


class User(Struct):
    name: str


bearer = HTTPBearer()


def current_user(token: str = Depends(bearer)) -> User | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return User(name="alice")


def GET(user: User = Depends(current_user)) -> User:
    return user
```

- `Depends(current_user)` strips `Response` branches from `current_user`'s return type, so `user` has static type `User` and annotating `user: str = Depends(current_user)` is a type error.
- If any dependency or `boundary.py` guard returns a `Response` (such as `Unauthorized(...)` or `SeeOther("/login")`), Chano short-circuits immediately and sends that response without running later dependencies or the handler.
- OpenAPI reads `Outcome` branches from the handler, its dependencies, nested dependencies, and inherited checks automatically—including `HTTPBearer`'s `401`—with no extra decorators.

For infrastructure and domain dependencies (such as database connections or service clients), keep them as plain functions that raise normal exceptions. Handle those exceptions in `boundary.py` `recover` on HTTP routes, and let them propagate naturally in `queue.py` and `schedule.py`. Reserve returning `Outcome` or `Failure` for HTTP adapter dependencies such as `HTTPBearer` and request-level auth checks.
