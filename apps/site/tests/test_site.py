import json
from pathlib import Path

import pytest
from site_contract import (
    check_links,
    document,
    links,
    observations,
    one,
    samples,
    text,
)

INVENTORY = json.loads(Path(__file__).with_name("inventory.json").read_text())
PAGES = INVENTORY["pages"]
SIDEBAR = INVENTORY["sidebar"]
GUIDES = ["Guides", "/guides/getting-started"]
REFERENCE = ["Reference", "/reference/routing"]
GITHUB = ["GitHub", "https://github.com/scotttrinh/chano"]
PRIMARY = [GUIDES, REFERENCE, GITHUB]


def current_links(nav):
    return [a.attrib["href"] for a in nav.findall('.//a[@aria-current="page"]')]


@pytest.mark.parametrize("path", PAGES)
def test_shared_landmarks(fetch_site, path):
    doc = document(fetch_site, path)
    assert text(one(doc, './/a[@href="#main"]')) == "Skip to content"
    one(doc, './/main[@id="main"]')
    assert links(one(doc, ".//header")) == [["Chano", "/"], *PRIMARY]
    assert links(one(doc, './/nav[@aria-label="Primary"]')) == PRIMARY
    assert links(one(doc, ".//footer")) == PRIMARY
    one(doc, './/link[@rel="stylesheet"][@href="/site.css"]')


def test_landing_page(fetch_site):
    doc = document(fetch_site, "/")
    main = one(doc, ".//main")
    assert observations(doc, main) == PAGES["/"]
    assert current_links(one(doc, './/nav[@aria-label="Primary"]')) == []
    for label in ("Documentation", "Pagination", "On this page"):
        assert not doc.findall(f'.//*[@aria-label="{label}"]')
    assert ["Get started", GUIDES[1]] in links(main)
    assert ["API reference", REFERENCE[1]] in links(main)
    install, hero, dependency, middleware = samples(main)
    assert install.splitlines() == [
        'uv add --prerelease=allow "chano==1.0.0a3"',
        'uv add --dev --prerelease=allow "chano[dev]==1.0.0a3"',
    ]
    assert "async def PUT(" in hero
    assert "def require_admin(" in dependency
    assert "async def timing(" in middleware


def article_cases():
    for section, entries in SIDEBAR.items():
        paths = list(entries)
        for i, path in enumerate(paths):
            pager = []
            if i > 0:
                previous = paths[i - 1]
                pager.append([f"Previous {entries[previous]}", previous])
            if i + 1 < len(paths):
                following = paths[i + 1]
                pager.append([f"Next {entries[following]}", following])
            yield pytest.param(path, section, pager, id=path)


@pytest.mark.parametrize("path,section,pager", list(article_cases()))
def test_article(fetch_site, path, section, pager):
    doc = document(fetch_site, path)
    article = one(doc, ".//main//article")
    assert observations(doc, article) == PAGES[path]
    sidebar = one(doc, './/nav[@aria-label="Documentation"]')
    assert links(sidebar) == [
        [label, url] for group in SIDEBAR.values() for url, label in group.items()
    ]
    assert current_links(sidebar) == [path]
    assert current_links(one(doc, './/nav[@aria-label="Primary"]')) == [
        dict(PRIMARY)[section]
    ]
    assert links(one(doc, './/nav[@aria-label="Pagination"]')) == pager
    toc = one(doc, './/*[@aria-label="On this page"]')
    assert links(toc) == [[text(h), "#" + h.attrib["id"]] for h in article.iter("h2")]


def test_asset_and_not_found(fetch_site):
    assert (fetch_site("/site.css") or b"").strip()
    assert fetch_site("/this-page-does-not-exist") is None


def test_bookmarked_install_heading(fetch_site):
    doc = document(fetch_site, "/guides/getting-started")
    one(doc, './/h2[@id="configure-pyproject-toml"]')


def test_internal_links(fetch_site):
    check_links(fetch_site, PAGES)


def test_removed_page_is_detected(fetch_site):
    def incomplete(path):
        return None if path == "/guides/" else fetch_site(path)

    with pytest.raises(AssertionError, match="missing document: /guides/"):
        check_links(incomplete, PAGES)


def test_broken_heading_link_is_detected(fetch_site):
    def broken(path):
        body = fetch_site(path)
        if path == "/":
            return body.replace(b"#configure-pyproject-toml", b"#missing-heading")
        return body

    with pytest.raises(AssertionError, match="/guides/getting-started#missing-heading"):
        check_links(broken, PAGES)
