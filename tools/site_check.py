#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check a built documentation site before it is published.

The check guards against mistakes: a theme update, a copied badge or a font link that makes
the reader's browser ask another host. It is no barrier against an author who hides an
address on purpose; the review of docs/ is.

Each page must open with the exact start the theme writes, followed by one content security
policy. With it the browser refuses styles, scripts, fonts, pictures, media, frames and
script requests of another host. The policy does not cover a prerendered page, a redirect,
an early connection, or what a worker script of the site itself asks for.

The search for outside addresses finds the usual forms of HTML and CSS, not every one, so
that a blocked font or picture shows up in the build and not as a gap on the page. An
address in a link, in the canonical address of a page or in an SVG namespace loads nothing
and is allowed.

A picture file is judged more strictly. Opened by its own address it is a document without
the policy, so an SVG file may name no outside address at all, not even in a link or a
comment; only the namespaces are allowed.

No page may hold the mark that makes the theme ask the forge API, and every local link, file
and heading the pages name, and every url() and @import of the styles, must be in the site.

    site_check.py SITE_DIR

Exit codes: 0 pass, 1 finding, 3 unreadable, empty or oversized site.
"""

from __future__ import annotations

import html
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import override
from urllib.parse import SplitResult, unquote, urlsplit

# The path the site is served under; a link that starts with it stays inside the site.
SITE_PREFIX = "/horistes/"
# What a page may load: files of its own host, its own inline scripts and styles, and
# pictures embedded in a style. The browser refuses every other kind of load a policy covers.
POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "worker-src 'self'",
        "manifest-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
    )
)
POLICY_TAG = f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
# The exact text the theme writes. Nothing may stand before the policy, and a pattern would
# have to know which characters end the head early in a browser.
PAGE_START = '\n<!doctype html>\n<html lang="en" class="no-js">\n  <head>'
# Every kind of file the site holds. A page or stylesheet under another name would be missed.
SITE_SUFFIXES = frozenset(
    {".css", ".gz", ".html", ".js", ".json", ".map", ".png", ".svg", ".txt", ".woff2", ".xml"}
)
# The theme script asks the forge API for star counts wherever it finds this mark.
FORGE_FACTS_MARK = 'data-md-component="source"'
MAX_SHOWN = 50
# The build wrapper takes at most 4096 source files, and each gives one file of the site at
# most. The rest is room for the files of the theme and the pages MkDocs adds.
MAX_SITE_FILES = 8192
# An address that names a host, after _plain() took out what a browser ignores.
OUTSIDE = re.compile(r"\b(?:https?|wss?|ftps?):|(?<![\w:/.])//+[^\s/]", re.IGNORECASE)
NAMESPACES = frozenset({"http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink"})
SVG_NAMESPACE = re.compile(
    r"\sxmlns(?::\w+)?\s*=\s*([\"'])(?:" + "|".join(map(re.escape, sorted(NAMESPACES))) + r")\1"
)
LINK_SCHEMES = frozenset({"", "http", "https", "mailto"})
# These put another document or another base address into the page; the site needs none.
REFUSED_TAGS = frozenset({"base", "embed", "fencedframe", "frame", "iframe", "object", "portal"})
SET_ATTRIBUTES = frozenset({"srcset", "imagesrcset"})
URL_ATTRIBUTES = frozenset(
    {"action", "background", "data", "formaction", "href", "manifest", "poster", "src"}
    | {"xlink:href"}
)
CSS_ESCAPE = re.compile(r"\\(?:([0-9a-f]{1,6})\s?|(.))", re.IGNORECASE | re.DOTALL)
# Read from left to right, so a comment mark inside a string or an address hides nothing.
CSS_DOUBLE = r'"%s(?:[^"\\\n]|\\.)*"'
CSS_SINGLE = r"'%s(?:[^'\\\n]|\\.)*'"
CSS_PICTURE = rf"url\(\s*(?:{CSS_DOUBLE % 'data:image/'}|{CSS_SINGLE % 'data:image/'})\s*\)"
CSS_TOKEN = re.compile(
    rf"(?P<drop>/\*.*?(?:\*/|\Z)|{CSS_PICTURE})"
    rf"|{CSS_DOUBLE % ''}|{CSS_SINGLE % ''}|\\.|url\(\s*[^\"'\s)](?:[^)\\]|\\.)*(?:\)|\Z)",
    re.DOTALL | re.IGNORECASE,
)
# What active_css() leaves escaped, because plain it would end an address or start a new one.
CSS_MARKS = frozenset("\"'()\\@ \t\n\r\f")
# Only one branch fits each escape: with two, an open address takes exponential time.
CSS_LEFT = r"\\(?:[acd] |(?![acd] ).)"
CSS_IN_DOUBLE = rf'"((?:[^"\\]|{CSS_LEFT})*)"'
CSS_IN_SINGLE = rf"'((?:[^'\\]|{CSS_LEFT})*)'"
CSS_URL = re.compile(
    rf"url\(\s*(?:{CSS_IN_SINGLE}|{CSS_IN_DOUBLE}|((?:[^()'\"\s\\]|{CSS_LEFT})+))\s*\)",
    re.IGNORECASE | re.DOTALL,
)
CSS_IMPORT = re.compile(
    rf"@import\s+(?:{CSS_IN_SINGLE}|{CSS_IN_DOUBLE})", re.IGNORECASE | re.DOTALL
)
# One address of a srcset: a comma inside it belongs to it, one at its end closes the entry,
# and what else follows up to the next comma outside brackets is its size.
SET_SPACE = r" \t\n\r\f"
SET_ENTRY = re.compile(
    rf"[{SET_SPACE},]*+([^{SET_SPACE}]*+)(?:(?<=,)|[^,(]*+(?:\([^)]*+\)?+[^,(]*+)*+)"
)


def _plain(text: str) -> str:
    """Drop tabs and line ends and turn backslashes round, as a browser does in an address."""
    return re.sub(r"[\t\r\n]", "", text).replace("\\", "/")


def _unescaped(match: re.Match[str]) -> str:
    """Return the character one CSS escape stands for."""
    if not match[1]:
        return "" if match[2] == "\n" else match[2]
    code = int(match[1], 16)
    return chr(code) if 0 < code <= sys.maxunicode else "\ufffd"


def _settled(match: re.Match[str]) -> str:
    """Resolve one CSS escape, but keep a character escaped that would change what is read."""
    char = _unescaped(match)
    if char not in CSS_MARKS:
        return char
    return f"\\{ord(char):x} " if char in "\n\r\f" else f"\\{char}"


def active_css(css_text: str) -> str:
    """Return CSS without comments and embedded pictures, with the escapes of names resolved.

    A picture in a data: address may name hosts, but a browser loads nothing for it. An
    escaped quote, bracket or space stays escaped: it is part of an address and ends none.
    """
    kept = CSS_TOKEN.sub(lambda match: " " if match["drop"] else match[0], css_text)
    return CSS_ESCAPE.sub(_settled, kept)


def css_urls(css_text: str) -> list[str]:
    """Extract every url(...) and @import target from CSS that active_css() returned."""
    return [
        CSS_ESCAPE.sub(_unescaped, target)
        for pattern in (CSS_URL, CSS_IMPORT)
        for match in pattern.finditer(css_text)
        for target in match.groups()
        if target
    ]


def css_outside(css_text: str) -> list[str]:
    """Return each place where active CSS names another host, in any function or string."""
    text = _plain(CSS_ESCAPE.sub(_unescaped, css_text))
    return [text[match.start() : match.end() + 60] for match in OUTSIDE.finditer(text)]


def svg_outside(svg_text: str) -> list[str]:
    """Return each place where an SVG file names another host, in any part of it.

    The text is read once with its XML escapes resolved and once with those of CSS on top.
    """
    text = html.unescape(SVG_NAMESPACE.sub(" ", svg_text))
    plain = _plain(text)
    hits = [plain[match.start() :][:60] for match in OUTSIDE.finditer(plain)]
    return hits or css_outside(text)


def srcset_urls(value: str) -> list[str]:
    """Return the addresses of a srcset, split where a browser splits them."""
    return [url for match in SET_ENTRY.finditer(value) if (url := match[1].rstrip(","))]


def own_address(target: str) -> SplitResult | None:
    """Return a target that stays on the site split into its parts, or None for any other.

    The site is served over https, so a browser reads "https:page/" like "page/". The same
    form with another scheme names a host.
    """
    plain = _plain(target)
    url = urlsplit(plain)
    if url.scheme == "https":
        plain, url = plain.split(":", 1)[1], url._replace(scheme="")
    return None if url.scheme or plain.startswith("//") else url


class PageParser(HTMLParser):
    """Collect the addresses, ids, styles and refused parts of one page."""

    def __init__(self) -> None:
        """Start with an empty page."""
        super().__init__()
        self.urls: list[tuple[str, str]] = []
        self.ids: set[str] = set()
        self.styles: list[str] = []
        self.outside: list[str] = []
        self._raw = ""
        self._text: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Judge every attribute; of a repeated one, a browser uses the first."""
        first: dict[str, str] = {}
        for key, value in attrs:
            first.setdefault(key, value or "")
        if first.get("id"):
            self.ids.add(first["id"])
        refresh = tag == "meta" and first.get("http-equiv", "").strip().lower() == "refresh"
        if tag in REFUSED_TAGS or refresh or "srcdoc" in first:
            self.outside.append(f"<{tag}> can load another page")
        for key, value in first.items():
            self._attribute(tag, key, value, first.get("rel", "").strip().lower())
        if tag in ("script", "style"):
            self._raw, self._text = tag, []

    def _attribute(self, tag: str, key: str, value: str, rel: str) -> None:
        """Keep the addresses of one attribute and refuse an outside one that is no link."""
        if key == "style":
            self.styles.append(active_css(value))
            return
        if key in SET_ATTRIBUTES:
            parts = srcset_urls(value)
        else:
            parts = [value.strip()] if key in URL_ATTRIBUTES else []
        self.urls.extend((f"{tag}[{key}]", part) for part in parts)
        if key.split(":")[0] == "xmlns" and value in NAMESPACES:
            return
        link = key == "href" and (tag in ("a", "area") or (tag == "link" and rel == "canonical"))
        if link:
            refused = urlsplit(_plain(value).strip()).scheme not in LINK_SCHEMES
        else:
            refused = bool(OUTSIDE.search(_plain(value))) or any(
                urlsplit(_plain(part)).scheme for part in parts
            )
        if refused:
            self.outside.append(f"{tag}[{key}] -> {value}")

    @override
    def handle_data(self, data: str) -> None:
        """Buffer the text of a script or style element."""
        if self._raw:
            self._text.append(data)

    @override
    def handle_endtag(self, tag: str) -> None:
        """Judge the text of a script or style element where it closes."""
        if tag == self._raw:
            self._finish_raw()

    @override
    def close(self) -> None:
        """Judge the text of an element the page never closes, too."""
        super().close()
        self._finish_raw()

    def _finish_raw(self) -> None:
        """Keep the style text, and refuse a script text that names another host."""
        text = "".join(self._text)
        if self._raw == "style":
            self.styles.append(active_css(text))
        elif self._raw and (match := OUTSIDE.search(_plain(text))):
            self.outside.append(f"script text -> {_plain(text)[match.start() :][:60]}")
        self._raw, self._text = "", []


def _site_files(site_dir: Path, pattern: str) -> list[Path]:
    """Return the files of one kind, at least one and at most MAX_SITE_FILES."""
    files = sorted(path for path in site_dir.rglob(pattern) if path.is_file())
    if not files or len(files) > MAX_SITE_FILES:
        raise ValueError(f"expected 1 to {MAX_SITE_FILES} {pattern} files under {site_dir}")
    return files


def read_pages(site_dir: Path) -> dict[Path, PageParser]:
    """Parse every page of the site."""
    pages: dict[Path, PageParser] = {}
    for path in _site_files(site_dir, "*.html"):
        pages[path] = PageParser()
        pages[path].feed(path.read_text(encoding="utf-8"))
        pages[path].close()
    return pages


def read_sheets(site_dir: Path) -> dict[Path, str]:
    """Return the active CSS of every stylesheet of the site."""
    return {
        path: active_css(path.read_text(encoding="utf-8"))
        for path in _site_files(site_dir, "*.css")
    }


def local_file(site_dir: Path, source: Path, path: str) -> Path | None:
    """Return the file of the site a local address names, or None; never one beside the site."""
    if not path:
        return source
    if path.startswith("/"):
        if not path.startswith(SITE_PREFIX):
            return None
        joined = f"{site_dir}/{unquote(path.removeprefix(SITE_PREFIX))}"
    else:
        joined = f"{source.parent}/{unquote(path)}"
    found = Path(os.path.normpath(joined))
    if not found.is_relative_to(site_dir):
        return None
    if found.is_dir():
        found /= "index.html"
    elif path.endswith("/"):
        return None
    return found if found.is_file() else None


def pages_without_policy(site_dir: Path) -> list[str]:
    """Return every page that does not open with the policy, before anything else it holds."""
    bare: list[str] = []
    for path in _site_files(site_dir, "*.html"):
        text = path.read_text(encoding="utf-8")
        if not text.startswith(PAGE_START + POLICY_TAG):
            bare.append(path.relative_to(site_dir).as_posix())
    return bare


def unknown_files(site_dir: Path) -> list[str]:
    """Return every file of a kind this check does not know."""
    files = _site_files(site_dir, "*")
    return [
        path.relative_to(site_dir).as_posix() for path in files if path.suffix not in SITE_SUFFIXES
    ]


def outside_host_findings(site_dir: Path) -> list[str]:
    """Return the outside addresses found in the usual forms of HTML, CSS and SVG."""
    found: list[str] = []
    for path, page in read_pages(site_dir).items():
        name = path.relative_to(site_dir).as_posix()
        found.extend(f"{name}: {item}" for item in page.outside)
        found.extend(f"{name}: style -> {hit}" for css in page.styles for hit in css_outside(css))
    for path, css in read_sheets(site_dir).items():
        name = path.relative_to(site_dir).as_posix()
        found.extend(f"{name}: css -> {hit}" for hit in css_outside(css))
    for path in _site_files(site_dir, "*"):
        if path.suffix == ".svg":
            name = path.relative_to(site_dir).as_posix()
            hits = svg_outside(path.read_text(encoding="utf-8"))
            found.extend(f"{name}: svg -> {hit}" for hit in hits)
    return found


def dead_local_links(site_dir: Path) -> list[str]:
    """Return every local address of the pages whose file or heading is not in the site."""
    pages = read_pages(site_dir)
    dead: list[str] = []
    for path, page in pages.items():
        for _, target in page.urls:
            url = own_address(target)
            if url is None:
                continue
            found = local_file(site_dir, path, url.path)
            anchor = unquote(url.fragment)
            if found is None or (anchor and found in pages and anchor not in pages[found].ids):
                dead.append(f"{path.relative_to(site_dir)}: {target}")
    return dead


def missing_css_files(site_dir: Path) -> list[str]:
    """Return every local file a stylesheet or an inline style names that is not in the site."""
    styles = [(path, css) for path, css in read_sheets(site_dir).items()]
    styles += [(path, css) for path, page in read_pages(site_dir).items() for css in page.styles]
    missing: list[str] = []
    for path, css in styles:
        for target in css_urls(css):
            url = own_address(target)
            if url is None:
                continue
            if local_file(site_dir, path, url.path) is None:
                missing.append(f"{path.relative_to(site_dir)}: {target}")
    return missing


def forge_fact_pages(site_dir: Path) -> list[str]:
    """Return every page that still holds the mark which makes the theme call the forge API."""
    return [
        f"{page.relative_to(site_dir)}: {FORGE_FACTS_MARK}"
        for page in _site_files(site_dir, "*.html")
        if FORGE_FACTS_MARK in page.read_text(encoding="utf-8")
    ]


def findings(site_dir: Path) -> list[str]:
    """Run every check on one built site."""
    return [
        *(f"no content security policy: {item}" for item in pages_without_policy(site_dir)),
        *(f"unknown kind of file: {item}" for item in unknown_files(site_dir)),
        *(f"loads another host: {item}" for item in outside_host_findings(site_dir)),
        *(f"asks the forge API: {item}" for item in forge_fact_pages(site_dir)),
        *(f"dead local link: {item}" for item in dead_local_links(site_dir)),
        *(f"missing style file: {item}" for item in missing_css_files(site_dir)),
    ]


def main(arguments: list[str]) -> int:
    """Check the site named on the command line and print what is wrong with it."""
    if len(arguments) != 1:
        sys.stderr.write("usage: site_check.py SITE_DIR\n")
        return 3
    try:
        found = findings(Path(arguments[0]).resolve())
    except (OSError, ValueError) as error:
        sys.stderr.write(f"FAIL: site check: {error}\n")
        return 3
    for item in found[:MAX_SHOWN]:
        sys.stderr.write(f"FAIL: {item}\n")
    if found:
        sys.stderr.write(f"FAIL: {len(found)} findings in the built site\n")
        return 1
    sys.stdout.write("PASS: every page carries the policy, and no dead local link was found.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
