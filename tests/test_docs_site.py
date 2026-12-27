# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The documentation site hook points links that leave docs/ at the forge."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ROOT
from markdown import Markdown

sys.path.insert(0, str(ROOT / "tools"))
import docs_site
import site_check
from mkdocs.config import load_config
from mkdocs.config.defaults import MkDocsConfig
from mkdocs.plugins import PluginCollection
from mkdocs.structure.files import File


@pytest.fixture
def site(tmp_path: Path, site_markdown: tuple[list[object], dict[str, object]]) -> MkDocsConfig:
    """A fixture repository with docs pages, an ADR, an asset and non-docs source files."""
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "docs" / "assets").mkdir()
    (tmp_path / "docs" / "releases").mkdir()
    (tmp_path / "docs" / "index.md").write_text("# Horistes\n", encoding="utf-8")
    (tmp_path / "docs" / "workflows.md").write_text("# Workflows\n", encoding="utf-8")
    (tmp_path / "docs" / "adr" / "README.md").write_text("# Decisions\n", encoding="utf-8")
    (tmp_path / "docs" / "releases" / "0.1.0.md").write_text("# 0.1.0\n", encoding="utf-8")
    (tmp_path / "docs" / "assets" / "x.svg").write_text("<svg/>\n", encoding="utf-8")
    (tmp_path / "templates" / "callers").mkdir(parents=True)
    (tmp_path / "README.md").write_text("# Forge front page\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text("# Source\n", encoding="utf-8")
    (tmp_path / "renovate.json").write_text("{}\n", encoding="utf-8")
    config = MkDocsConfig(config_file_path=str(tmp_path / "mkdocs.yml"))
    config.docs_dir = str(tmp_path / "docs")
    config.site_dir = str(tmp_path / "site")
    config.markdown_extensions, config.mdx_configs = site_markdown
    config.plugins = PluginCollection()
    config.plugins.on_startup(command="build", dirty=False)
    return config


@pytest.fixture(scope="module")
def site_markdown() -> tuple[list[object], dict[str, object]]:
    """The Markdown extensions and their settings from the real mkdocs.yml."""
    real = load_config(str(ROOT / "mkdocs.yml"))
    return list(real.markdown_extensions), dict(real.mdx_configs)


def render(markdown: str, site: MkDocsConfig, source: str = "index.md") -> str:
    """Run the hook on a physical docs page and convert it as MkDocs does."""
    file = File(source, site.docs_dir, site.site_dir, True)
    text = docs_site.on_page_markdown(markdown, page=SimpleNamespace(file=file), config=site)
    assert text == markdown
    return Markdown(
        extensions=site.markdown_extensions, extension_configs=site.mdx_configs
    ).convert(text)


def destinations(html: str) -> list[str]:
    """The href and src values of the links and images in a rendered page, in order."""
    parser = site_check.PageParser()
    parser.feed(html)
    return [target for _, target in parser.urls]


FORGE = "https://github.com/plurano/horistes"


@pytest.mark.parametrize(
    ("source", "markdown", "expected"),
    [
        ("index.md", "[source](../Makefile)", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "[r](../README.md#workflows)", [f"{FORGE}/blob/main/README.md#workflows"]),
        ("index.md", "[t](../templates/callers)", [f"{FORGE}/tree/main/templates/callers"]),
        ("index.md", "![source](../Makefile)", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "[a](<../Makefile>)", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "[a](\n../Makefile)", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "[ref]\n\n[ref]: ../Makefile", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "[ref]\n\n[ref]:\n  ../Makefile", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "| a |\n| - |\n| [m](../Makefile) |", [f"{FORGE}/blob/main/Makefile"]),
        ("index.md", "- a\n\n    [m](../Makefile)", [f"{FORGE}/blob/main/Makefile"]),
        (
            "index.md",
            "<div markdown>\n\n[m](../Makefile)\n\n</div>",
            [f"{FORGE}/blob/main/Makefile"],
        ),
        (
            "index.md",
            "[![badge](https://example.com/badge)](../Makefile)",
            [f"{FORGE}/blob/main/Makefile", "https://example.com/badge"],
        ),
        ("adr/README.md", "[s](../../Makefile#source)", [f"{FORGE}/blob/main/Makefile#source"]),
        ("adr/README.md", "[root](../..)", [f"{FORGE}/tree/main/"]),
        (
            "releases/0.1.0.md",
            "[README](../../README.md#use-a-workflow)",
            [f"{FORGE}/blob/main/README.md#use-a-workflow"],
        ),
        ("index.md", r"[e](../renovate\.json)", [f"{FORGE}/blob/main/renovate.json"]),
        ("index.md", "[bounced](../docs/workflows.md#scorecard)", ["workflows.md#scorecard"]),
        ("index.md", "[docs-root](../docs/)", ["./"]),
        ("index.md", "[adr-dir](../docs/adr/)", ["adr/"]),
    ],
)
def test_relative_targets_rewritten(
    site: MkDocsConfig, source: str, markdown: str, expected: list[str]
) -> None:
    """Links and images leaving docs/ become forge blob/tree URLs while keeping fragments."""
    assert destinations(render(markdown, site, source)) == expected


@pytest.mark.parametrize(
    ("markdown", "target"),
    [
        ("[external](https://example.com/a.md#part)", "https://example.com/a.md#part"),
        ("[external](//example.com/a.md)", "//example.com/a.md"),
        ("[mail](mailto:team@example.com)", "mailto:team@example.com"),
        ("<team@example.com>", "mailto:team@example.com"),
        ("[anchor](#decisions)", "#decisions"),
        ("[local](README.md#decisions)", "README.md#decisions"),
        ("[guide](../workflows.md)", "../workflows.md"),
        ("![asset](../assets/x.svg)", "../assets/x.svg"),
        ("```inline``` [local](README.md)", "README.md"),
    ],
)
def test_other_targets_unchanged(site: MkDocsConfig, markdown: str, target: str) -> None:
    """External links, anchors and links inside docs/ keep their destination."""
    assert destinations(render(markdown, site, "adr/README.md")) == [target]


@pytest.mark.parametrize(
    "markdown",
    [
        "`[inside](../Makefile)`",
        "``[inside](../Makefile) `code` ``",
        "a `code [inside](../Makefile)\n[inside](../Makefile) end` b",
        "```md\n[inside](../Makefile)\n```\n",
        "~~~~md\n[inside](../Makefile)\n~~~~\n",
        "````md\n```\n[inside](../Makefile)\n```\n````\n",
        "- item\n\n    ```md\n    [inside](../Makefile)\n    ```\n",
        "1. item\n\n    - deeper\n\n        ```md\n        [inside](../Makefile)\n        ```\n",
        "> ```md\n> [inside](../Makefile)\n> ```\n",
        "text\n\n    [inside](../Makefile)\n",
        "text\n\n<!-- [inside](../Makefile) -->\n",
    ],
)
def test_code_and_comments_unchanged(site: MkDocsConfig, markdown: str) -> None:
    """A link shown as code or kept in a comment stays as written, and a link after it changes."""
    html = render(f"{markdown}\n\n[outside](../Makefile)\n", site)
    shown = re.sub(r"<(?!!)[^>]*>", "", html)
    assert shown.count("[inside](../Makefile)") == markdown.count("[inside](../Makefile)")
    lines = [t for t in destinations(html) if not t.startswith("#__codelineno")]
    assert lines == [f"{FORGE}/blob/main/Makefile"]


def test_each_page_gets_its_own_rewriter(site: MkDocsConfig) -> None:
    """A second page is resolved against its own folder, with one rewriter in the list."""
    render("[a](../Makefile)", site)
    assert destinations(render("[a](../../Makefile)", site, "adr/README.md")) == [
        f"{FORGE}/blob/main/Makefile"
    ]
    kept = [e for e in site.markdown_extensions if isinstance(e, docs_site.SourceLinks)]
    assert len(kept) == 1


def test_planted_escaping_link_refused(site: MkDocsConfig) -> None:
    """A relative link that resolves outside the repository checkout fails closed."""
    with pytest.raises(ValueError, match="link escapes the repository"):
        render("[escape](../../outside.md)", site)


@pytest.mark.parametrize("markdown", ["[gone](../missing.md)", "[gone](\n../missing.md)"])
def test_planted_missing_repository_target_refused(site: MkDocsConfig, markdown: str) -> None:
    """A link to a repository file that is not there fails instead of becoming a forge address."""
    with pytest.raises(ValueError, match="link target does not exist"):
        render(markdown, site)


@pytest.mark.parametrize("target", ["http://[bad", "a%00b.md"])
def test_planted_unreadable_link_names_its_page(site: MkDocsConfig, target: str) -> None:
    """A link no parser accepts stops the build with the page and the link in the message."""
    with pytest.raises(ValueError, match=r"index\.md: link target .*" + re.escape(target)):
        render(f"[x]({target})\n", site)


def test_planted_escaping_page_source_refused(site: MkDocsConfig) -> None:
    """A page src_uri that escapes docs_dir is refused before reading links."""
    with pytest.raises(ValueError, match="page source escapes docs_dir"):
        render("# Bad\n", site, "../README.md")
