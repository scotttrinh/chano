import shutil
import subprocess
import sys

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from site_contract import SITE, links, one, parse, text


@pytest.fixture(scope="module")
def render_article(tmp_path_factory):
    site = tmp_path_factory.mktemp("markdown-site")
    shutil.copytree(SITE / "app", site / "app")
    for module in SITE.glob("*.py"):
        shutil.copy2(module, site)
    guide = site / "app/guides/getting_started/content.md"

    def render(markdown):
        guide.write_text("---\ntitle: Test guide\nsection: guides\n---\n" + markdown)
        # A fresh app process loads the new Markdown, just as a dev reload would.
        return parse(
            subprocess.check_output([sys.executable, "-c", _REQUEST_ARTICLE], cwd=site)
        )

    return render


_REQUEST_ARTICLE = """\
import asyncio
import sys
import httpx
from site_dev import create_app

async def main():
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("http://docs.test/guides/getting-started")
        response.raise_for_status()
        sys.stdout.buffer.write(response.content)

asyncio.run(main())
"""


@st.composite
def heading_and_slug(draw):
    words = draw(
        st.lists(
            st.from_regex(r"[A-Za-z][a-z0-9]{0,8}", fullmatch=True),
            min_size=2,
            max_size=4,
        )
    )
    separator = draw(st.sampled_from([" ", " / ", ": ", ".", " - ", " + "]))
    return separator.join(words), "-".join(word.lower() for word in words)


@settings(max_examples=12, deadline=None)
@given(case=heading_and_slug())
@example(case=("!!!", "section"))
@example(case=("Configure `pyproject.toml`", "configure-pyproject-toml"))
def test_bookmark_slugs_and_h2_only_toc(render_article, case):
    heading, slug = case
    page = render_article(f"## {heading}\n### {heading}\n## {heading}\n")
    article = one(page, ".//article")
    assert [(h.tag, h.get("id")) for h in article.iter() if h.tag in {"h2", "h3"}] == [
        ("h2", slug),
        ("h3", slug + "-2"),
        ("h2", slug + "-3"),
    ]
    label = text(one(article, ".//h3"))
    toc = one(page, './/aside[@aria-label="On this page"]')
    assert links(toc) == [[label, f"#{slug}"], [label, f"#{slug}-3"]]


def test_table_header_scope_and_scroll_wrapper(render_article):
    page = render_article("| Key | Value |\n|---|---|\n| A | B |\n")
    article = one(page, ".//article")
    table = one(article, ".//table")
    assert any(
        "vbg-table-wrap" in parent.get("class", "").split() and table in parent
        for parent in article.iter()
    )
    assert [text(th) for th in table.findall('.//thead//th[@scope="col"]')] == [
        "Key",
        "Value",
    ]


@pytest.mark.parametrize(
    ("info", "data_lang", "css_class"),
    [
        ("python", "python", "language-python"),
        ("sh", "sh", "language-bash"),
        ("plaintext", None, "nohighlight"),
        ("", None, "nohighlight"),
    ],
)
def test_literal_fenced_code(render_article, info, data_lang, css_class):
    sample = 'if a < b and c > 0:\n    print("<b> &amp; </b>")\n'
    page = render_article(f"```{info}\n{sample}```\n")
    pre = one(page, ".//article//pre")
    assert pre.get("class") == "vbg-custom-code"
    assert pre.get("data-lang") == data_lang
    code = one(pre, "./code")
    assert code.get("class") == css_class
    assert list(code) == []
    assert code.text == sample
