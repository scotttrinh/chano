"""Documentation pages and navigation rendered from the site's Markdown sources."""

import html
import re
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt


@dataclass(frozen=True)
class TocItem:
    id: str
    text: str


@dataclass(frozen=True)
class NavItem:
    url: str
    nav_title: str
    section: str
    order: int


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    nav_title: str
    description: str
    lede: str
    section: str
    order: int
    body_html: str
    toc: list[TocItem]


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "section"


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    if not raw.startswith("---\n"):
        return {}, raw
    end = raw.find("\n---\n", 4)
    if end == -1:
        return {}, raw
    meta: dict[str, str] = {}
    for line in raw[4:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, raw[end + 5 :]


def _highlight_fence(code: str, lang: str, _attrs: str = "") -> str:
    language = (lang or "").strip().split()[0].lower() if lang else ""
    escaped = html.escape(code)
    if not language or language in ("text", "plaintext"):
        return (
            '<pre class="vbg-custom-code">'
            f'<code class="nohighlight">{escaped}</code></pre>\n'
        )
    hljs_lang = "bash" if language == "sh" else language
    return (
        f'<pre class="vbg-custom-code" data-lang="{html.escape(language)}">'
        f'<code class="language-{html.escape(hljs_lang)}">{escaped}</code></pre>\n'
    )


def render_markdown(source: str) -> tuple[str, list[TocItem]]:
    md = MarkdownIt(
        "commonmark",
        {"html": False, "typographer": False, "highlight": _highlight_fence},
    )
    md.enable("table")

    tokens = md.parse(source)
    toc: list[TocItem] = []
    seen_slugs: dict[str, int] = {}

    in_thead = False
    for i, token in enumerate(tokens):
        if token.type == "thead_open":
            in_thead = True
        elif token.type == "thead_close":
            in_thead = False
        elif token.type == "th_open" and in_thead:
            token.attrSet("scope", "col")
        elif token.type == "heading_open" and token.tag in ("h2", "h3"):
            heading_text = tokens[i + 1].content if i + 1 < len(tokens) else ""
            plain_text = re.sub(r"`([^`]*)`", r"\1", heading_text).strip()
            base_slug = slugify(plain_text)
            count = seen_slugs.get(base_slug, 0)
            seen_slugs[base_slug] = count + 1
            slug = base_slug if count == 0 else f"{base_slug}-{count + 1}"
            token.attrSet("id", slug)
            if token.tag == "h2":
                token.attrJoin("class", "vbg-heading-24")
                toc.append(TocItem(id=slug, text=plain_text))
            else:
                token.attrJoin("class", "vbg-heading-16")

    rendered = md.renderer.render(tokens, md.options, {})
    rendered = rendered.replace("<table>", '<div class="vbg-table-wrap"><table>')
    rendered = rendered.replace("</table>", "</table></div>")
    return rendered, toc


_APP_DIR = Path(__file__).resolve().parent / "app"


def _page_url(md_path: Path, app_dir: Path = _APP_DIR) -> str:
    rel = md_path.relative_to(app_dir)
    if rel.parent == Path("."):
        return "/"
    slug_path = "/".join(part.replace("_", "-") for part in rel.parent.parts)
    is_section_index = any(
        (child / "route.py").is_file()
        for child in md_path.parent.iterdir()
        if child.is_dir()
    )
    return f"/{slug_path}/" if is_section_index else f"/{slug_path}"


def load_page(route_file: str | Path) -> Page:
    path = Path(route_file).resolve()
    md_path = path if path.name == "content.md" else path.with_name("content.md")
    meta, body = parse_frontmatter(md_path.read_text(encoding="utf-8"))
    body_html, toc = render_markdown(body)
    title = meta.get("title", "Chano")
    return Page(
        url=_page_url(md_path),
        title=title,
        nav_title=meta.get("nav_title", title),
        description=meta.get("description", ""),
        lede=meta.get("lede", ""),
        section=meta.get("section", ""),
        order=int(meta.get("order", "99")),
        body_html=body_html,
        toc=toc,
    )


def load_sections(app_dir: Path = _APP_DIR) -> dict[str, list[NavItem]]:
    sections: dict[str, list[NavItem]] = {}
    for md_path in sorted(app_dir.rglob("content.md")):
        meta, _ = parse_frontmatter(md_path.read_text(encoding="utf-8"))
        section = meta.get("section", "")
        if not section:
            continue
        title = meta.get("title", "Chano")
        item = NavItem(
            url=_page_url(md_path, app_dir),
            nav_title=meta.get("nav_title", title),
            section=section,
            order=int(meta.get("order", "99")),
        )
        sections.setdefault(section, []).append(item)

    for group in sections.values():
        group.sort(key=lambda item: (item.order, item.nav_title))
    return sections
