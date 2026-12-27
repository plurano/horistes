# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The check of the built site: links, outside hosts, page policy and limits."""

from __future__ import annotations

import re
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest
from conftest import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import docs_site
import site_check

SCRIPT = ROOT / "scripts/ci/mkdocs-build.sh"
PAGE_HEAD = '\n<!doctype html>\n<html lang="en" class="no-js">\n  <head>'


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


@pytest.fixture(scope="module")
def built_site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the real documentation site once in strict mode and return the output directory."""
    output = tmp_path_factory.mktemp("horistes-site") / "site"
    done = subprocess.run(
        ["bash", str(SCRIPT), "--site-dir", str(output), "--venv", sys.prefix],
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


OUTSIDE_SVG = {
    "image": "<image href='https://x.example/a.png'/>",
    "xlink": "<use xlink:href='//x.example/a.svg#a'/>",
    "link": "<a href='https://x.example/'><text>a</text></a>",
    "style-element": "<style>@import '//x.example/a.css';</style>",
    "style-cdata": "<style><![CDATA[@font-face{src:url(https://x.example/a.woff2)}]]></style>",
    "attribute": "<rect fill='url(https://x.example/a.svg#a)'/>",
    "script": "<script>fetch('https://x.example/a')</script>",
    "style-instruction": "<?xml-stylesheet href='https://x.example/a.css'?>",
    "xml-escape": "<image href='&#x68;ttps://x.example/a.png'/>",
    "css-escape": "<style>p{fill:url(\\68 ttps://x.example/a)}</style>",
    "other-namespace": "<g xmlns:a='https://x.example/a'/>",
    "namespace-as-address": "<image href='http://www.w3.org/2000/svg'/>",
    "comment": "<!-- https://x.example/ -->",
}


@pytest.mark.parametrize("part", OUTSIDE_SVG.values(), ids=OUTSIDE_SVG)
def test_an_outside_address_is_refused_in_any_part_of_an_svg_file(
    tmp_path: Path, part: str
) -> None:
    """A picture opened by its own address has no policy, so it may name no host at all."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.svg").write_text(
        f"<svg xmlns='http://www.w3.org/2000/svg'>{part}</svg>", encoding="utf-8"
    )
    found = outside_findings(tmp_path, "", "")
    assert found
    assert all(item.startswith("assets/a.svg: svg -> ") for item in found)


def test_an_svg_file_may_name_its_namespaces_and_its_own_parts(tmp_path: Path) -> None:
    """The two namespaces, a part of the same picture and a file of the site pass."""
    (tmp_path / "a.svg").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg"\n'
        "  xmlns:xlink='http://www.w3.org/1999/xlink'><style>p{fill:url(#a)}</style>"
        "<use xlink:href='#a'/><image href='../b.png'/><text>a / b</text></svg>",
        encoding="utf-8",
    )
    assert outside_findings(tmp_path, "", "") == []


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


def test_development_is_the_last_rendered_tab(built_site: Path) -> None:
    """The home page shows Development as its final top-level tab."""
    parser = _TabsParser()
    parser.feed((built_site / "index.html").read_text(encoding="utf-8"))
    assert parser.tabs[-1] == "Development"


def test_site_limit_leaves_room_above_the_source_limit() -> None:
    """The largest set of sources the wrapper takes must fit the check of the finished site."""
    script = SCRIPT.read_text(encoding="utf-8")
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
