import asyncio
import json

import httpx
import pytest

from chano import Chano, Depends, Response
from chano_htmx import Htmx, HxHeaders, get_htmx


@pytest.mark.parametrize(
    ("base", "mount", "path"),
    [("", "", "/todos"), ("/web", "", "/web/todos"), ("/web", "/web", "/todos")],
)
def test_mounted_form_submission_returns_browser_actions(base, mount, path):
    app = Chano(base_path=base)

    def save(hx: Htmx = Depends(get_htmx)) -> Response:
        headers = (
            HxHeaders()
            .push_url(hx.url("todos/1"))
            .trigger("saved")
            .trigger("origin", {"source": hx.source, "url": hx.current_url})
        )
        if hx.is_partial and hx.targets("#list") and not hx.targets("div#list"):
            headers.retarget("#list").reswap("beforeend")
        return Response(
            "<li>saved</li>", status_code=201, headers=headers, media_type="text/html"
        )

    app.add_route(base + "/todos", save, ["POST"])

    async def submit():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, root_path=mount),
            base_url="http://test",
        ) as client:
            res = await client.post(
                path,
                headers={
                    "HX-Request": "true",
                    "HX-Target": "ul#list",
                    "HX-Source": "button#save",
                    "HX-Current-URL": "http://test/new",
                },
            )
            assert res.status_code == 201 and res.text == "<li>saved</li>"
            assert res.headers["hx-push-url"] == base + "/todos/1"
            assert res.headers["hx-retarget"] == "#list"
            assert res.headers["hx-reswap"] == "beforeend"
            assert json.loads(res.headers["hx-trigger"]) == {
                "saved": None,
                "origin": {"source": "button#save", "url": "http://test/new"},
            }
            plain = await client.post(path)
            assert "hx-retarget" not in plain.headers

    asyncio.run(submit())
