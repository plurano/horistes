# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Documentation site hook, strict build, outside-host scan and navigation invariants."""

from __future__ import annotations

import re
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import ROOT
from markdown import Markdown

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
import docs_site
import examples
import links
import site_check
from mkdocs.config import load_config
from mkdocs.config.defaults import MkDocsConfig
from mkdocs.plugins import PluginCollection
from mkdocs.structure.files import File

MAX_NAV_ITEMS = 512
PAGE_HEAD = '\n<!doctype html>\n<html lang="en" class="no-js">\n  <head>'
HERO_COMMAND_BLOCK = re.compile(
    r'<div\s+class="vx-hero__command"[^>]*>(?P<body>.*?)</div>',
    re.DOTALL,
)
HTML_ATTR_TARGET = re.compile(r"""\b(?:src|href)\s*=\s*(['"])(?P<target>.*?)\1""")


class _TabsParser(HTMLParser):
    """Read top-level navigation tab labels from a rendered Material page."""

    def __init__(self) -> None:
        """Initialise tab list and active-link flag."""
        super().__init__()
        self.tabs: list[str] = []
        self._in_tab_link = False
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Enter a tab link when an anchor carries class md-tabs__link."""
        if tag != "a":
            return
        classes = {
            token
            for key, val in attrs[:32]
            if key.lower() == "class" and val
            for token in val.split()
        }
        if "md-tabs__link" in classes:
            self._in_tab_link = True
            self._chunks = []

    def handle_data(self, data: str) -> None:
        """Accumulate label text inside a tab link."""
        if self._in_tab_link:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Store the trimmed tab label when the anchor closes."""
        if tag == "a" and self._in_tab_link:
            self._in_tab_link = False
            label = "".join(self._chunks).strip()
            if label:
                self.tabs.append(label)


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


@pytest.fixture(scope="module")
def built_site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the real documentation site once in strict mode and return the output directory."""
    output = tmp_path_factory.mktemp("horistes-site") / "site"
    done = subprocess.run(
        ["bash", str(ROOT / "scripts/ci/mkdocs-build.sh"), "--site-dir", str(output)]
        + ["--venv", sys.prefix],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return output


def test_real_tree_strict_build(built_site: Path) -> None:
    """The real docs tree builds cleanly with --strict and renders hero, diagrams and ADRs."""
    assert (built_site / "index.html").is_file()
    assert (built_site / "adoption" / "index.html").is_file()
    assert (built_site / "status" / "index.html").is_file()
    assert (built_site / "adr" / "index.html").is_file()
    assert (
        built_site / "adr" / "0147-the-documentation-site-is-built-from-docs" / "index.html"
    ).is_file()
    home = (built_site / "index.html").read_text(encoding="utf-8")
    assert "vx-hero" in home
    assert "call-flow.light.svg#only-light" in home
    assert "call-flow.dark.svg#only-dark" in home
    assert 'class="mermaid"' not in home


def test_every_local_link_of_the_built_site_has_a_target(built_site: Path) -> None:
    """No page links to a missing local page, file or heading, raw HTML included."""
    assert site_check.dead_local_links(built_site) == []


@pytest.mark.parametrize(
    ("planted", "dead"),
    [
        ('<a href="../Makefile">raw</a>', ["index.html: ../Makefile"]),
        ('<img src="missing.svg">', ["index.html: missing.svg"]),
        ('<a href="page/#gone">anchor</a>', ["index.html: page/#gone"]),
        ('<script src="gone.js"></script>', ["index.html: gone.js"]),
        ('<link rel="stylesheet" href="gone.css">', ["index.html: gone.css"]),
        ('<source src="gone.webm">', ["index.html: gone.webm"]),
        ('<video poster="gone.png"></video>', ["index.html: gone.png"]),
        ('<area href="gone/">', ["index.html: gone/"]),
        ('<img srcset="page/index.html 1x, gone.png 2x">', ["index.html: gone.png"]),
        ('<img srcset="a,b.png">', []),
        ('<img srcset="a,b.png, page/index.html 2x">', []),
        ('<img srcset="a,b.png 1x,gone.png 2x">', ["index.html: gone.png"]),
        ('<img srcset="gone,b.png 1x (a, b), a,b.png">', ["index.html: gone,b.png"]),
        ('<img srcset=" ,gone.png,, a,b.png 2x,">', ["index.html: gone.png"]),
        ('<a href="https:gone.html">same scheme</a>', ["index.html: https:gone.html"]),
        ('<a href="HTTPS:page/#gone">same scheme</a>', ["index.html: HTTPS:page/#gone"]),
        ('<a href="https:/gone.html">same scheme</a>', ["index.html: https:/gone.html"]),
        ('<a href="https:page/#here">p</a><a href="https:/horistes/page/">p</a>', []),
        ('<a href="http:gone.html">host</a><a href="https:///gone.example/">host</a>', []),
        ('<a href="https:\\\\gone.example/">host</a><a href="page\\index.html">p</a>', []),
        ('<a href="https:here:one.html">p</a><a href="https:#top">t</a>', []),
        ('<a href="https:gone:here.html">colon</a>', ["index.html: https:gone:here.html"]),
        ('<a href="https:https://gone/x">path</a>', ["index.html: https:https://gone/x"]),
        ('<a href="https:#gone">anchor</a>', ["index.html: https:#gone"]),
        ('<a href="///horistes/gone/">host</a><a href="//horistes/gone/">host</a>', []),
        ('<svg><use xlink:href="#gone"/></svg>', ["index.html: #gone"]),
        ('<a href="../beside.html">beside</a>', ["index.html: ../beside.html"]),
        ('<a href="%2e%2e/beside.html">beside</a>', ["index.html: %2e%2e/beside.html"]),
        ('<a href="/horistes/../beside.html">b</a>', ["index.html: /horistes/../beside.html"]),
        ('<a href="/etc/passwd">machine</a>', ["index.html: /etc/passwd"]),
        ('<a href="/">host</a>', ["index.html: /"]),
        ('<a href="page/index.html/">file</a>', ["index.html: page/index.html/"]),
        ('<a href="page/#here">anchor</a><a href="/horistes/page/">p</a><a href="#top">t</a>', []),
    ],
)
def test_planted_dead_local_link_detected(tmp_path: Path, planted: str, dead: list[str]) -> None:
    """The check names a missing file or heading and a file beside the site, and no real one."""
    (tmp_path / "beside.html").touch()
    tmp_path /= "site"
    tmp_path.mkdir()
    (tmp_path / "page").mkdir()
    for name in ("a,b.png", "here:one.html", "here.html"):
        (tmp_path / name).touch()
    (tmp_path / "page/index.html").write_text('<h2 id="here">Here</h2>', encoding="utf-8")
    (tmp_path / "index.html").write_text(f'<p id="top">{planted}</p>', encoding="utf-8")
    assert site_check.dead_local_links(tmp_path) == dead


def test_every_local_file_of_the_built_stylesheets_exists(built_site: Path) -> None:
    """Each font and picture a stylesheet loads is part of the site."""
    assert site_check.missing_css_files(built_site) == []


def test_planted_missing_font_detected(tmp_path: Path) -> None:
    """The stylesheet check names a missing font and passes a real one, data and other hosts."""
    (tmp_path / "css").mkdir()
    (tmp_path / "here.woff2").touch()
    (tmp_path / "css/site.css").write_text(
        "a{src:url(../here.woff2)}b{src:url('../gone.woff2')}"
        "c{mask:url(data:image/svg+xml,x)}d{src:url(https://example.org/x.woff2)}",
        encoding="utf-8",
    )
    (tmp_path / "index.html").write_text(
        "<p style='mask:url(here.woff2)'></p><p style='mask:url(gone-a.svg)'></p>"
        "<style>@import 'gone-b.css';</style>",
        encoding="utf-8",
    )
    assert site_check.missing_css_files(tmp_path) == [
        "css/site.css: ../gone.woff2",
        "index.html: gone-a.svg",
        "index.html: gone-b.css",
    ]


@pytest.mark.parametrize(
    ("css", "target"),
    [
        (r"p{src:url(here.woff2\29 gone.woff2)}", "here.woff2)gone.woff2"),
        (r"p{src:url(here.woff2\)gone.woff2)}", "here.woff2)gone.woff2"),
        (r"p{src:url('here.woff2\27 )gone')}", "here.woff2')gone"),
        (r'p{src:url("here.woff2\22 )gone")}', 'here.woff2")gone'),
        (r"p{src:url(here.woff2\20 gone)}", "here.woff2 gone"),
        (r"p{src:url(here.woff2\a gone)}", "here.woff2\ngone"),
        (r"p{src:url(here.woff2\5c gone)}", "here.woff2\\gone"),
        (r"@import 'here.woff2\27 gone';", "here.woff2'gone"),
        (r"p{src:\75 rl(g\6fne.woff2)}", "gone.woff2"),
        (r"p{src:url(g\6f\6e e.woff2)}", "gone.woff2"),
    ],
)
def test_an_escape_ends_no_address_of_a_stylesheet(tmp_path: Path, css: str, target: str) -> None:
    """An escaped bracket, quote or space is part of the name a browser asks for."""
    assert site_check.css_urls(site_check.active_css(css)) == [target]
    (tmp_path / "here.woff2").touch()
    (tmp_path / "site.css").write_text(css, encoding="utf-8")
    (tmp_path / "index.html").touch()
    assert site_check.missing_css_files(tmp_path) == [f"site.css: {target}"]


@pytest.mark.parametrize("start", ['p{background:url("', "p{background:url('", "p{src:url("])
@pytest.mark.parametrize("end", ["\n", "(", ""])
@pytest.mark.parametrize("escape", ["\\a ", "\\c ", "\\d "])
def test_escapes_in_an_open_address_are_read_in_linear_time(
    start: str, end: str, escape: str
) -> None:
    """Each escape has one reading, so an address that never closes is given up at once."""
    began = time.monotonic()
    site_check.css_urls(site_check.active_css(start + escape * 20_000 + end))
    site_check.css_urls(site_check.active_css('@import "' + escape * 20_000 + end))
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("value", ["," * 200_000, "a 1x" + "," * 200_000, "a (" * 100_000])
def test_a_long_srcset_is_read_in_linear_time(value: str) -> None:
    """A run of commas or of open brackets is read once, not once per character."""
    start = time.monotonic()
    assert len(site_check.srcset_urls(value)) <= 1
    assert time.monotonic() - start < 10


def test_pages_workflow_starts_from_main_and_uploads_only_the_built_site() -> None:
    """Only a push to main starts it, and it uploads the folder the build step filled.

    A start by hand on a branch "Main" would pass a condition on main, because the forge
    ignores case in expressions, so there is no such start.
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as true.
    assert workflow[True] == {"push": {"branches": ["main"]}}
    steps = workflow["jobs"]["build"]["steps"]
    builds = [step["run"] for step in steps if "mkdocs-build.sh" in step.get("run", "")]
    assert builds == ["bash scripts/ci/mkdocs-build.sh --site-dir site"]
    uploads = [
        step["with"]
        for step in steps
        if step.get("uses", "").startswith("actions/upload-pages-artifact@")
    ]
    assert [upload["path"] for upload in uploads] == ["site"]


def test_pages_workflow_queues_its_runs_and_cancels_none() -> None:
    """One queue for the runs of main, and no waiting run is cancelled by a running one."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    assert workflow["concurrency"] == {"group": "pages", "cancel-in-progress": False}


def test_pages_workflow_builds_what_main_holds_now() -> None:
    """A repeated older run builds the current pages, not those of its own commit."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    checkouts = [
        step["with"]["ref"]
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts == ["main"]


def test_pages_workflow_publishes_only_the_site_of_its_own_attempt() -> None:
    """A repeat of the failed jobs alone finds no site instead of publishing an older one."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    name = "github-pages-${{ github.run_attempt }}"
    upload = workflow["jobs"]["build"]["steps"][-1]
    assert upload["uses"].startswith("actions/upload-pages-artifact@")
    assert upload["with"]["name"] == name
    (publish,) = workflow["jobs"]["deploy"]["steps"]
    assert publish["uses"].startswith("actions/deploy-pages@")
    assert publish["with"] == {"artifact_name": name}


def test_pages_workflow_gives_each_job_only_its_own_rights() -> None:
    """The build job only reads, only the deploy job may publish, and no failure is ignored."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    assert workflow["permissions"] == {}
    rights = {name: job["permissions"] for name, job in workflow["jobs"].items()}
    assert rights == {
        "build": {"contents": "read"},
        "deploy": {"pages": "write", "id-token": "write"},
    }
    assert workflow["jobs"]["deploy"]["needs"] == "build"
    for job in workflow["jobs"].values():
        assert "continue-on-error" not in job
        assert not any("continue-on-error" in step for step in job["steps"])


def test_site_check_passes_the_built_site(
    built_site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The check that guards publishing accepts the real site."""
    assert site_check.main([str(built_site)]) == 0
    assert "PASS" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("html", "css", "problem"),
    [
        ("<script src='https://cdn.example.com/x.js'></script>", "", "loads another host"),
        ("<iframe src='https://video.example.com/x'></iframe>", "", "loads another host"),
        ('<div data-md-component="source"></div>', "", "asks the forge API"),
        ("<a href='gone/'>gone</a>", "", "dead local link"),
        ("<p>text</p>", "a{src:url(gone.woff2)}", "missing style file"),
    ],
)
def test_site_check_refuses_each_planted_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], html: str, css: str, problem: str
) -> None:
    """Every kind of problem alone makes the check end with 1 and is named."""
    page = f"{PAGE_HEAD}{site_check.POLICY_TAG}</head><body>{html}</body></html>"
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    (tmp_path / "s.css").write_text(css, encoding="utf-8")
    assert site_check.main([str(tmp_path)]) == 1
    *errors, total = capsys.readouterr().err.splitlines()
    assert errors
    assert all(problem in line for line in errors)
    assert f"{len(errors)} findings" in total


@pytest.mark.parametrize(
    "page",
    [
        f"{PAGE_HEAD}</head><body></body></html>",
        f"{PAGE_HEAD}<script src='a.js'></script>{site_check.POLICY_TAG}</head></html>",
        f"<!-- {PAGE_HEAD}{site_check.POLICY_TAG} -->{PAGE_HEAD}</head></html>",
        f"<!DOCTYPE html><html><body><head>{site_check.POLICY_TAG}</head></html>",
        f"{PAGE_HEAD}{site_check.POLICY_TAG.replace(' data:', ' data: https:')}</head></html>",
        f"{PAGE_HEAD}<!-- {site_check.POLICY_TAG} --></head></html>",
        f"\u00a0{PAGE_HEAD}{site_check.POLICY_TAG}</head></html>",
        f"{PAGE_HEAD.replace('  <head>', '\u00a0<head>')}{site_check.POLICY_TAG}</head></html>",
        f"{PAGE_HEAD.replace('  <head>', '\v<head>')}{site_check.POLICY_TAG}</head></html>",
        f"{PAGE_HEAD.replace('no-js"', 'no-js')}{site_check.POLICY_TAG}</head></html>",
        "",
    ],
)
def test_a_page_that_does_not_open_with_the_policy_is_refused(tmp_path: Path, page: str) -> None:
    """The exact policy stands first in the head, or the page is a finding."""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    assert site_check.pages_without_policy(tmp_path) == ["index.html"]


def test_the_policy_names_no_other_host() -> None:
    """Nothing is allowed by default, and each exception names only the site or the page itself.

    form-action and base-uri do not fall back to default-src, so a missing one is no refusal.
    """
    parts = dict(part.split(" ", 1) for part in site_check.POLICY.split("; "))
    assert parts == {
        "default-src": "'none'",
        "script-src": "'self' 'unsafe-inline'",
        "style-src": "'self' 'unsafe-inline'",
        "img-src": "'self' data:",
        "font-src": "'self'",
        "connect-src": "'self'",
        "worker-src": "'self'",
        "manifest-src": "'self'",
        "form-action": "'self'",
        "base-uri": "'none'",
    }


@pytest.mark.parametrize("name", ["s.CSS", "page.htm", "page.HTML", "page.xhtml", "page"])
def test_a_file_of_an_unknown_kind_is_refused(tmp_path: Path, name: str) -> None:
    """A page or stylesheet under a name the check does not read is a finding."""
    (tmp_path / "sub.d").mkdir()
    (tmp_path / "a.css").write_text("a{}", encoding="utf-8")
    (tmp_path / "sub.d" / name).write_text("a{}", encoding="utf-8")
    assert site_check.unknown_files(tmp_path) == [f"sub.d/{name}"]


def test_the_policy_step_refuses_a_page_of_another_shape() -> None:
    """The build stops when the theme no longer opens its pages as the policy step expects."""
    with pytest.raises(ValueError, match="does not open with"):
        docs_site.on_post_page("<html><body></body></html>")


def test_the_policy_step_leaves_other_templates_alone() -> None:
    """The sitemap is a template too, but no page."""
    assert docs_site.on_post_template("<urlset/>", template_name="sitemap.xml") == "<urlset/>"


def test_unclosed_css_is_read_in_linear_time() -> None:
    """An address that never closes runs to the end of the sheet once, not once per mark."""
    start = time.monotonic()
    assert site_check.css_urls(site_check.active_css("url(a " * 200_000)) == []
    assert site_check.css_urls("url(" * 50_000) == []
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("count", [0, 2])
def test_site_check_refuses_a_wrong_call_or_an_empty_site(tmp_path: Path, count: int) -> None:
    """A missing or extra argument and a folder without pages end with 3."""
    assert site_check.main([str(tmp_path)] * count) == 3
    assert site_check.main([str(tmp_path)]) == 3


def test_no_built_page_asks_the_forge_for_repository_facts(built_site: Path) -> None:
    """Every page links the repository without the mark that makes the theme call the forge API."""
    pages = sorted(built_site.rglob("*.html"))
    assert built_site / "404.html" in pages
    assert 0 < len(pages) <= site_check.MAX_SITE_FILES
    for page in pages[: site_check.MAX_SITE_FILES]:
        text = page.read_text(encoding="utf-8")
        assert 'class="md-source"' in text, page
        assert 'data-md-component="source"' not in text, page


def test_no_built_page_or_css_loads_another_host(built_site: Path) -> None:
    """No built HTML page or CSS stylesheet loads fonts, scripts, styles or images externally."""
    assert site_check.outside_host_findings(built_site) == []


@pytest.mark.parametrize(
    ("html", "css", "expected_part"),
    [
        (
            "<!doctype html><link rel='stylesheet' href='s.css'>",
            '@font-face { src: url("https://fonts.gstatic.com/s/inter/v18/x.woff2"); }',
            "fonts.gstatic.com",
        ),
        (
            "<!doctype html><link rel='stylesheet' href='s.css'>",
            '@import "https://fonts.googleapis.com/css2?family=Inter";',
            "fonts.googleapis.com",
        ),
        (
            "<!doctype html><link rel='stylesheet' href='s.css'>",
            ".x { background-image: url(//cdn.example.com/bg.svg); }",
            "cdn.example.com",
        ),
        (
            "<!doctype html><script src='https://unpkg.com/mermaid/dist/mermaid.min.js'></script>",
            "body { color: #000; }",
            "unpkg.com",
        ),
        (
            "<!doctype html><link rel='stylesheet' href='https://fonts.googleapis.com/css?family=Inter'>",
            "body { color: #000; }",
            "fonts.googleapis.com",
        ),
        (
            "<!doctype html><link rel='preload' href='https://cdn.example.com/f.woff2' as='font'>",
            "body { color: #000; }",
            "cdn.example.com",
        ),
        (
            "<!doctype html><link rel='icon' href='https://cdn.example.com/favicon.png'>",
            "body { color: #000; }",
            "cdn.example.com",
        ),
        (
            "<!doctype html><img src='https://img.shields.io/badge/a-b-blue'>",
            "body { color: #000; }",
            "img.shields.io",
        ),
    ],
    ids=[
        "outside-font-face",
        "outside-css-import",
        "protocol-relative-css-url",
        "outside-script-src",
        "outside-link-stylesheet",
        "outside-link-preload",
        "outside-link-icon",
        "outside-img-src",
    ],
)
def test_planted_outside_font_and_assets_refused(
    tmp_path: Path, html: str, css: str, expected_part: str
) -> None:
    """Planted external fonts, stylesheets, preloads, icons, scripts and images are refused."""
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    (tmp_path / "s.css").write_text(css, encoding="utf-8")
    findings = site_check.outside_host_findings(tmp_path)
    assert findings
    assert any(expected_part in item for item in findings), findings


OUTSIDE_HTML = {
    "object": "<object data='https://x.example/a'></object>",
    "local-object": "<object data='a.html'></object>",
    "embed": "<embed src='https://x.example/a'>",
    "local-portal": "<portal src='a.html'></portal>",
    "local-embed": "<embed src='a.html'>",
    "local-iframe": "<iframe src='a.html'></iframe>",
    "srcdoc": "<p srcdoc='&lt;img src=a&gt;'></p>",
    "tab-in-host": "<p data-next='/\t/x.example/a'>a</p>",
    "iframe-srcdoc": "<iframe srcdoc='&lt;img src=a&gt;'></iframe>",
    "base": "<base href='https://x.example/'>",
    "local-base": "<base href='sub/'>",
    "refresh": "<meta http-equiv='Refresh' content='0; url=other/'>",
    "meta-content": "<meta property='og:image' content='https://x.example/a.png'>",
    "poster": "<video poster='https://x.example/a.png'></video>",
    "video": "<video src='https://x.example/a.webm'></video>",
    "audio": "<audio src='https://x.example/a.ogg'></audio>",
    "track": "<track src='https://x.example/a.vtt'>",
    "source-srcset": "<source srcset='a.png 1x, https://x.example/a.png 2x'>",
    "img-srcset": "<img srcset='//x.example/a.png 2x'>",
    "image-input": "<input type='image' src='https://x.example/a.png'>",
    "svg-image": "<svg><image href='https://x.example/a.png'/></svg>",
    "svg-use": "<svg><use xlink:href='https://x.example/a.svg#i'/></svg>",
    "background": "<table background='https://x.example/a.png'></table>",
    "prefetch": "<link rel='prefetch' href='https://x.example/a'>",
    "manifest": "<link rel='manifest' href='https://x.example/a'>",
    "two-rels": "<link rel='canonical stylesheet' href='https://x.example/a'>",
    "repeated-rel": "<link rel='stylesheet' rel='canonical' href='https://x.example/a'>",
    "imagesrcset": "<link rel='preload' as='image' imagesrcset='https://x.example/a 1x'>",
    "ping": "<a href='#' ping='https://x.example/a'>a</a>",
    "form": "<form action='https://x.example/a'></form>",
    "handler": "<p onclick='fetch(\"https://x.example/a\")'>a</p>",
    "unknown-attribute": "<p data-next='//x.example/a'>a</p>",
    "script-link": "<a href='javascript:load()'>a</a>",
    "data-script": "<script src='data:text/javascript,load()'></script>",
    "inline-script": "<script>import('https://x.example/a.js')</script>",
    "inline-module": "<script type='module'>import '//x.example/a.js'</script>",
    "escaped-slashes": '<script>fetch("https:\\/\\/x.example/a")</script>',
    "unclosed-script": "<script>fetch('https://x.example/a')",
    "style-attribute": "<p style='background:url(https://x.example/a)'>a</p>",
    "style-element": "<style>p{background:url(//x.example/a)}</style>",
    "unclosed-style": "<style>p{background:url(//x.example/a)}",
    "backslashes": "<img src='\\\\x.example/a.png'>",
    "mixed-slashes": "<img src='/\\x.example/a.png'>",
    "tab-in-scheme": "<img src='ht\ttps://x.example/a.png'>",
    "entity": "<img src='&#104;ttps://x.example/a.png'>",
    "capitals": "<IMG SRC='HTTPS://x.example/a.png'>",
    "wrong-namespace": "<svg xmlns='https://x.example/a'></svg>",
}
OUTSIDE_CSS = {
    "image-set": 'p{background:image-set("https://x.example/a.png" 1x)}',
    "src-function": 'p{background:src("//x.example/a.png")}',
    "import-layer": '@import "https://x.example/a.css" layer(a);',
    "escaped-letter": "p{background:url(\\68 ttps://x.example/a)}",
    "escaped-slash": "p{background:url(\\2f\\2fx.example/a)}",
    "escaped-line-end-in-scheme": "p{background:url('ht\\a tps://x.example/a')}",
    "escaped-function": "p{background:u\\72l(https://x.example/a)}",
    "comment-in-string": 'p{content:"/*"}q{background:url(https://x.example/a)}r{content:"*/"}',
    "string-in-comment": "/* ' */p{background:url(https://x.example/a)}/* ' */",
    "after-embedded-picture": (
        "p{mask:url('data:image/svg+xml,<svg/>')}q{mask:url(https://x.example/a)}"
    ),
    "after-escaped-quote": (
        'p{mask:url("data:image/svg+xml,\\"")}q{mask:url(https://x.example/a)}'
    ),
    "escaped-quote-in-a-name": '.a\\"b{content:"/*"}r{mask:url(https://x.example/a)}',
    "comment-in-address": "p{mask:url(/*)}q{mask:url(https://x.example/a)}/* */",
    "comment-after-broken-string": (
        "p{content:'\n}q{content:'/*'}r{mask:url(https://x.example/a)}/* */"
    ),
    "embedded-page": "p{mask:url('data:text/html,<img src=//x.example/a>')}",
}


def outside_findings(folder: Path, html: str, css: str) -> list[str]:
    """Run the outside address check on a site of one page and one stylesheet."""
    (folder / "index.html").write_text(html, encoding="utf-8")
    (folder / "s.css").write_text(css, encoding="utf-8")
    return site_check.outside_host_findings(folder)


@pytest.mark.parametrize("html", OUTSIDE_HTML.values(), ids=OUTSIDE_HTML)
def test_an_outside_address_is_refused_in_any_part_of_a_page(tmp_path: Path, html: str) -> None:
    """The element, the attribute and the spelling make no difference."""
    found = outside_findings(tmp_path, html, "")
    assert found
    assert all(item.startswith("index.html: ") for item in found)


@pytest.mark.parametrize("css", OUTSIDE_CSS.values(), ids=OUTSIDE_CSS)
def test_an_outside_address_is_refused_in_any_part_of_a_stylesheet(
    tmp_path: Path, css: str
) -> None:
    """The CSS function, escapes and comment marks make no difference."""
    assert outside_findings(tmp_path, "", css)
    assert outside_findings(tmp_path, f"<style>{css}</style>", "")


def test_links_namespaces_and_embedded_pictures_are_no_outside_load(tmp_path: Path) -> None:
    """What loads nothing by itself passes, and so does a commented-out address."""
    html = (
        "<link rel='canonical' href='https://x.example/'><a href='https://x.example/a'>a</a>"
        "<map><area href='//x.example/a'></map><a href='mailto:a@x.example'>m</a>"
        "<svg xmlns='http://www.w3.org/2000/svg' xmlns:xlink='http://www.w3.org/1999/xlink'></svg>"
        "<p>https://x.example/ as text</p><script>const half = 1 / 2; // half</script>"
    )
    css = (
        '/* https://x.example/ */ p{mask:url("data:image/svg+xml,<svg xmlns='
        "'http://www.w3.org/2000/svg'>\\3c !-- https://x.example/ --></svg>\")}"
        "q{background:url(../a.png)}"
    )
    assert outside_findings(tmp_path, html, css) == []


def test_development_tab_is_last(built_site: Path) -> None:
    """Development is the final top-level navigation tab in mkdocs.yml and rendered HTML."""
    config = yaml.load((ROOT / "mkdocs.yml").read_text(encoding="utf-8"), Loader=ciwf.StrictLoader)
    tabs, _ = nav_tabs_and_pages(config["nav"])
    assert tabs == ["Home", "Start", "Guide", "Reference", "Status", "Development"]
    assert tabs[-1] == "Development"

    parser = _TabsParser()
    parser.feed((built_site / "index.html").read_text(encoding="utf-8"))
    assert parser.tabs[-1] == "Development"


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
    config = yaml.load((ROOT / "mkdocs.yml").read_text(encoding="utf-8"), Loader=ciwf.StrictLoader)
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


@pytest.fixture
def builder(site: MkDocsConfig) -> Path:
    """A stand-in builder checks arguments and emits only the required home artifact."""
    root = Path(site.config_file_path).parent
    (root / "mkdocs.yml").write_text("site_name: fixture\n", encoding="utf-8")
    (root / "tools").mkdir()
    (root / "tools/docs_site.py").write_text("# fixture\n", encoding="utf-8")
    (root / "tools/site_check.py").write_text("# fixture\n", encoding="utf-8")
    binary = root / ".venv/bin"
    binary.mkdir(parents=True)
    python = binary / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '*/tools/site_check.py) printf "%s" "$2" >"${1%/tools/*}/checked-path"\n'
        '  [ ! -e "${1%/tools/*}/bad-site" ] ;;\n'
        "*) printf '0+fixture\\n' ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    mkdocs = binary / "mkdocs"
    mkdocs.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "from pathlib import Path\n"
        "assert sys.argv[1:3] == ['build', '--strict'], sys.argv\n"
        "assert sys.argv[3] == '--config-file', sys.argv\n"
        "assert sys.argv[5] == '--site-dir', sys.argv\n"
        "root = Path(sys.argv[4]).parent\n"
        "output = Path(sys.argv[6])\n"
        "(root / 'build-path').write_text(str(output))\n"
        "output.mkdir(parents=True, exist_ok=True)\n"
        "if not (root / 'no-index').exists():\n"
        "    (output / 'index.html').write_text('<h1>Fixture</h1>')\n"
        "sys.exit(3 if (root / 'fail').exists() else 0)\n",
        encoding="utf-8",
    )
    mkdocs.chmod(0o755)
    return root


def build_fixture(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Exercise the real wrapper with a bounded stand-in build, outside the checkout."""
    return subprocess.run(
        ["bash", str(ROOT / "scripts/ci/mkdocs-build.sh"), "--root", str(root), *arguments],
        cwd=root.parent,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_wrapper_temporary_output_cleaned(builder: Path) -> None:
    """The default output is verified then removed; the closing line names tools and count."""
    done = build_fixture(builder)
    assert done.returncode == 0, done.stdout + done.stderr
    last = done.stdout.splitlines()[-1]
    assert "mkdocs-material " in last
    assert "5 documentation files" in last
    output = Path((builder / "build-path").read_text(encoding="utf-8"))
    assert not output.exists()


def test_wrapper_keeps_requested_output(builder: Path) -> None:
    """An explicit output directory is checked and survives the wrapper for artifact upload."""
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (builder / "site/index.html").is_file()
    checked = (builder / "checked-path").read_text(encoding="utf-8")
    assert checked == str(builder / "site")


def test_planted_bad_site_fails_the_wrapper(builder: Path) -> None:
    """A site the check refuses fails the build, so the workflow uploads nothing."""
    (builder / "bad-site").touch()
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 1
    assert "PASS" not in done.stdout


@pytest.mark.parametrize("relative", [False, True])
def test_wrapper_uses_the_named_tool_environment(builder: Path, relative: bool) -> None:
    """The tools come from --venv, also when the checkout has no .venv."""
    (builder / ".venv").rename(builder / "elsewhere")
    assert "run make tools" in build_fixture(builder).stderr
    named = f"{builder.name}/elsewhere" if relative else str(builder / "elsewhere")
    done = build_fixture(builder, "--venv", named)
    assert done.returncode == 0, done.stdout + done.stderr


def test_make_docs_passes_its_tool_environment() -> None:
    """The docs target honours VENV like the other tool targets."""
    done = subprocess.run(
        ["make", "--no-print-directory", "-n", "-o", "tools", "docs", "VENV=/planted/tools"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert done.stdout.splitlines()[-1] == (
        'bash scripts/ci/mkdocs-build.sh --venv "/planted/tools"'
    )


def test_wrapper_builds_below_a_symlinked_temporary_folder(
    builder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder the wrapper makes itself is used by its real path and removed."""
    (builder / "scratch").mkdir()
    (builder / "alias").symlink_to(builder / "scratch", target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(builder / "alias"))
    done = build_fixture(builder)
    assert done.returncode == 0, done.stdout + done.stderr
    used = Path((builder / "build-path").read_text(encoding="utf-8"))
    assert used.parent == (builder / "scratch").resolve()
    assert list((builder / "scratch").iterdir()) == []


@pytest.mark.parametrize(
    "name", ["mkdocs.yml", "docs/index.md", "tools/docs_site.py", "tools/site_check.py", "docs"]
)
def test_planted_symlink_input_refused(builder: Path, name: str) -> None:
    """Each direct input refuses a symlink even when its target is readable."""
    original = builder / name
    moved = original.with_name(original.name + ".real")
    original.rename(moved)
    original.symlink_to(moved)
    done = build_fixture(builder)
    assert done.returncode != 0
    assert "symlink" in done.stderr
    assert not (builder / "build-path").exists()


def test_planted_nested_symlink_input_refused(builder: Path) -> None:
    """A dangling nested input is rejected before MkDocs follows any symlinks."""
    (builder / "docs/assets/planted.svg").symlink_to(builder / "absent.svg")
    done = build_fixture(builder)
    assert done.returncode != 0
    assert "symlink input refused" in done.stderr


@pytest.mark.parametrize("tail", ["", "/", "//", "/.", "/nested", "/nested/"])
def test_planted_symlink_output_refused(builder: Path, tail: str) -> None:
    """Neither an output symlink nor a symlink ancestor may redirect build writes."""
    destination = builder / "output"
    destination.mkdir()
    (destination / "sentinel").write_text("keep", encoding="utf-8")
    alias = builder / "alias"
    alias.symlink_to(destination, target_is_directory=True)
    done = build_fixture(builder, "--site-dir", f"{alias}{tail}")
    assert done.returncode != 0
    assert "symlink" in done.stderr
    assert (destination / "sentinel").read_text(encoding="utf-8") == "keep"
    assert not (builder / "build-path").exists()


@pytest.mark.parametrize("tail", ["", "/"])
def test_planted_symlink_root_refused(builder: Path, tail: str) -> None:
    """The checkout may not be named through a symlink, with or without a trailing slash."""
    alias = builder.parent / f"{builder.name}-alias"
    alias.symlink_to(builder, target_is_directory=True)
    done = build_fixture(builder, "--root", f"{alias}{tail}")
    assert done.returncode != 0
    assert "symlink path refused" in done.stderr
    assert not (builder / "build-path").exists()


@pytest.mark.parametrize("name", ["tools", "hidden", "file"])
def test_planted_output_in_use_refused(builder: Path, name: str) -> None:
    """MkDocs empties its output folder, so a folder with files and a plain file are refused."""
    (builder / "hidden").mkdir()
    (builder / "hidden/.keep").write_text("kept", encoding="utf-8")
    (builder / "file").write_text("kept", encoding="utf-8")
    before = {path: path.read_bytes() for path in builder.rglob("*") if path.is_file()}
    done = build_fixture(builder, "--site-dir", str(builder / name))
    assert done.returncode == 1
    reason = "output is not a folder" if name == "file" else "output folder is not empty"
    assert f"{reason}: {builder / name}" in done.stderr
    assert {path: path.read_bytes() for path in builder.rglob("*") if path.is_file()} == before


def test_wrapper_accepts_an_empty_output_folder(builder: Path) -> None:
    """A folder the caller made for the site is fine as long as it holds nothing."""
    (builder / "site").mkdir()
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (builder / "site/index.html").is_file()


def test_site_limit_leaves_room_above_the_source_limit() -> None:
    """The largest set of sources the wrapper takes must fit the check of the finished site."""
    script = (ROOT / "scripts/ci/mkdocs-build.sh").read_text(encoding="utf-8")
    limits = [int(number) for number in re.findall(r"doc_count <= (\d+)", script)]
    assert len(limits) == 1
    assert 2 * limits[0] <= site_check.MAX_SITE_FILES


def test_site_limit_counts_files_and_not_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each page has a folder of its own, which must not use up the limit."""
    monkeypatch.setattr(site_check, "MAX_SITE_FILES", 2)
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "index.html").touch()
    assert site_check.unknown_files(tmp_path) == []
    (tmp_path / "c.html").touch()
    with pytest.raises(ValueError, match="expected 1 to 2"):
        site_check.unknown_files(tmp_path)


def test_planted_nested_symlink_output_refused(builder: Path) -> None:
    """A pre-existing output tree may not contain symlinks either."""
    output = builder / "output"
    output.mkdir()
    (output / "alias").symlink_to(builder / "Makefile")
    done = build_fixture(builder, "--site-dir", str(output))
    assert done.returncode != 0
    assert "symlink output refused" in done.stderr


@pytest.mark.parametrize("count", [0, 4096, 4097])
@pytest.mark.parametrize("suffix", ["md", "svg"])
def test_document_count_boundaries(builder: Path, count: int, suffix: str) -> None:
    """Count all inputs, including mixed Markdown and assets, at both size boundaries."""
    for existing in list((builder / "docs").rglob("*")):
        if existing.is_file():
            existing.unlink()
    if count > 0:
        (builder / "docs/index.md").write_text("# Fixture\n", encoding="utf-8")
    for index in range(1, count):
        (builder / f"docs/adr/{index}.{suffix}").write_text("# Fixture\n", encoding="utf-8")
    done = build_fixture(builder)
    assert (done.returncode == 0) == (count == 4096), done.stdout + done.stderr
    if count != 4096:
        if count == 0:
            assert "missing input" in done.stderr or "documentation count" in done.stderr
        else:
            assert "documentation count must be in 1..4096" in done.stderr
        assert not (builder / "build-path").exists()


def test_planted_empty_docs_with_index_check_boundary(builder: Path) -> None:
    """Count check itself rejects 0 files if docs/ were empty; index.md check guards home."""
    for existing in list((builder / "docs").rglob("*")):
        if existing.is_file():
            existing.unlink()
    done = build_fixture(builder)
    assert done.returncode != 0
    assert not (builder / "build-path").exists()


def test_planted_missing_home_output_refused(builder: Path) -> None:
    """A builder exiting zero without the expected artifact is still a failed build."""
    (builder / "no-index").touch()
    done = build_fixture(builder)
    assert done.returncode != 0
    assert "build produced no index.html" in done.stderr
    output = Path((builder / "build-path").read_text(encoding="utf-8"))
    assert not output.exists()


def test_planted_failed_build_with_a_home_page_refused(builder: Path) -> None:
    """A build that fails after it wrote the home page fails the wrapper too."""
    (builder / "fail").touch()
    done = build_fixture(builder)
    assert done.returncode == 3
    assert "PASS" not in done.stdout
    assert not Path((builder / "build-path").read_text(encoding="utf-8")).exists()


@pytest.mark.parametrize("arguments", [("--root",), ("--root", ""), ("--unknown", "x")])
def test_planted_invalid_arguments_refused(builder: Path, arguments: tuple[str, ...]) -> None:
    """Missing, empty and unknown options stop before the builder runs."""
    done = build_fixture(builder, *arguments)
    assert done.returncode != 0
    assert not (builder / "build-path").exists()


def test_site_check_names_a_page_without_policy_and_an_unknown_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both rules are part of the check that guards publishing."""
    (tmp_path / "index.html").write_text(f"{PAGE_HEAD}</head></html>", encoding="utf-8")
    (tmp_path / "s.css").write_text("a{}", encoding="utf-8")
    (tmp_path / "t.CSS").write_text("a{}", encoding="utf-8")
    assert site_check.main([str(tmp_path)]) == 1
    assert capsys.readouterr().err.splitlines()[:-1] == [
        "FAIL: no content security policy: index.html",
        "FAIL: unknown kind of file: t.CSS",
    ]
