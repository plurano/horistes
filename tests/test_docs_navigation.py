# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The navigation, the front page links and the start command of the documentation."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from conftest import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import examples
import links
import site_check
from mkdocs.config import load_config

MAX_NAV_ITEMS = 512
HERO_COMMAND_BLOCK = re.compile(
    r'<div\s+class="vx-hero__command"[^>]*>(?P<body>.*?)</div>',
    re.DOTALL,
)
HTML_ATTR_TARGET = re.compile(r"""\b(?:src|href)\s*=\s*(['"])(?P<target>.*?)\1""")


def nav_tabs(nav: list[object]) -> list[str]:
    """Return top-level tab titles from a MkDocs nav list."""
    tabs: list[str] = []
    for entry in nav[:MAX_NAV_ITEMS]:
        if isinstance(entry, dict) and len(entry) == 1:
            tabs.append(str(next(iter(entry.keys()))))
        else:
            raise ValueError(f"unexpected top-level nav entry: {entry!r}")
    return tabs


def nav_pages(nav: list[object]) -> list[str]:
    """Return all referenced Markdown paths from a MkDocs nav tree without recursion."""
    pages: list[str] = []
    stack: list[object] = list(reversed(nav))
    for _ in range(MAX_NAV_ITEMS):
        if not stack:
            break
        item = stack.pop()
        if isinstance(item, str):
            pages.append(item)
        elif isinstance(item, dict):
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))
    if stack:
        raise ValueError(f"nav exceeds {MAX_NAV_ITEMS} nodes")
    return pages


def nav_tabs_and_pages(nav: list[object]) -> tuple[list[str], list[str]]:
    """Return top-level tab titles and all referenced Markdown paths without recursion."""
    return nav_tabs(nav), nav_pages(nav)


def missing_non_adr_nav_pages(docs_dir: Path, nav: list[object]) -> list[str]:
    """Return docs/*.md pages outside adr/ (plus adr/README.md) omitted from nav."""
    _, listed = nav_tabs_and_pages(nav)
    listed_set = set(listed)
    md_files = sorted(docs_dir.rglob("*.md"))
    if len(md_files) > site_check.MAX_SITE_FILES:
        raise ValueError(f"docs_dir exceeds {site_check.MAX_SITE_FILES} Markdown files")
    missing: list[str] = []
    for path in md_files[: site_check.MAX_SITE_FILES]:
        rel = path.relative_to(docs_dir).as_posix()
        if rel.startswith("adr/") and rel != "adr/README.md":
            continue
        if rel not in listed_set:
            missing.append(rel)
    return missing


def index_link_problems(root: Path, index_path: Path) -> tuple[list[str], int]:
    """Check Markdown and HTML relative targets in index_path against root."""
    problems, count = links.check_links(root, [index_path])
    text = index_path.read_text(encoding="utf-8")
    for line in links.unfenced_lines(text)[: site_check.MAX_SITE_FILES]:
        masked = links.without_code_spans(line)
        for match in list(HTML_ATTR_TARGET.finditer(masked))[: site_check.MAX_SITE_FILES]:
            target = match.group("target").strip()
            if not target or links.is_skipped(target):
                continue
            count += 1
            file_part = target.partition("#")[0]
            if file_part and not (index_path.parent / file_part).exists():
                problems.append(f"{index_path.name}: HTML target `{file_part}` does not exist")
    return problems, count


def hero_and_source_snippets(
    index_text: str, adoption_text: str
) -> tuple[tuple[str, str], tuple[str, str]]:
    """Return (lang, content) of the hero command block and the first adoption command block."""
    match = HERO_COMMAND_BLOCK.search(index_text)
    if match is None:
        raise ValueError("missing vx-hero__command block in index.md")
    hero_blocks = examples.fenced_blocks(match.group("body"))
    if len(hero_blocks) != 1:
        raise ValueError(f"expected 1 fenced block in vx-hero__command, found {len(hero_blocks)}")
    adoption_blocks = examples.fenced_blocks(adoption_text)
    if not adoption_blocks:
        raise ValueError("missing fenced blocks in adoption.md")
    _, hero_lang, hero_code = hero_blocks[0]
    _, src_lang, src_code = adoption_blocks[0]
    return (hero_lang, hero_code), (src_lang, src_code)


def test_development_tab_is_last() -> None:
    """Development is the final top-level navigation tab in mkdocs.yml."""
    config = load_config(str(ROOT / "mkdocs.yml"))
    tabs, _ = nav_tabs_and_pages(config["nav"])
    assert tabs == ["Home", "Start", "Guide", "Reference", "Status", "Development"]
    assert tabs[-1] == "Development"


def test_planted_development_not_last_detected() -> None:
    """A nav list placing another tab after Development fails the last-tab check."""
    planted_nav = [
        {"Home": "index.md"},
        {"Development": [{"Maintaining": "maintenance.md"}]},
        {"Status": "status.md"},
    ]
    tabs, _ = nav_tabs_and_pages(planted_nav)
    assert tabs[-1] != "Development"


def test_every_docs_page_outside_adr_is_in_nav() -> None:
    """Every Markdown page under docs/ outside adr/ (plus adr/README.md) appears in nav."""
    config = load_config(str(ROOT / "mkdocs.yml"))
    assert missing_non_adr_nav_pages(ROOT / "docs", config["nav"]) == []
    _, pages = nav_tabs_and_pages(config["nav"])
    adr_records_in_nav = [p for p in pages if p.startswith("adr/") and p != "adr/README.md"]
    assert adr_records_in_nav == []


def test_planted_omitted_docs_page_detected(tmp_path: Path) -> None:
    """An unlisted Markdown page outside adr/ is reported as missing from nav."""
    docs_dir = tmp_path / "docs"
    (docs_dir / "adr").mkdir(parents=True)
    (docs_dir / "index.md").write_text("# Home\n", encoding="utf-8")
    (docs_dir / "orphan.md").write_text("# Orphan\n", encoding="utf-8")
    (docs_dir / "adr" / "README.md").write_text("# ADRs\n", encoding="utf-8")
    (docs_dir / "adr" / "0001-record.md").write_text("# ADR 1\n", encoding="utf-8")
    nav = [{"Home": "index.md"}, {"Development": [{"ADRs": "adr/README.md"}]}]
    assert missing_non_adr_nav_pages(docs_dir, nav) == ["orphan.md"]


def test_every_relative_link_in_docs_index_exists() -> None:
    """Every relative Markdown link, anchor and asset reference in docs/index.md exists."""
    problems, count = index_link_problems(ROOT, ROOT / "docs" / "index.md")
    assert count >= 10
    assert problems == []


def test_planted_broken_index_link_and_anchor_refused(tmp_path: Path) -> None:
    """Missing target files and missing heading anchors in index.md are refused."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "adoption.md").write_text("# Adopting\n\n## Caller templates\n", encoding="utf-8")
    broken = docs_dir / "index.md"
    broken.write_text(
        "[missing](absent.md)\n[bad-anchor](adoption.md#no-such-heading)\n",
        encoding="utf-8",
    )
    problems, _ = index_link_problems(tmp_path, broken)
    assert len(problems) == 2


def test_hero_start_snippet_equals_source() -> None:
    """The render command in the docs/index.md hero matches docs/adoption.md verbatim."""
    index_text = (ROOT / "docs" / "index.md").read_text(encoding="utf-8")
    adoption_text = (ROOT / "docs" / "adoption.md").read_text(encoding="utf-8")
    hero, source = hero_and_source_snippets(index_text, adoption_text)
    assert hero == source


def test_planted_drifted_hero_snippet_refused() -> None:
    """A hero command block that drifts from docs/adoption.md fails comparison."""
    index_text = (ROOT / "docs" / "index.md").read_text(encoding="utf-8")
    adoption_text = (ROOT / "docs" / "adoption.md").read_text(encoding="utf-8")
    drifted = index_text.replace("--context context.toml", "--context wrong.toml", 1)
    hero, source = hero_and_source_snippets(drifted, adoption_text)
    assert hero != source
