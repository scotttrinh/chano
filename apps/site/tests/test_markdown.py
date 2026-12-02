import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import example, given, settings
from hypothesis import strategies as st
from site_contract import SITE, document, links, one, static_source, text


def build_article(root: Path, markdown: str):
    (root / "content").mkdir()
    (root / "content" / "example.md").write_text(markdown)
    shutil.copy2(SITE / "build.py", root)
    subprocess.run([sys.executable, root / "build.py"], check=True, capture_output=True)
    return document(static_source(root / "dist"), "/example")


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
def test_bookmark_slugs_and_h2_only_toc(case):
    heading, slug = case
    with TemporaryDirectory() as temp:
        doc = build_article(Path(temp), f"## {heading}\n### {heading}\n## {heading}\n")
    article = one(doc, ".//article")
    assert [(h.tag, h.get("id")) for h in article.iter() if h.tag in {"h2", "h3"}] == [
        ("h2", slug),
        ("h3", slug + "-2"),
        ("h2", slug + "-3"),
    ]
    toc = one(doc, './/*[@aria-label="On this page"]')
    label = text(one(article, ".//h3"))
    assert links(toc) == [[label, "#" + slug], [label, "#" + slug + "-3"]]


def test_table_and_literal_fenced_code(tmp_path):
    sample = 'if a < b and c > 0:\n    print("<b> &amp; </b>")\n'
    doc = build_article(
        tmp_path, f"| Key | Value |\n|---|---|\n| A | B |\n\n```python\n{sample}```\n"
    )
    article = one(doc, ".//article")
    table = one(article, ".//table")
    assert any(
        "vbg-table-wrap" in parent.get("class", "").split() and table in parent
        for parent in article.iter()
    )
    assert [text(th) for th in table.findall('.//thead//th[@scope="col"]')] == [
        "Key",
        "Value",
    ]
    code = one(article, ".//pre/code")
    assert list(code) == []
    assert code.text == sample
