# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""MkDocs hooks: forge URLs for destinations outside docs/, and no outside load on a page."""

from __future__ import annotations

import posixpath
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, Self, override
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from markdown import Markdown
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor
from markdown.util import AMP_SUBSTITUTE
from mkdocs.config.defaults import MkDocsConfig
from mkdocs.structure.pages import Page
from site_check import PAGE_START, POLICY_TAG

if TYPE_CHECKING:
    from collections.abc import Iterator

REPOSITORY = "https://github.com/plurano/horistes"
# The theme script asks the forge API for star counts wherever it finds this mark.
SOURCE_FACTS_MARK = ' data-md-component="source"'
# Steps of equal priority run in the order they were registered: Markdown first restores
# escaped characters, then this step runs, then MkDocs checks the links.
PRIORITY = 0
DESTINATIONS = {"a": "href", "img": "src"}


def _in_docs_target(target: str, url_path: str, source: Path, docs: Path, resolved: Path) -> str:
    """Keep clean intra-docs links untouched; normalize paths that bounced above docs/."""
    src_rel = source.relative_to(docs).as_posix()
    src_dir = posixpath.dirname(src_rel)
    joined = posixpath.join(src_dir, unquote(url_path))
    if not posixpath.normpath(joined).startswith(".."):
        return target
    rel = posixpath.relpath(resolved.relative_to(docs).as_posix(), src_dir or ".")
    if rel == ".":
        path = "./" if url_path.endswith("/") else "."
    else:
        path = quote(rel)
        if url_path.endswith("/") and not path.endswith("/"):
            path += "/"
    parsed = urlsplit(target)
    return urlunsplit(("", "", path, parsed.query, parsed.fragment))


def _destination(target: str, source: Path, root: Path, docs: Path) -> str:
    """Resolve relative targets against their source, then choose docs or forge URLs."""
    try:
        url = urlsplit(target)
        if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
            return target
        resolved = (source.parent / unquote(url.path)).resolve()
    except ValueError as err:
        raise ValueError(f"{source}: link target cannot be read: {target}: {err}") from err
    if resolved.is_relative_to(docs):
        return _in_docs_target(target, url.path, source, docs, resolved)
    if not resolved.is_relative_to(root):
        raise ValueError(f"{source}: link escapes the repository: {target}")
    if not resolved.exists():
        raise ValueError(f"{source}: link target does not exist: {target}")
    kind = "tree" if resolved.is_dir() else "blob"
    path = "/".join(resolved.relative_to(root).parts)
    suffix = urlunsplit(("", "", "", url.query, url.fragment))
    return f"{REPOSITORY}/{kind}/main/{quote(path)}{suffix}"


class _Element(Protocol):
    """The part of an element of the parsed page the rewriter uses."""

    tag: str

    def iter(self) -> Iterator[Self]:
        """Return this element and all below it."""

    def get(self, key: str, default: str) -> str:
        """Return the value of an attribute."""

    def set(self, key: str, value: str) -> None:
        """Replace the value of an attribute."""


class _SourceLinkRewriter(Treeprocessor):
    """Replace the destination of each parsed link and image that leaves docs/."""

    def __init__(self, md: Markdown, source: Path, root: Path, docs: Path) -> None:
        """Keep the page the destinations are relative to."""
        super().__init__(md)
        self.source = source
        self.root = root
        self.docs = docs

    def run(self, root: _Element) -> None:
        """Change real links only: code, comments and raw HTML are text to the parser."""
        for element in root.iter():
            attribute = DESTINATIONS.get(str(element.tag), "")
            target = element.get(attribute, "") if attribute else ""
            # Markdown writes an e-mail autolink with this mark in place of "&".
            if target and AMP_SUBSTITUTE not in target:
                changed = _destination(target, self.source, self.root, self.docs)
                element.set(attribute, changed)


class SourceLinks(Extension):
    """Markdown extension that carries the page now being built to the rewriter."""

    def __init__(self, source: Path, root: Path, docs: Path) -> None:
        """Keep the page and the two folders its links are resolved against."""
        super().__init__()
        self.source = source
        self.root = root
        self.docs = docs

    @override
    def extendMarkdown(self, md: Markdown) -> None:
        """Run the rewriter before the link check of MkDocs."""
        rewriter = _SourceLinkRewriter(md, self.source, self.root, self.docs)
        md.treeprocessors.register(rewriter, "source-links", PRIORITY)


def on_page_markdown(markdown: str, *, page: Page, config: MkDocsConfig, **_kwargs: object) -> str:
    """Point the link rewriter at this page; the Markdown text itself stays as it is."""
    root = Path(config.config_file_path).resolve().parent
    docs = Path(config.docs_dir).resolve()
    source = (docs / page.file.src_uri).resolve()
    if not source.is_relative_to(docs):
        raise ValueError(f"page source escapes docs_dir: {page.file.src_uri}")
    others = [item for item in config.markdown_extensions if not isinstance(item, SourceLinks)]
    config.markdown_extensions = [*others, SourceLinks(source, root, docs)]
    return markdown


def on_post_page(output: str, **_kwargs: object) -> str:
    """Open the page with the content policy and take out the mark that asks the forge API.

    The repository link itself stays.
    """
    if not output.startswith(PAGE_START):
        raise ValueError(f"a page of the theme does not open with {PAGE_START!r}")
    text = f"{PAGE_START}{POLICY_TAG}{output.removeprefix(PAGE_START)}"
    return text.replace(SOURCE_FACTS_MARK, "")


def on_post_template(output_content: str, *, template_name: str, **_kwargs: object) -> str:
    """Do the same for pages built from a theme template, such as 404.html, not for a sitemap."""
    return on_post_page(output_content) if template_name.endswith(".html") else output_content
