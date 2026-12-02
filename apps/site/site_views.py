"""HTML views and shared document layout for the Chano documentation."""

import htpy as h
from docs_content import NavItem, Page, load_sections
from markupsafe import Markup

from chano import Rendered

VBG_CSS_URL = "https://vercel.com/geist/vercel-brand.css"
FONTS_URL = (
    "https://fonts.googleapis.com/css2"
    "?family=Geist:wght@400..600&family=Geist+Mono:wght@400..600&display=swap"
)
HLJS_VERSION = "11.11.1"
HLJS_JS_URL = (
    f"https://unpkg.com/@highlightjs/cdn-assets@{HLJS_VERSION}/highlight.min.js"
)
HLJS_LIGHT_CSS_URL = (
    f"https://unpkg.com/@highlightjs/cdn-assets@{HLJS_VERSION}/styles/github.min.css"
)
HLJS_DARK_CSS_URL = f"https://unpkg.com/@highlightjs/cdn-assets@{HLJS_VERSION}/styles/github-dark.min.css"
GITHUB_URL = "https://github.com/scotttrinh/chano"
SITE_NAME = "Chano"

HERO_CODE_SAMPLE = """\
from typing import Annotated
from msgspec import Meta, Struct
from chano import Depends, HTTPBearer
from chano.status import Unauthorized

class ItemInput(Struct):
    name: str
    price: Annotated[float, Meta(gt=0)]

class Item(ItemInput):
    id: int

bearer = HTTPBearer()

def current_user(token: str = Depends(bearer)) -> str | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return "alice"

def GET(item_id: int, verbose: bool = False):
    return {"item_id": item_id, "verbose": verbose}

async def PUT(
    item_id: int,
    item: ItemInput,
    user: str = Depends(current_user),
) -> Item:
    return Item(id=item_id, name=item.name, price=item.price)
"""

DEPS_CODE_SAMPLE = """\
from chano import Boundary, Depends, HTTPBearer
from chano.status import Forbidden

bearer = HTTPBearer()

def require_admin(token: str = Depends(bearer)) -> None | Forbidden:
    if token != "admin-secret":
        return Forbidden("Admin access required")
    return None

boundary = Boundary(guards=[require_admin])
"""

MIDDLEWARE_CODE_SAMPLE = """\
import time
from chano import Boundary, CallNext, Request, Response

async def timing(request: Request, call_next: CallNext) -> Response:
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    response.headers["x-response-time"] = f"{elapsed_ms:.2f}ms"
    return response

boundary = Boundary(wrap=[timing])
"""


GUIDES = "/guides/getting-started"
REFERENCE = "/reference/routing"
INSTALL = (
    'uv add --prerelease=allow "chano==1.0.0a3"\n'
    'uv add --dev --prerelease=allow "chano[dev]==1.0.0a3"'
)


def _header(section: str) -> h.Element:
    return h.header(class_="vbg-custom-header")[
        h.a(class_="vbg-custom-brand", href="/")[SITE_NAME],
        h.nav(class_="vbg-custom-nav", aria_label="Primary")[
            h.a(href=GUIDES, aria_current="page" if section == "guides" else None)[
                "Guides"
            ],
            " ",
            h.a(
                href=REFERENCE, aria_current="page" if section == "reference" else None
            )["Reference"],
            " ",
            h.a(href=GITHUB_URL)["GitHub"],
        ],
    ]


def _footer() -> h.Element:
    return h.footer(class_="vbg-custom-footer")[
        h.span(class_="vbg-custom-footer-brand")[SITE_NAME],
        " ",
        h.span[
            "Python web framework for Vercel Functions · ",
            h.a(href=GUIDES)["Guides"],
            " · ",
            h.a(href=REFERENCE)["Reference"],
            " · ",
            h.a(href=GITHUB_URL)["GitHub"],
        ],
    ]


def document_layout(body: str, meta: Page) -> h.Element:
    title = f"{meta.title} | {SITE_NAME}" if meta.title != SITE_NAME else SITE_NAME
    return h.html(lang="en")[
        h.head[
            h.meta(charset="utf-8"),
            h.meta(name="viewport", content="width=device-width, initial-scale=1"),
            h.title[title],
            h.meta(name="description", content=meta.description),
            h.link(rel="preconnect", href="https://fonts.googleapis.com"),
            h.link(
                rel="preconnect", href="https://fonts.gstatic.com", crossorigin=True
            ),
            h.link(rel="stylesheet", href=FONTS_URL, referrerpolicy="no-referrer"),
            h.link(rel="stylesheet", href=VBG_CSS_URL),
            h.link(rel="stylesheet", href=HLJS_LIGHT_CSS_URL),
            h.link(
                rel="stylesheet",
                href=HLJS_DARK_CSS_URL,
                media="(prefers-color-scheme: dark)",
            ),
            h.link(rel="stylesheet", href="/site.css"),
        ],
        h.body(class_="vbg-report")[
            h.div(class_="vbg-shell")[
                h.a(class_="vbg-skip-link", href="#main")["Skip to content"],
                _header(meta.section),
                h.main(id="main")[Markup(body)],
                _footer(),
            ],
            h.script(src=HLJS_JS_URL),
            h.script["hljs.highlightAll();"],
        ],
    ]


def _sidebar(page: Page, sections: dict[str, list[NavItem]]) -> h.Element:
    return h.nav(class_="vbg-custom-sidebar", aria_label="Documentation")[
        [
            h.div(class_="vbg-custom-sidebar-group")[
                h.p(class_="vbg-custom-sidebar-title")[heading],
                h.ul(class_="vbg-custom-sidebar-list")[
                    [
                        h.li[
                            h.a(
                                href=p.url,
                                aria_current="page" if p.url == page.url else None,
                            )[p.nav_title]
                        ]
                        for p in pages
                    ]
                ],
            ]
            for section, heading in (("guides", "Guides"), ("reference", "Reference"))
            if (pages := sections.get(section))
        ]
    ]


def _pager_link(item: NavItem, *, previous: bool) -> h.Element:
    return h.a(
        class_=["vbg-custom-pager-link", {"vbg-custom-pager-next": not previous}],
        href=item.url,
    )[
        h.span(class_="vbg-custom-pager-label")["Previous" if previous else "Next"],
        " ",
        h.span(class_="vbg-custom-pager-title")[item.nav_title],
    ]


def _pager(page: Page, sections: dict[str, list[NavItem]]) -> h.Element | None:
    siblings = sections.get(page.section, [])
    if len(siblings) < 2:
        return None
    for i, sibling in enumerate(siblings):
        if sibling.url == page.url:
            return h.nav(class_="vbg-custom-pager", aria_label="Pagination")[
                _pager_link(siblings[i - 1], previous=True) if i else h.span,
                " ",
                _pager_link(siblings[i + 1], previous=False)
                if i + 1 < len(siblings)
                else h.span,
            ]
    return None


def article_view(page: Page) -> Rendered[Page]:
    sections = load_sections()
    toc = (
        h.aside(class_="vbg-custom-toc", aria_label="On this page")[
            h.p(class_="vbg-custom-toc-title")["On this page"],
            h.ol(class_="vbg-custom-toc-list")[
                [h.li[h.a(href=f"#{item.id}")[item.text]] for item in page.toc]
            ],
        ]
        if page.toc
        else None
    )
    return Rendered(
        h.div(
            class_=[
                "vbg-custom-docs-layout",
                {"vbg-custom-docs-with-toc": bool(page.toc)},
            ]
        )[
            _sidebar(page, sections),
            h.div(class_="vbg-custom-doc-main")[
                h.section(class_="vbg-custom-opening")[
                    h.h1(class_="vbg-title")[page.title],
                    h.p(class_="vbg-lede")[page.lede] if page.lede else None,
                ],
                h.article(class_="vbg-custom-prose")[Markup(page.body_html)],
                _pager(page, sections),
            ],
            toc,
        ],
        meta=page,
    )


def _code(source: str, lang: str) -> h.Element:
    return h.pre(class_="vbg-custom-code", data_lang=lang)[
        h.code(class_="language-bash" if lang == "sh" else f"language-{lang}")[source]
    ]


def _example(path: str, label: str, source: str) -> h.Element:
    return h.div(class_="vbg-custom-hero-code")[
        h.div(class_="vbg-custom-code-bar")[
            h.span(class_="vbg-mono")[path],
            " ",
            h.span(class_="vbg-mono")[label],
        ],
        _code(source, "python"),
    ]


def _hero(page: Page) -> h.Element:
    return h.section(class_="vbg-custom-hero")[
        h.div(class_="vbg-custom-hero-copy")[
            h.h1(class_="vbg-display")["Python at Vercel scale"],
            h.p(class_="vbg-lede")[page.lede],
            h.div(class_="vbg-custom-actions")[
                h.a(class_="vbg-custom-btn-primary", href=GUIDES)["Get started"],
                " ",
                h.a(class_="vbg-custom-btn-secondary", href=REFERENCE)["API reference"],
            ],
            h.div(class_="vbg-custom-install")[
                h.p(class_="vbg-label")["Install with uv"],
                _code(INSTALL, "sh"),
                h.p[
                    "The stable package is a placeholder. If the alpha is not "
                    "on your index, ",
                    h.a(href=GUIDES + "#configure-pyproject-toml")[
                        "install from a checkout"
                    ],
                    " instead.",
                ],
            ],
        ],
        _example(
            "app/api/items/item_id_/route.py", "/api/items/{item_id}", HERO_CODE_SAMPLE
        ),
    ]


def _section_head(title: str, lead: h.Node) -> h.Element:
    return h.div(class_="vbg-custom-section-head")[
        h.h2(class_="vbg-heading-24")[title],
        h.p(class_="vbg-custom-section-lead")[lead],
    ]


def _pillar(title: str, description: h.Node) -> h.Element:
    return h.div(class_="vbg-custom-pillar")[
        h.h3(class_="vbg-heading-16")[title],
        h.p[description],
    ]


def _features() -> h.Element:
    return h.section(class_="vbg-custom-landing-section")[
        _section_head(
            "Built for Vercel Functions",
            "Define routes with Python functions. The build produces Vercel Functions "
            "for dynamic requests and static files for the CDN.",
        ),
        h.div(class_="vbg-custom-pillar-grid")[
            _pillar(
                "One function per route by default",
                (
                    "Bundle related routes with a boundary, or use ",
                    h.code["RouteConfig(isolate=True)"],
                    " for a separate function.",
                ),
            ),
            _pillar(
                "Small runtime",
                (
                    "Built directly on ASGI and ",
                    h.code["msgspec"],
                    " for single-pass JSON decoding and validation, with automatic ",
                    h.code["pydantic.BaseModel"],
                    " support when imported.",
                ),
            ),
            _pillar(
                "Folder-scoped conventions",
                (
                    "Place ",
                    h.code["boundary.py"],
                    " in any folder under ",
                    h.code["app/"],
                    " to scope guards, error recovery, and HTTP wrappers to that "
                    "subtree without central app wiring.",
                ),
            ),
            _pillar(
                "Static files and cached pages",
                "Routing normally checks the filesystem first. Prerendered pages use "
                "GET and HEAD rules before that lookup; ISR keeps a function that "
                "refreshes a cached response.",
            ),
            _pillar(
                "Background work",
                (
                    "Define queue and schedule handlers alongside HTTP routes. Use ",
                    h.code["after()"],
                    " to schedule work after sending a response.",
                ),
            ),
        ],
    ]


def _patterns() -> h.Element:
    return h.section(class_="vbg-custom-landing-section")[
        _section_head(
            "Familiar patterns, scoped to folders",
            (
                "Share auth checks, middleware, and error handling across a route "
                "subtree by placing special files in any directory under ",
                h.code["app/"],
                ". ",
                h.a(href="/guides/application-structure")[
                    "Explore application structure"
                ],
                " or learn how to ",
                h.a(href="/guides/representations-and-layouts")[
                    "serve HTML and JSON from one route"
                ],
                ".",
            ),
        ),
        h.div(class_="vbg-custom-example-grid")[
            _example("app/_admin/boundary.py", "Subtree auth", DEPS_CODE_SAMPLE),
            _example("app/boundary.py", "Root-to-leaf wrapper", MIDDLEWARE_CODE_SAMPLE),
        ],
    ]


def _step(command: str, description: h.Node) -> h.Element:
    return h.div(class_="vbg-custom-step")[
        h.p(class_="vbg-custom-step-cmd")[h.code[command]],
        h.p[description],
    ]


def _deployment() -> h.Element:
    return h.section(class_="vbg-custom-landing-section")[
        _section_head(
            "Develop locally, deploy to Vercel",
            "Three commands take a project from local hot reload to prebuilt "
            "Vercel-compatible functions.",
        ),
        h.div(class_="vbg-custom-steps")[
            _step(
                "uv run chano dev",
                (
                    "Run all routes, ",
                    h.code["/docs"],
                    ", ",
                    h.code["/openapi.json"],
                    ", and ",
                    h.code["public/"],
                    " locally with reload.",
                ),
            ),
            _step(
                "uv run chano build",
                (
                    "Emit Build Output API functions with tree-shaken ",
                    h.code["_vendor/"],
                    " bundles.",
                ),
            ),
            _step(
                "vercel deploy --prebuilt",
                "Upload prebuilt functions and static CDN assets directly without a "
                "remote build step.",
            ),
        ],
        h.p(class_="vbg-custom-section-lead")[
            "Deploying outside Vercel? Call ",
            h.code["create_app()"],
            " to run the entire application "
            "as a standard ASGI app on Uvicorn or any ASGI platform. ",
            h.a(href="/guides/deploying-to-vercel#running-on-other-platforms-asgi")[
                "See ASGI hosting."
            ],
        ],
    ]


def _next_link(url: str, label: str, description: str) -> h.Element:
    return h.a(class_="vbg-custom-next-link", href=url)[
        h.span(class_="vbg-heading-20")[label],
        " ",
        h.span(class_="vbg-custom-next-desc")[description],
    ]


def landing_view(page: Page) -> Rendered[Page]:
    return Rendered(
        h.fragment[
            _hero(page),
            _features(),
            _patterns(),
            _deployment(),
            h.section(class_="vbg-custom-landing-section")[
                h.div(class_="vbg-custom-next-grid")[
                    _next_link(
                        GUIDES,
                        "Guides",
                        "Walk through project setup, the Vercel Functions model, "
                        "folder conventions, and deployment.",
                    ),
                    " ",
                    _next_link(
                        REFERENCE,
                        "Reference",
                        "Look up exact routing rules, parameter markers, "
                        "response classes, pyproject.toml keys, and CLI flags.",
                    ),
                ],
            ],
        ],
        meta=page,
    )
