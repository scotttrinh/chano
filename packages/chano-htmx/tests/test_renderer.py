import asyncio

import msgspec

from chano_htmx.renderer import HtmxRenderer
from chano_htmx.responses import OOB, Fragment, Partial


class Todo(msgspec.Struct):
    title: str


class SafeHtml:
    def __init__(self, raw: str) -> None:
        self._raw = raw

    def __html__(self) -> str:
        return self._raw


def test_renderer_registry_html_protocol_and_escape():
    async def run() -> None:
        renderer = HtmxRenderer()

        @renderer.register(Todo)
        def render_todo(todo: Todo) -> str:
            return f"<li>{todo.title}</li>"

        assert await renderer.render(Todo(title="Ship")) == "<li>Ship</li>"
        assert await renderer.render("<b>x</b>") == "&lt;b&gt;x&lt;/b&gt;"
        assert await renderer.render(SafeHtml("<em>ok</em>")) == "<em>ok</em>"
        assert await renderer.render(None) == ""

    asyncio.run(run())


# @lat: [[tests#Chano HTMX#Type-based HtmxRenderer registry and escaping]]
def test_renderer_async_generic_origin_fragment_oob_and_response():
    async def run() -> None:
        renderer = HtmxRenderer()

        @renderer.register(Todo)
        def render_todo(todo: Todo) -> str:
            return f"<li>{todo.title}</li>"

        @renderer.register(list[Todo])
        async def render_todos(items: list[Todo]) -> str:
            rendered = [await renderer.render(item) for item in items]
            return f"<ul>{''.join(rendered)}</ul>"

        todos = [Todo(title="One"), Todo(title="Two")]
        assert await renderer.render(todos) == "<ul><li>One</li><li>Two</li></ul>"

        frag = Fragment(
            Todo(title="Main"),
            Partial(Todo(title="Count"), target="#count", swap="innerHTML"),
            OOB(Todo(title="Side"), target="#sidebar"),
        )
        rendered_frag = await renderer.render(frag)
        assert rendered_frag == (
            "<li>Main</li>"
            '<hx-partial hx-target="#count" hx-swap="innerHTML">'
            "<li>Count</li></hx-partial>"
            '<li hx-swap-oob="outerHTML:#sidebar">Side</li>'
        )

        res = await renderer.render_response(
            Todo(title="Created"),
            status_code=201,
            headers={"HX-Trigger": "todo-created"},
        )
        assert res.status_code == 201
        assert res.media_type == "text/html"
        assert res.body == b"<li>Created</li>"
        assert res.headers["hx-trigger"] == "todo-created"

    asyncio.run(run())
