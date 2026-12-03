# chano-htmx

`chano-htmx` integrates HTMX 4 with [Chano](https://chanochano.com). It requires Python 3.13+ and `chano>=1.0.0a3,<2`; the minimum Chano version is a prerelease.

Use `get_htmx` to read typed request headers. For example, define an `HxRequest` alias in your application and use it to annotate a handler parameter:

```python
from chano import Depends
from chano_htmx import Htmx as HxRequest, get_htmx


def GET(hx: HxRequest = Depends(get_htmx)):
    return {"partial": hx.is_partial}
```

Check `hx.is_partial` on that parameter to choose between a fragment and a full page. Use `Partial` to render an `<hx-partial>` element, or `OOB` to update a target outside the primary swap. `await sse_fragment(markup)` and `sync_sse_fragment(markup)` wrap rendered HTML in a server-sent event. For either helper, `retry=1500` and `retry=timedelta(seconds=1.5)` both emit `retry: 1500` (milliseconds). `html_error_recover(view)` renders failures for HTML requests while leaving JSON error handling to Chano.
