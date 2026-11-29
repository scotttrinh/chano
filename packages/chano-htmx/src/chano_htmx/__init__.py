"""First-class HTMX support for Chano."""

from chano_htmx.layout import layout
from chano_htmx.negotiate import html_error_recover, negotiate
from chano_htmx.renderer import HtmxRenderer
from chano_htmx.request import Htmx, get_htmx
from chano_htmx.responses import (
    OOB,
    Accepted,
    Created,
    Fragment,
    HTMLOutcome,
    HxHeaders,
    HxResponseHeaders,
    Ok,
    Partial,
    RendererProtocol,
    SupportsHtml,
    hx_push_url,
    hx_redirect,
    hx_refresh,
    hx_reswap,
    hx_retarget,
    hx_trigger,
    sse_fragment,
    sync_sse_fragment,
)

__version__ = "0.1.0"

__all__ = [
    "OOB",
    "Accepted",
    "Created",
    "Fragment",
    "HTMLOutcome",
    "Htmx",
    "HtmxRenderer",
    "HxHeaders",
    "HxResponseHeaders",
    "Ok",
    "Partial",
    "RendererProtocol",
    "SupportsHtml",
    "__version__",
    "get_htmx",
    "html_error_recover",
    "hx_push_url",
    "hx_redirect",
    "hx_refresh",
    "hx_reswap",
    "hx_retarget",
    "hx_trigger",
    "layout",
    "negotiate",
    "sse_fragment",
    "sync_sse_fragment",
]
