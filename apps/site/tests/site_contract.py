"""Public HTML observations shared by static, dev and deployed site checks."""

from collections.abc import Callable, Iterable, Iterator
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import Element, TreeBuilder

# A source accepts a public URL path and returns a body, or None for not found.
type Fetch = Callable[[str], bytes | None]
SITE = Path(__file__).resolve().parents[1]
ORIGIN = "https://chanochano.com"


def static_source(root: Path) -> Fetch:
    def fetch(path: str) -> bytes | None:
        file = root / path.lstrip("/")
        if file.is_dir():
            file /= "index.html"
        return file.read_bytes() if file.is_file() else None

    return fetch


class _DocumentParser(HTMLParser):
    """Feed decoded HTML text/attributes to an ElementTree for landmark queries."""

    void = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self) -> None:
        super().__init__()
        self.tree = TreeBuilder()

    def handle_starttag(self, tag, attrs):
        self.tree.start(tag, dict(attrs))
        if tag in self.void:
            self.tree.end(tag)

    def handle_endtag(self, tag):
        if tag not in self.void:
            self.tree.end(tag)

    def handle_data(self, data):
        self.tree.data(data)


def parse(body: bytes) -> Element:
    parser = _DocumentParser()
    parser.feed(body.decode())
    parser.close()
    return parser.tree.close()


def one(root: Element, selector: str) -> Element:
    matches = root.findall(selector)
    assert len(matches) == 1, f"expected one {selector}, found {len(matches)}"
    return matches[0]


def document(fetch: Fetch, path: str) -> Element:
    body = fetch(path)
    assert body is not None, f"missing document: {path}"
    return parse(body)


# Block boundaries separate words even if the serializer omits all indentation.
_BLOCK = {
    "article",
    "aside",
    "blockquote",
    "br",
    "div",
    "dl",
    "dt",
    "dd",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
}


def _prose(node: Element) -> Iterator[str]:
    if node.tag in {"script", "style", "template", "pre"} or "hidden" in node.attrib:
        return
    yield node.text or ""
    for child in node:
        if child.tag in _BLOCK:
            yield " "
        yield from _prose(child)
        if child.tag in _BLOCK:
            yield " "
        yield child.tail or ""


def text(node: Element) -> str:
    return " ".join("".join(_prose(node)).split())


def links(node: Element) -> list[list[str]]:
    return [[text(a), a.attrib["href"]] for a in node.iter("a")]


def samples(node: Element) -> list[str]:
    return ["".join(code.itertext()) for code in node.findall(".//pre/code")]


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def observations(doc: Element, content: Element) -> dict:
    return {
        "title": text(one(doc, ".//title")),
        "description": one(doc, './/meta[@name="description"]').attrib["content"],
        "h1": text(one(doc, ".//h1")),
        "headings": [
            f"{h.tag}#{h.attrib['id']}"
            for h in content.iter()
            if h.get("id") and h.tag in {"h2", "h3"}
        ],
        "links": links(content),
        "prose_sha256": digest(text(content)),
        "code_sha256": [digest(code) for code in samples(content)],
    }


def check_links(fetch: Fetch, paths: Iterable[str]) -> None:
    docs = {path: document(fetch, path) for path in paths}
    for path, doc in docs.items():
        for a in doc.iter("a"):
            href = a.attrib["href"]
            url = urlsplit(urljoin(ORIGIN + path, href))
            if url.hostname != urlsplit(ORIGIN).hostname:
                continue
            assert url.path in docs, f"{path} links to missing page {href}"
            if url.fragment:
                target = unquote(url.fragment)
                matching = [e for e in docs[url.path].iter() if e.get("id") == target]
                assert len(matching) == 1, (
                    f"{path} links to missing or ambiguous {href}"
                )
                assert matching[0].tag in {"main", "h2", "h3"}, href
