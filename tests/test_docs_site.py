# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Documentation site hook, strict build, outside-host scan and navigation invariants."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest
import yaml
from conftest import ROOT
from markdown import Markdown

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
import docs_site
import examples
import links
from mkdocs.config import load_config
from mkdocs.config.defaults import MkDocsConfig
from mkdocs.plugins import PluginCollection
from mkdocs.structure.files import File

MAX_NAV_ITEMS = 512
MAX_SITE_FILES = 4096
MAX_ASSETS_PER_FILE = 4096
LINK_RELS = frozenset(
    {"stylesheet", "preload", "icon", "shortcut", "preconnect", "dns-prefetch", "modulepreload"}
)
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_URL = re.compile(r"""url\(\s*(?:'([^']*)'|"([^"]*)"|([^)'"\s]+))\s*\)""", re.IGNORECASE)
CSS_IMPORT = re.compile(r"""@import\s+(?:'([^']+)'|"([^"]+)")""", re.IGNORECASE)
HERO_COMMAND_BLOCK = re.compile(
    r'<div\s+class="vx-hero__command"[^>]*>(?P<body>.*?)</div>',
    re.DOTALL,
)
HTML_ATTR_TARGET = re.compile(r"""\b(?:src|href)\s*=\s*(['"])(?P<target>.*?)\1""")


def is_outside_url(raw: str) -> bool:
    """Return True when a URL targets another host or a non-local scheme."""
    cleaned = raw.strip()
    if not cleaned or cleaned.startswith("#"):
        return False
    parsed = urlsplit(cleaned)
    if parsed.netloc:
        return True
    return parsed.scheme not in ("", "data")


def _pattern_targets(pattern: re.Pattern[str], text: str, kind: str) -> list[str]:
    """Collect up to MAX_ASSETS_PER_FILE non-empty group matches for one CSS pattern."""
    matches = list(pattern.finditer(text))
    if len(matches) > MAX_ASSETS_PER_FILE:
        raise ValueError(f"CSS exceeds {MAX_ASSETS_PER_FILE} {kind} references")
    found: list[str] = []
    for match in matches[:MAX_ASSETS_PER_FILE]:
        target = next((group for group in match.groups() if group), "")
        if target:
            found.append(target)
    return found


def css_urls(css_text: str) -> list[str]:
    """Extract every active url(...) and @import target from CSS source."""
    stripped = CSS_COMMENT.sub("", css_text)
    return _pattern_targets(CSS_URL, stripped, "url()") + _pattern_targets(
        CSS_IMPORT, stripped, "@import"
    )


class _AssetParser(HTMLParser):
    """Collect asset URLs from script, link, img, inline styles and style elements."""

    def __init__(self) -> None:
        """Initialise empty URL collection and style-element state."""
        super().__init__()
        self.urls: list[tuple[str, str]] = []
        self._in_style = False
        self._style_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Inspect tag attributes for external scripts, stylesheets, icons and images."""
        attr_map = {key.lower(): (val or "") for key, val in attrs[:64]}
        style_val = attr_map.get("style", "")
        if style_val:
            for target in css_urls(style_val)[:MAX_ASSETS_PER_FILE]:
                self.urls.append((f"{tag}[style]", target))
        if tag == "style":
            self._in_style = True
            self._style_chunks = []
        elif tag in ("script", "img"):
            self._collect_direct(tag, attr_map)
        elif tag == "link":
            rels = set(attr_map.get("rel", "").lower().split())
            if rels & LINK_RELS:
                self._collect_direct("link", attr_map)

    def _collect_direct(self, tag: str, attr_map: dict[str, str]) -> None:
        """Record src, href and srcset targets on an asset element."""
        for key in ("src", "href"):
            if attr_map.get(key):
                self.urls.append((f"{tag}[{key}]", attr_map[key]))
        srcset = attr_map.get("srcset", "")
        for item in srcset.split(",")[:32]:
            candidate = item.strip().split(" ", 1)[0]
            if candidate:
                self.urls.append((f"{tag}[srcset]", candidate))

    def handle_data(self, data: str) -> None:
        """Buffer CSS text inside <style> blocks."""
        if self._in_style:
            self._style_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Scan buffered <style> CSS when the element closes."""
        if tag == "style" and self._in_style:
            self._in_style = False
            for target in css_urls("".join(self._style_chunks))[:MAX_ASSETS_PER_FILE]:
                self.urls.append(("style", target))


class _LinkParser(HTMLParser):
    """Collect the destination of every link and image, and every id a link can name."""

    def __init__(self) -> None:
        """Start with no destination and no id."""
        super().__init__()
        self.targets: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Read the href of a link, the src of an image and the id of any element."""
        attr_map = {key: (val or "") for key, val in attrs[:64]}
        if attr_map.get("id"):
            self.ids.add(attr_map["id"])
        key = {"a": "href", "img": "src"}.get(tag, "")
        if key in attr_map:
            self.targets.append(attr_map[key])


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


def outside_host_findings(site_dir: Path) -> list[str]:
    """Scan all built HTML and CSS files under site_dir and report any outside asset URLs."""
    html_files = sorted(site_dir.rglob("*.html"))
    css_files = sorted(site_dir.rglob("*.css"))
    if not html_files or not css_files:
        raise ValueError(f"expected built HTML and CSS files under {site_dir}")
    if len(html_files) + len(css_files) > MAX_SITE_FILES:
        raise ValueError(f"site exceeds {MAX_SITE_FILES} HTML/CSS files")
    findings: list[str] = []
    for html_path in html_files[:MAX_SITE_FILES]:
        parser = _AssetParser()
        parser.feed(html_path.read_text(encoding="utf-8"))
        rel = html_path.relative_to(site_dir).as_posix()
        for locus, target in parser.urls[:MAX_ASSETS_PER_FILE]:
            if is_outside_url(target):
                findings.append(f"{rel}: {locus} -> {target}")
    for css_path in css_files[:MAX_SITE_FILES]:
        rel = css_path.relative_to(site_dir).as_posix()
        for target in css_urls(css_path.read_text(encoding="utf-8"))[:MAX_ASSETS_PER_FILE]:
            if is_outside_url(target):
                findings.append(f"{rel}: css -> {target}")
    return findings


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
    if len(md_files) > MAX_SITE_FILES:
        raise ValueError(f"docs_dir exceeds {MAX_SITE_FILES} Markdown files")
    missing: list[str] = []
    for path in md_files[:MAX_SITE_FILES]:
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
    for line in links.unfenced_lines(text)[:MAX_SITE_FILES]:
        masked = links.without_code_spans(line)
        for match in list(HTML_ATTR_TARGET.finditer(masked))[:MAX_ASSETS_PER_FILE]:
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
    parser = _LinkParser()
    parser.feed(html)
    return parser.targets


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


def test_planted_escaping_page_source_refused(site: MkDocsConfig) -> None:
    """A page src_uri that escapes docs_dir is refused before reading links."""
    with pytest.raises(ValueError, match="page source escapes docs_dir"):
        render("# Bad\n", site, "../README.md")


def dead_local_links(site_dir: Path) -> list[str]:
    """Return every link and image of the built pages whose local target or anchor is missing."""
    pages: dict[Path, _LinkParser] = {}
    files = sorted(site_dir.rglob("*.html"))
    if not files or len(files) > MAX_SITE_FILES:
        raise ValueError(f"expected 1 to {MAX_SITE_FILES} pages under {site_dir}")
    for path in files[:MAX_SITE_FILES]:
        pages[path] = _LinkParser()
        pages[path].feed(path.read_text(encoding="utf-8"))
    dead: list[str] = []
    for path, parser in pages.items():
        for target in parser.targets:
            url = urlsplit(target)
            if url.scheme or url.netloc:
                continue
            base = url.path.removeprefix("/horistes/") if url.path.startswith("/") else ""
            found = (
                (site_dir / base) if base or url.path == "/horistes/" else path.parent / url.path
            )
            found = path if not url.path else Path(os.path.normpath(unquote(str(found))))
            if found.is_dir():
                found /= "index.html"
            anchor = unquote(url.fragment)
            known = pages[found].ids if found in pages else set()
            if not found.is_file() or (anchor and found in pages and anchor not in known):
                dead.append(f"{path.relative_to(site_dir)}: {target}")
    return dead


def missing_css_files(site_dir: Path) -> list[str]:
    """Return every local file a stylesheet of the built site names that is not there."""
    sheets = sorted(site_dir.rglob("*.css"))
    if not sheets or len(sheets) > MAX_SITE_FILES:
        raise ValueError(f"expected 1 to {MAX_SITE_FILES} stylesheets under {site_dir}")
    missing: list[str] = []
    for sheet in sheets[:MAX_SITE_FILES]:
        for target in css_urls(sheet.read_text(encoding="utf-8")):
            url = urlsplit(target)
            if url.scheme or url.netloc or not url.path:
                continue
            if not (sheet.parent / unquote(url.path)).is_file():
                missing.append(f"{sheet.relative_to(site_dir)}: {target}")
    return missing


@pytest.fixture(scope="module")
def built_site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the real documentation site once in strict mode and return the output directory."""
    output = tmp_path_factory.mktemp("horistes-site") / "site"
    done = subprocess.run(
        ["bash", str(ROOT / "scripts/ci/mkdocs-build.sh"), "--site-dir", str(output)],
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
    assert dead_local_links(built_site) == []


@pytest.mark.parametrize(
    ("planted", "dead"),
    [
        ('<a href="../Makefile">raw</a>', ["index.html: ../Makefile"]),
        ('<img src="missing.svg">', ["index.html: missing.svg"]),
        ('<a href="page/#gone">anchor</a>', ["index.html: page/#gone"]),
        ('<a href="page/#here">anchor</a><a href="/horistes/page/">p</a><a href="#top">t</a>', []),
    ],
)
def test_planted_dead_local_link_detected(tmp_path: Path, planted: str, dead: list[str]) -> None:
    """The link check names a missing file and a missing heading, and passes real ones."""
    (tmp_path / "page").mkdir()
    (tmp_path / "page/index.html").write_text('<h2 id="here">Here</h2>', encoding="utf-8")
    (tmp_path / "index.html").write_text(f'<p id="top">{planted}</p>', encoding="utf-8")
    assert dead_local_links(tmp_path) == dead


def test_every_local_file_of_the_built_stylesheets_exists(built_site: Path) -> None:
    """Each font and picture a stylesheet loads is part of the site."""
    assert missing_css_files(built_site) == []


def test_planted_missing_font_detected(tmp_path: Path) -> None:
    """The stylesheet check names a missing font and passes a real one, data and other hosts."""
    (tmp_path / "css").mkdir()
    (tmp_path / "here.woff2").touch()
    (tmp_path / "css/site.css").write_text(
        "a{src:url(../here.woff2)}b{src:url('../gone.woff2')}"
        "c{mask:url(data:image/svg+xml,x)}d{src:url(https://example.org/x.woff2)}",
        encoding="utf-8",
    )
    assert missing_css_files(tmp_path) == ["css/site.css: ../gone.woff2"]


def test_pages_workflow_publishes_only_the_default_branch() -> None:
    """A run started by hand on another branch neither uploads nor deploys the site."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    guard = "github.ref == 'refs/heads/main'"
    uploads = [
        step
        for step in workflow["jobs"]["build"]["steps"]
        if step.get("uses", "").startswith("actions/upload-pages-artifact@")
    ]
    assert [step.get("if") for step in uploads] == [guard]
    assert workflow["jobs"]["deploy"].get("if") == guard


def test_pages_workflow_starts_from_main_and_uploads_only_the_built_site() -> None:
    """No pull request starts it, and the uploaded folder is the one the build step filled."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as true.
    assert workflow[True] == {"push": {"branches": ["main"]}, "workflow_dispatch": None}
    steps = workflow["jobs"]["build"]["steps"]
    builds = [step["run"] for step in steps if "mkdocs-build.sh" in step.get("run", "")]
    assert builds == ["bash scripts/ci/mkdocs-build.sh --site-dir site"]
    uploads = [
        step["with"]
        for step in steps
        if step.get("uses", "").startswith("actions/upload-pages-artifact@")
    ]
    assert uploads == [{"path": "site"}]


def test_no_built_page_asks_the_forge_for_repository_facts(built_site: Path) -> None:
    """Every page links the repository without the mark that makes the theme call the forge API."""
    pages = sorted(built_site.rglob("*.html"))
    assert built_site / "404.html" in pages
    assert 0 < len(pages) <= MAX_SITE_FILES
    for page in pages[:MAX_SITE_FILES]:
        text = page.read_text(encoding="utf-8")
        assert 'class="md-source"' in text, page
        assert 'data-md-component="source"' not in text, page


def test_no_built_page_or_css_loads_another_host(built_site: Path) -> None:
    """No built HTML page or CSS stylesheet loads fonts, scripts, styles or images externally."""
    assert outside_host_findings(built_site) == []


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
    findings = outside_host_findings(tmp_path)
    assert findings
    assert any(expected_part in item for item in findings), findings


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
    binary = root / ".venv/bin"
    binary.mkdir(parents=True)
    python = binary / "python"
    python.write_text("#!/bin/sh\nprintf '0+fixture\\n'\n", encoding="utf-8")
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
    """An explicit output directory survives the wrapper for artifact upload."""
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (builder / "site/index.html").is_file()


@pytest.mark.parametrize("name", ["mkdocs.yml", "docs/index.md", "tools/docs_site.py", "docs"])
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


@pytest.mark.parametrize("nested", [False, True])
def test_planted_symlink_output_refused(builder: Path, nested: bool) -> None:
    """Neither an output symlink nor a symlink ancestor may redirect build writes."""
    destination = builder / "output"
    destination.mkdir()
    (destination / "sentinel").write_text("keep", encoding="utf-8")
    alias = builder / "alias"
    alias.symlink_to(destination, target_is_directory=True)
    output = alias / "nested" if nested else alias
    done = build_fixture(builder, "--site-dir", str(output))
    assert done.returncode != 0
    assert "symlink" in done.stderr
    assert (destination / "sentinel").read_text(encoding="utf-8") == "keep"
    assert not (builder / "build-path").exists()


def test_planted_nested_symlink_output_refused(builder: Path) -> None:
    """A pre-existing output tree may not contain symlinks either."""
    output = builder / "output"
    output.mkdir()
    (output / "alias").symlink_to(builder / "Makefile")
    done = build_fixture(builder, "--site-dir", str(output))
    assert done.returncode != 0
    assert "symlink output refused" in done.stderr


@pytest.mark.parametrize("count", [0, 8192, 8193])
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
    assert (done.returncode == 0) == (count == 8192), done.stdout + done.stderr
    if count != 8192:
        if count == 0:
            assert "missing input" in done.stderr or "documentation count" in done.stderr
        else:
            assert "documentation count must be in 1..8192" in done.stderr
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
