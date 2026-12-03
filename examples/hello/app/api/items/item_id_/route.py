from datetime import timedelta
from typing import Annotated

from msgspec import Meta, Struct

from chano import Depends, HTTPBearer, RouteConfig
from chano.status import Unauthorized

route = RouteConfig(max_duration=timedelta(seconds=10))


class Item(Struct):
    name: str
    price: Annotated[float, Meta(gt=0)]


bearer = HTTPBearer()


def current_user(token: str = Depends(bearer)) -> str | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return "scott"


def GET(item_id: int, verbose: bool = False):
    """Fetch an item."""
    return {"item_id": item_id, "verbose": verbose}


async def PUT(item_id: int, item: Item, user: str = Depends(current_user)) -> Item:
    """Replace an item. Requires `Authorization: Bearer secret`."""
    return item
