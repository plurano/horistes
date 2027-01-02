# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Release notes judged against a stand-in forge before they are published (record 0159)."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
import release_links

PAGE_OPENS = release_links.page_opens
WEB = "https://github.com"
FILES = {
    "main:docs/a.png": "Blob",
    "topic/x:docs/a.png": "Blob",
    "main:docs/a(1).png": "Blob",
    "main:docs/a,b.png": "Blob",
    "refs/heads/main:docs/a.png": "Blob",
    "refs/heads/1/2/3/4/5:a.png": "Blob",
    "refs/heads/1/2/3/4/5/6:a.png": "Blob",
    "refs/tags/v1.0.0:docs/a.png": "Blob",
    "refs/heads/topic/x:": "Tree",
    "1/2/3/4/5:a.png": "Blob",
    "1/2/3/4/5/6:a.png": "Blob",
    "main:docs": "Tree",
    "topic/x:": "Tree",
    "HEAD:docs/new.md": "Blob",
    "HEAD:docs": "Tree",
    "HEAD:": "Tree",
    # What git finds under short names, though a page of the forge does not serve it.
    "heads/main:docs/a.png": "Blob",
    "heads/main:": "Tree",
    "tags/v1.0.0:docs/a.png": "Blob",
    "pull/1/head:docs/a.png": "Blob",
    "refs/pull/1/head:docs/a.png": "Blob",
    "refs/heads/pull/own:docs/a.png": "Blob",
    "main:docs:a.png": "Blob",
    "blob/x:a.png": "Blob",
    # What git finds under the name of a reference or commit alone.
    "main": "Commit",
    "topic/x": "Commit",
    "refs/heads/main": "Commit",
    "3d3c42e5aac5ba805825da76410c181273ba90b1": "Commit",
    "3d3c42e": "Commit",
    "signed": "Tag",
    "main^{tree}": "Tree",
    "::fix": "Blob",
    ":/fix:": "Tree",
}


def link(address: str) -> str:
    """A link as the forge renders it."""
    return f'<a href="{address}">text</a>'


def image(address: str) -> str:
    """A picture as the forge renders it: shown, and linked to itself."""
    return f'{link(address)}<img src="{address}" style="max-width: 100%;">'


RAW = "https://raw.githubusercontent.com"
GOOD = (
    f"<h2>{link(f'{WEB}/fleet/app/compare/v1.0.0...v1.1.0')} (2026-12-31)</h2>"
    f"<ul><li>a fix ({link(f'{WEB}/fleet/app/issues/4')})</li></ul>"
    f"{image(f'{WEB}/fleet/app/blob/main/docs/a.png?raw=true')}"
)


def pull(rendered: object, state: str = "MERGED", number: int = 7, **fields: object) -> dict:
    """One release pull request as GraphQL answers it."""
    node = {"number": number, "state": state, "bodyHTML": rendered, "baseRefName": "main"}
    return node | fields


class Stub(ThreadingHTTPServer):
    """What the forge knows, and the requests it got."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.pulls: list[dict] = []
        self.more = False
        self.broken: set[str] = set()
        self.dropped: set[str] = set()
        self.answers: dict[str, object] = {}
        self.pages: dict[str, tuple[int, str]] = {}
        self.slow: set[str] = set()
        self.tokens: list[str | None] = []
        self.seen: list[str] = []
        self.repos = {"fleet/app": "fleet/app", "old/app": "fleet/app"}
        self.tags = {"fleet/app": {"v1.0.0", "app/v1.0.0"}}

    def get(self, path: str) -> tuple[int, object]:
        owner, name, *rest = path.removeprefix("/repos/").split("/", 2)
        present = self.repos.get(f"{owner}/{name}".lower())
        if path in self.broken:
            return 500, {}
        if present is None:
            return 404, {}
        if not rest:
            return 200, {"full_name": present, "default_branch": "main"}
        tag = rest[0].removeprefix("git/ref/tags/")
        if tag not in self.tags.get(present, set()):
            return 404, {}
        return 200, {"ref": f"refs/tags/{tag}"}

    def graphql(self, request: dict) -> object:
        if "graphql" in self.broken:
            page = {"pageInfo": {"hasNextPage": False}, "nodes": []}
            partial = {"repository": {"pullRequests": page}}
            return {"data": partial, "errors": [{"type": "FORBIDDEN"}]}
        if "expression" in request["variables"]:
            if "whole file" in self.answers:
                return self.answers["whole file"]
            if "file" in self.answers:
                return {"data": {"repository": {"object": self.answers["file"]}}}
            found = FILES.get(request["variables"]["expression"])
            return {"data": {"repository": {"object": found and {"__typename": found}}}}
        if "pulls" in self.answers:
            return self.answers["pulls"]
        assert "bodyHTML" in request["query"]
        page = {"pageInfo": {"hasNextPage": self.more}, "nodes": self.pulls}
        return {"data": {"repository": {"pullRequests": page}}}


class Handler(BaseHTTPRequestHandler):
    server: Stub

    def log_message(self, *args: object) -> None:
        del args

    def reply(self, code: int, body: object) -> None:
        data = b"" if body == "" else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self.server.seen.append(self.path)
        if self.path in self.server.pages:
            self.server.tokens.append(self.headers.get("Authorization"))
            code, detail = self.server.pages[self.path]
            time.sleep(0.6 if self.path in self.server.slow else 0)
            self.send_response(code)
            self.send_header("Location" if code == 302 else "Content-Type", detail)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path in self.server.dropped:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if self.path in self.server.answers:
            self.reply(200, self.server.answers[self.path])
            return
        self.reply(*self.server.get(self.path))

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(str(request["variables"].get("expression", "pulls")))
        self.reply(200, self.server.graphql(request))


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No page of the real forge opens in a test; the addresses asked for are kept."""
    asked: list[str] = []
    monkeypatch.setattr(release_links, "page_opens", lambda url, shown: asked.append(url))
    return asked


@pytest.fixture
def forge() -> Iterator[Stub]:
    server = Stub()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def check(forge: Stub, *pulls: dict, server: str = "") -> int:
    """Run the command on these pull requests."""
    forge.pulls = list(pulls)
    env = {
        "TOKEN": "stub",
        "REPO": "fleet/app",
        "GITHUB_API_URL": f"http://127.0.0.1:{forge.server_port}",
    }
    if server:
        env["GITHUB_SERVER_URL"] = server
    return release_links.main(["release_links.py", "check"], env)


def test_good_notes_pass(forge: Stub, capsys: pytest.CaptureFixture[str]):
    assert check(forge, pull(GOOD)) == 0
    assert capsys.readouterr().out == "release notes: 1 pull requests, 4 addresses read\n"
    assert "/repos/fleet/app/git/ref/tags/v1.0.0" in forge.seen
    assert not any("v1.1.0" in path for path in forge.seen), "the new tag is not made yet"
    assert check(forge) == 0


@pytest.mark.parametrize(
    ("range_", "code"),
    [
        ("v1.0.0...v1.1.0", 0),
        ("app/v1.0.0...app/v1.1.0", 0),
        ("app%2Fv1.0.0...app%2Fv1.1.0", 0),
        ("v0.9.0...v1.1.0", 1),
        ("main...v1.1.0", 0),
        ("topic/x...v1.1.0", 0),
        ("refs/heads/main...v1.1.0", 0),
        ("3d3c42e5aac5ba805825da76410c181273ba90b1...v1.1.0", 0),
        ("3d3c42e...4e4d53f", 0),
        ("signed...v1.1.0", 0),
        ("main%5E%7Btree%7D...v1.1.0", 1),
        ("0000000000000000000000000000000000000001...v1.1.0", 1),
        ("%2e%2e/tags/v1.0.0...v1.1.0", 1),
        ("v1.0.0...a%2F..%2F..%2Fb", 1),
        ("v1.0.0...a%2F.%2Fb", 1),
        ("refs/tags/v1.0.0...refs/tags/v1.1.0", 0),
        ("refs/tags/v0.9.0...v1.1.0", 1),
        ("refs/heads/v1.0.0...v1.1.0", 1),
        ("v1.0.0", 0),
        ("", 0),
    ],
)
def test_compare_base_has_to_exist(forge: Stub, range_: str, code: int):
    assert check(forge, pull(link(f"{WEB}/fleet/app/compare/{range_}"))) == code
    assert not any(".." in path for path in forge.seen), "no request may leave the tag folder"


@pytest.mark.parametrize("range_", ["...v1.1.0", "refs/tags/...v1.1.0", "v1.0.0...", "v1.0.0.."])
def test_compare_address_needs_both_ends(
    forge: Stub, capsys: pytest.CaptureFixture[str], range_: str
):
    assert check(forge, pull(link(f"{WEB}/fleet/app/compare/{range_}"))) == 1
    assert "the compare address names no range" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("address", "code", "why"),
    [
        (f"{WEB}/fleet/app", 0, ""),
        (f"{WEB}/Fleet/App.git", 0, ""),
        (f"{WEB}/old/app/issues/4", 1, "old/app is now fleet/app"),
        (f"{WEB}/old/app/compare/v1.0.0...v1.1.0", 1, "old/app is now fleet/app"),
        (f"{WEB}/gone/app", 1, "knows no repository gone/app"),
        (f"{WEB}/fleet/../issues", 1, "relative step"),
        (f"{WEB}/fleet/app/%2E%2e/%2e./gone/app", 1, "relative step"),
        (f"{WEB}/fl%20eet/app", 1, "names no repository"),
    ],
)
def test_repository_has_to_carry_its_present_name(
    forge: Stub, capsys: pytest.CaptureFixture[str], address: str, code: int, why: str
):
    assert check(forge, pull(link(address))) == code
    out = capsys.readouterr().out
    assert why in out
    assert out.startswith("::error title=Release notes::#7: ") is bool(code)


@pytest.mark.parametrize(
    "start",
    [
        "https://www.github.com",
        "https://redirect.github.com",
        "https://github.com:443",
        "https://github.com.",
        "https://me@github.com",
        "https://user:word@github.com:443",
        "HTTPS://GitHub.com",
        "https://git%68ub.com",
        "https&#58;//github.com",
        "http://github.com",
        "//github.com",
        "",
        " https://git&#9;hub.com",
        "ht&#9;tps://github.com",
        "https:\\\\github.com",
        "https:///github.com",
        "http:/github.com",
        "http:github.com",
        "https:",
        "\\\\github.com",
        "https://github%E3%80%82com",
        "https://GitHub%EF%BC%8Ecom",
        "https://%EF%BD%87ithub.com",
        "https://git\u00adhub.com",
        "https://git%E2%80%8Bhub.com",
        "https://github\ufe0f.com",
        "https://git\u180bhub.com",
        "https://git\u115fhub.com",
        "https://git\u3164hub.com",
        "https://git\u17b4hub.com",
        "https://github\U000e0100.com",
        "\x01https://github.com",
    ],
)
def test_other_spellings_of_the_forge_are_judged(
    forge: Stub, capsys: pytest.CaptureFixture[str], start: str
):
    assert check(forge, pull(link(f"{start}/fleet/app"))) == 0
    assert "1 addresses read" in capsys.readouterr().out
    assert check(forge, pull(link(f"{start}/old/app"))) == 1
    assert "old/app is now fleet/app" in capsys.readouterr().out


@pytest.mark.parametrize("address", ["https:/github.com/fleet/app", "HTTPS:/gone/app"])
def test_one_slash_behind_the_own_scheme_names_no_host(forge: Stub, address: str):
    assert check(forge, pull(link(address))) == 1


@pytest.mark.parametrize(
    ("rendered", "code"),
    [
        (image(f"{WEB}/fleet/app/blob/main/docs/a.png?raw=true"), 0),
        (image(f"{WEB}/fleet/app/raw/topic/x/docs/a.png"), 0),
        (image("https://raw.githubusercontent.com/fleet/app/main/docs/a.png"), 0),
        (image(f"{WEB}/fleet/app/raw/main/docs/a(1).png"), 0),
        (image("/fleet/app/raw/main/docs/a.png"), 0),
        (image(f"{WEB}/fleet/app/raw/main/docs/a(2).png"), 1),
        (image(f"{WEB}/fleet/app/blob/main/docs/gone.png"), 1),
        ('<img src="https://raw.githubusercontent.com/fleet/app/main/docs/gone.png">', 1),
        (image("https://raw.githubusercontent.com/old/app/main/docs/a.png"), 1),
        (f'<source srcset="{WEB}/fleet/app/raw/main/docs/a.png 1x, {WEB}/gone/app/raw/a/b 2x">', 1),
        (f'<img src="https://camo.example/x" data-canonical-src="{WEB}/gone/app/raw/a/b">', 1),
        (f'<img srcset="{WEB}/fleet/app/raw/main/docs/a,b.png 2x">', 0),
        (
            '<img srcset="/fleet/app/raw/main/docs/a.png, /fleet/app/raw/main/docs/a.png 2x">',
            0,
        ),
        (f'<img srcset="{WEB}/fleet/app/raw/main/docs/a.png, {WEB}/gone/app/raw/a/b">', 1),
        ('<img src="https://raw.githubusercontent.com/fleet/app/a.png">', 1),
        ('<img src="https://raw.githubusercontent.com/fleet/app">', 1),
        (f'<img src="{WEB}/fleet/app/raw/a.png">', 1),
        (f'<img src="{WEB}/fleet/app/blob/main">', 1),
        (f'<img src="{WEB}/fleet/app/tree/main">', 1),
        (f'<img src="{WEB}/fleet/app/main/docs/a.png">', 1),
        (f'<img src="{WEB}/fleet/app/blobs/main/docs/a.png">', 1),
        (f'<img src="{WEB}/fleet/app/a.png">', 1),
        (f'<img src="{WEB}/fleet/app/badge.svg">', 1),
        (f'<img src="{WEB}/fleet/app">', 1),
        (f'<img src="{WEB}/fleet/app/actions/workflows/ci.yml/badge.svg?branch=main">', 0),
        (f'<img src="{WEB}/fleet/app/workflows/CI/badge.svg">', 0),
        (f'<img src="{WEB}/fleet/app/releases/download/v1.0.0/a.png">', 0),
        (f'<img src="{WEB}/fleet/app/releases/latest/download/a.png">', 0),
        (f'<img src="{WEB}/fleet/app/assets/1/a">', 0),
        (f'<img src="{WEB}/fleet/app/files/1/a.png">', 0),
        (f'<img src="{WEB}/fleet/app/wiki/a.png">', 0),
        (f'<img src="{WEB}/user-attachments/assets/1">', 0),
        (link(f"{WEB}/fleet/app/raw/main"), 1),
        (link(f"{WEB}/fleet/app/raw"), 1),
        (image("https://raw.githubusercontent.com/fleet/app/refs/heads/main/docs/a.png"), 0),
        (image(f"{WEB}/fleet/app/raw/refs/tags/v1.0.0/docs/a.png"), 0),
        (image(f"{WEB}/fleet/app/raw/refs/tags/v0.9.0/docs/a.png"), 1),
        (link(f"{WEB}/fleet/app/blob/refs/heads/1/2/3/4/5/a.png"), 0),
        (link(f"{WEB}/fleet/app/blob/refs/heads/1/2/3/4/5/6/a.png"), 1),
        (link(f"{WEB}/fleet/app/tree/refs/heads/topic/x"), 0),
        (link(f"{WEB}/fleet/app/tree/refs/heads/topic/gone"), 1),
        (link(f"{WEB}/fleet/app/blob/refs/tags/v1.1.0"), 0),
        (link(f"{WEB}/fleet/app/raw/refs/heads/main"), 1),
        (f'<img src="{WEB}/fleet/app/blob/refs/heads/main">', 1),
        (link(f"{WEB}/fleet/app/blob/main/.github/workflows/gone@1.yml"), 1),
        (f'<img src="{WEB}/fleet/app/actions/workflows/ci.yml">', 1),
        (f'<img src="{WEB}/fleet/app/compare">', 1),
        (link(f"{WEB}/fleet/app/blob/v1.1.0"), 0),
        (link(f"{WEB}/fleet/app/tree/v1.1.0"), 0),
        (link(f"{WEB}/fleet/app/blob/1/2/3/4/5/a.png"), 0),
        (link(f"{WEB}/fleet/app/blob/1/2/3/4/5/6/a.png"), 1),
        (link(f"{WEB}/fleet/app/tree/main/docs"), 0),
        (link(f"{WEB}/fleet/app/tree/topic/x"), 0),
        (link(f"{WEB}/fleet/app/tree/topic/gone"), 1),
        (link(f"{WEB}/fleet/app/blob/topic/x"), 1),
        (f'<img src="{WEB}/fleet/app/tree/topic/x">', 1),
        (link(f"{WEB}/fleet/app/raw/main/docs"), 1),
        (f'<img src="{WEB}/fleet/app/blob/main/docs">', 1),
        ('<img src=""><img src><img srcset=" , ">', 0),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/a.png">', 1),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/a.png?raw">', 1),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/a.png?plain=1">', 1),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/a.png?x?raw=1">', 1),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/a.png#?raw=1">', 1),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/a.png?x=1&amp;raw=1">', 0),
        (f'<img src="{WEB}/fleet/app/blob/main/docs/gone.png?raw=true">', 1),
        (f'<img src="{WEB}/fleet/app/tree/main/docs/a.png?raw=true">', 1),
        (f'<img src="{RAW}/fleet/app/blob/main/docs/a.png?raw=true">', 1),
        (f'<img src="{RAW}/fleet/app/blob/x/a.png?raw=true">', 0),
    ],
)
def test_image_has_to_exist(forge: Stub, rendered: str, code: int):
    assert check(forge, pull(rendered)) == code


@pytest.mark.parametrize(
    ("range_", "address", "code"),
    [
        ("v1.0.0...v1.1.0", "fleet/app/blob/v1.1.0/docs/new.md", 0),
        ("v1.0.0..v1.1.0", "fleet/app/blob/v1.1.0/docs/new.md", 0),
        ("v1.0.0...app%2Fv1.1.0", "Fleet/App/raw/app/v1.1.0/docs/new.md", 0),
        ("v1.0.0...v1.1.0", "fleet/app/tree/v1.1.0/docs", 0),
        ("v1.0.0...app/v1.1.0", "fleet/app/tree/app/v1.1.0", 0),
        ("v1.0.0...app/v1.1.0", "fleet/app/raw/app/v1.1.0", 1),
        ("v1.0.0...v1.1.0", "fleet/app/blob/refs/tags/v1.1.0/docs/new.md", 0),
        ("v1.0.0...refs/tags/v1.1.0", "fleet/app/raw/v1.1.0/docs/new.md", 0),
        ("v1.0.0...app/v1.1.0", "fleet/app/tree/refs/tags/app/v1.1.0", 0),
        ("v1.0.0...v1.1.0", "fleet/app/blob/refs/heads/v1.1.0/docs/new.md", 1),
        ("v1.0.0...v1.1.0", "fleet/app/blob/v1.1.0docs/new.md", 1),
        ("v1.0.0...v1.1.0", "fleet/app/raw/v1.1.0/docs", 1),
        ("v1.0.0...v1.1.0", "fleet/app/blob/v1.1.0/docs/gone.md", 1),
        ("v1.0.0...v1.1.0", "fleet/app/blob/v1.1.0-rc/docs/new.md", 1),
        ("v1.0.0...v1.2.0", "fleet/app/blob/v1.1.0/docs/new.md", 1),
        ("v1.0.0...app/v1.0.0", "fleet/app/blob/app/v1.0.0/docs/new.md", 1),
        ("v1.0.0...v1.1.0", "else/lib/blob/v1.1.0/docs/new.md", 1),
    ],
)
def test_file_at_the_tag_of_the_release_is_read_on_the_default_branch(
    forge: Stub, range_: str, address: str, code: int
):
    forge.repos["else/lib"] = "else/lib"
    notes = link(f"{WEB}/fleet/app/compare/{range_}") + link(f"{WEB}/{address}")
    assert check(forge, pull(notes)) == code


def test_only_the_own_compare_address_names_the_tag_of_the_release(forge: Stub):
    forge.repos["else/lib"] = "else/lib"
    forge.tags["else/lib"] = {"v1.0.0"}
    file = link(f"{WEB}/fleet/app/blob/v1.1.0/docs/new.md")
    assert check(forge, pull(link(f"{WEB}/else/lib/compare/v1.0.0...v1.1.0") + file)) == 1
    assert check(forge, pull(file)) == 1


@pytest.mark.parametrize(
    "rendered",
    [
        link(f"{WEB}/old/app/.github/workflows/release.yml@refs/tags/v1.0.0"),
        "ghcr.io/old/app:v1.0.0 and ghcr.io/gone/app@sha256:" + "a" * 64,
        f"<code>{WEB}/gone/app</code>",
        f"<pre>{WEB}/gone/app</pre>",
        "github.com/gone/app",
        link("https://example.org/gone/app"),
        link("https://github.com.example.org/gone/app"),
        link("https://ex\u2100mple.com/gone/app"),
        link("https://[broken/gone/app"),
        link("mailto:me@github.com"),
        link("#section"),
        link("docs/x.md"),
        link("https:gone/app"),
        link("https://gith\u00fcub.com/gone/app"),
        link("https://gith\u0301ub.com/gone/app"),
        link("https://git\u200dhub.com/gone/app"),
        link("https://git\u2066hub.com/gone/app"),
        link("\u2003/gone/app"),
        image("https://raw.githubusercontent.com/wiki/fleet/app/a.png"),
        image("https://raw.githubusercontent.com/wiki/gone/app/a.png"),
        link(f"{WEB}/user-attachments/files/1/gone.txt"),
        link(f"{WEB}/gone"),
        link(f"{WEB}/copilot/agents"),
        link(f"{WEB}/pricing/gone"),
        link(f"{WEB}/Identicons/octocat.png"),
        link(f"{WEB}/repositories/new"),
        link(f"{WEB}/orgs/gone/packages"),
        link(f"{WEB}/enterprise/gone"),
        link(f"{WEB}/enterprises/gone"),
    ],
)
def test_text_and_other_hosts_are_no_links(
    forge: Stub, capsys: pytest.CaptureFixture[str], rendered: str
):
    assert check(forge, pull(rendered)) == 0
    assert "::notice" not in capsys.readouterr().out


@pytest.mark.parametrize("state", ["MERGED", "OPEN"])
@pytest.mark.parametrize(
    "address",
    [
        f"{WEB}/fleet/app/Blob/main/docs/gone.png",
        f"{WEB}/fleet/app/blame/main/docs/gone.png",
        f"{WEB}/fleet/app/blob/gone",
        f"{WEB}/fleet/app/tree/refs/heads/gone",
        f"{WEB}/fleet/app/compare/v0.9.0",
        f"{WEB}/fleet/app/compare/other:v0.9.0...v1.1.0",
        f"{WEB}/fleet/app/commit/main",
        f"{WEB}/fleet/app/issues/four",
        f"{WEB}/fleet/app/releases/v1.0.0",
        f"{WEB}/gone%2Fapp",
        f"{WEB}/fo.o",
        f"{RAW}/fleet",
    ],
)
def test_address_in_no_known_form_is_printed(
    forge: Stub, capsys: pytest.CaptureFixture[str], address: str, state: str
):
    """A limit of the check shows in its output and does not stop a release."""
    assert check(forge, pull(link(address), state)) == 0
    written = address.replace("%", "%25")
    out = capsys.readouterr().out
    assert f"::notice title=Release notes::#7: {written}: not checked\n" in out


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/fleet",
        "/fleet/app",
        "/fleet/app/",
        "/fleet/app/commit/0a1b2c3",
        "/fleet/app/pull/5/files",
        "/fleet/app/issues/5#issuecomment-1",
        "/fleet/app/issues?q=x",
        "/fleet/app/discussions/5",
        "/fleet/app/milestone/2",
        "/fleet/app/releases",
        "/fleet/app/releases/latest",
        "/fleet/app/releases/tag/v1.0.0",
        "/fleet/app/releases/download/v1.0.0/app.tar.gz",
        "/fleet/app/actions/workflows/ci.yml/badge.svg",
        "/fleet/app/compare/v1.0.0...v1.1.0",
        "/fleet/app/blob/main/docs/a.png",
        "/apps/renovate",
        "/fleet/app/.github/workflows/release.yml@refs/tags/v1.0.0",
    ],
)
def test_address_in_a_known_form_is_not_printed(
    forge: Stub, capsys: pytest.CaptureFixture[str], path: str
):
    """The forms that release tools write leave no notice."""
    assert check(forge, pull(link(f"{WEB}{path}"))) == 0
    assert "::" not in capsys.readouterr().out


@pytest.mark.parametrize("make", [link, image])
@pytest.mark.parametrize(
    "rest",
    [
        "actions/workflows/none.yml/badge.svg",
        "releases/download/v0.0.1/none.tgz",
        "assets/1/none",
        "wiki/none.png",
    ],
)
def test_only_the_repository_of_other_files_is_judged(
    forge: Stub, capsys: pytest.CaptureFixture[str], make: Callable[[str], str], rest: str
):
    """The file behind the address is not looked up; its repository is."""
    assert check(forge, pull(make(f"{WEB}/fleet/app/{rest}"))) == 0
    assert "::" not in capsys.readouterr().out
    assert check(forge, pull(make(f"{WEB}/gone/app/{rest}"))) == 1
    assert "the forge knows no repository gone/app" in capsys.readouterr().out
    assert check(forge, pull(make(f"{WEB}/old/app/{rest}"))) == 1
    assert "old/app is now fleet/app" in capsys.readouterr().out


def test_open_pull_only_warns(forge: Stub, capsys: pytest.CaptureFixture[str]):
    dead = link(f"{WEB}/gone/app")
    assert check(forge, pull(dead, state="OPEN")) == 0
    assert capsys.readouterr().out.startswith("::warning ")
    assert check(forge, pull(GOOD, state="OPEN", number=8), pull(dead)) == 1


def test_only_pulls_of_the_default_branch_count(forge: Stub):
    dead = link(f"{WEB}/gone/app")
    assert check(forge, pull(dead, baseRefName="release-1")) == 0
    assert check(forge, pull(dead, baseRefName="main")) == 1


@pytest.mark.parametrize("broken", ["/repos/fleet/app", "/repos/old/app", "graphql"])
def test_failed_read_is_no_pass(forge: Stub, broken: str):
    forge.broken.add(broken)
    assert check(forge, pull(link(f"{WEB}/old/app"))) == 1


@pytest.mark.parametrize("name", ["a/../../b", "..", "a/./b", "a//b", "/a", "a/", "", "o:v1"])
def test_name_that_git_refuses_is_never_requested(forge: Stub, name: str):
    known = release_links.Forge(f"http://127.0.0.1:{forge.server_port}", "", "stub", "fleet/app")
    assert not known.has_tag("fleet/app", name)
    steps = name.replace("/", "%2F")
    found = [("", "github.com", f"fleet/app/compare/v1.0.0...x{steps}", False)]
    assert release_links.coming_tags(found, "fleet/app") <= {"x", "x/a"}
    assert check(forge, pull(link(f"{WEB}/fleet/app/blob/{steps}/docs/new.md"))) == 1
    assert not any("git/ref" in path for path in forge.seen)


def test_coming_tag_cannot_leave_the_tag_folder(forge: Stub):
    steps = "a%2F..%2F..%2F..%2F..%2Factions%2Fartifacts%2F1%2Fzip"
    text = link(f"{WEB}/fleet/app/compare/v1.0.0...{steps}")
    assert check(forge, pull(text + link(f"{WEB}/fleet/app/blob/{steps}/f.md"))) == 1
    assert not any(".." in path for path in forge.seen)


def test_null_answer_is_no_missing_tag(forge: Stub, capsys: pytest.CaptureFixture[str]):
    text = link(f"{WEB}/fleet/app/compare/v1.0.0...v1.1.0")
    text += link(f"{WEB}/fleet/app/blob/v1.1.0/docs/new.md")
    assert check(forge, pull(text)) == 0
    forge.answers["/repos/fleet/app/git/ref/tags/v1.1.0"] = None
    assert check(forge, pull(text)) == 1
    assert "the answer is null" in capsys.readouterr().out


@pytest.mark.parametrize("answer", [None, "", {}, [], {"ref": "refs/tags/v1"}, "v1.0.0"])
def test_answer_that_does_not_name_the_tag_is_no_pass(forge: Stub, answer: object):
    forge.answers["/repos/fleet/app/git/ref/tags/v1.0.0"] = answer
    text = link(f"{WEB}/fleet/app/compare/v1.0.0...v1.1.0")
    assert check(forge, pull(text)) == 1
    assert check(forge, pull(text, state="OPEN")) == 0


@pytest.mark.parametrize("answer", [{}, [], "Blob", {"__typename": None}])
def test_file_answer_without_a_type_is_no_pass(forge: Stub, answer: object):
    forge.answers["file"] = answer
    assert check(forge, pull(link(f"{WEB}/fleet/app/blob/main/docs/a.png"))) == 1


def test_dropped_connection_is_a_named_finding(forge: Stub, capsys: pytest.CaptureFixture[str]):
    forge.dropped.add("/repos/old/app")
    assert check(forge, pull(link(f"{WEB}/old/app"))) == 1
    assert capsys.readouterr().out.startswith("::error title=Release notes::#7: not judged")
    assert check(forge, pull(link(f"{WEB}/old/app"), state="OPEN")) == 0
    assert capsys.readouterr().out.startswith("::warning title=Release notes::#7: not judged")


def pages(nodes: object, more: object = False) -> dict:
    """A pull request list as GraphQL answers it."""
    page = {"pageInfo": {"hasNextPage": more}, "nodes": nodes}
    return {"data": {"repository": {"pullRequests": page}}}


@pytest.mark.parametrize(
    "answer",
    [
        *([], "x", 1, None, {}),
        *({"data": data} for data in ([1], "x", 1, True, None, {"repository": []})),
        *({"data": {"repository": {"pullRequests": page}}} for page in (None, [], "x", {})),
        *(
            {"data": {"repository": {"pullRequests": {"pageInfo": p, "nodes": []}}}}
            for p in ([], {})
        ),
        *(pages(nodes) for nodes in ("", {}, None, [None], [[]], ["x"], [{"number": 7}])),
        *(pages([], more) for more in (None, "", 0)),
        pages([pull(None, state="OPEN")]),
        *(
            pages([pull(GOOD, **{key: value})])
            for key, value in (
                ("baseRefName", None),
                ("bodyHTML", None),
                ("bodyHTML", link(f"{WEB}/fleet/app/blob/main/\ud800")),
                ("number", "7"),
                ("number", True),
                ("state", "CLOSED"),
            )
        ),
    ],
)
def test_malformed_pull_list_is_a_named_finding(
    forge: Stub, capsys: pytest.CaptureFixture[str], answer: object
):
    forge.answers["pulls"] = answer
    assert check(forge) == 1
    assert capsys.readouterr().out.startswith("::error title=Release notes::")


@pytest.mark.parametrize("answer", [[], "x", 1, True, {}, {"data": [1]}, {"data": {}}])
def test_malformed_file_answer_is_a_named_finding(
    forge: Stub, capsys: pytest.CaptureFixture[str], answer: object
):
    forge.answers["whole file"] = answer
    assert check(forge, pull(link(f"{WEB}/fleet/app/blob/main/docs/a.png"))) == 1
    assert capsys.readouterr().out.startswith("::error title=Release notes::#7: not judged")


def test_more_pulls_than_one_page_is_no_pass(forge: Stub, capsys: pytest.CaptureFixture[str]):
    forge.more = True
    assert check(forge) == 1
    assert "more than 100 pull requests" in capsys.readouterr().out


def test_lookups_are_bounded(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(release_links, "MAX_LOOKUPS", 2)
    assert check(forge, pull(link(f"{WEB}/fleet/app/compare/v1.0.0...v2"))) == 0
    many = " ".join(link(f"{WEB}/fleet/app/compare/v{n}.0.0...v9") for n in range(1, 4))
    assert check(forge, pull(many)) == 1
    assert "more than 2 addresses" in capsys.readouterr().out
    monkeypatch.setattr(release_links, "MAX_SECONDS", -1)
    before = len(forge.seen)
    assert check(forge, pull(GOOD)) == 1
    assert len(forge.seen) == before + 2, "only the branch and the pull requests are read"


@pytest.mark.parametrize(
    ("address", "code"),
    [
        (f"{WEB}/fleet/app/blob/heads/main/docs/a.png", 1),
        (f"{WEB}/fleet/app/raw/tags/v1.0.0/docs/a.png", 1),
        (f"{WEB}/fleet/app/tree/heads/main", 1),
        (f"{WEB}/fleet/app/blob/pull/1/head/docs/a.png", 1),
        (f"{WEB}/fleet/app/blob/refs/pull/1/head/docs/a.png", 1),
        (f"{WEB}/fleet/app/blob/pull/own/docs/a.png", 0),
        (f"{RAW}/fleet/app/heads/main/docs/a.png", 0),
        (f"{RAW}/fleet/app/tags/v1.0.0/docs/a.png", 0),
        (f"{RAW}/fleet/app/heads/main/docs/gone.png", 1),
        (f"{RAW}/fleet/app/pull/1/head/docs/a.png", 1),
        (f"{WEB}/fleet/app/blob/main/docs:a.png", 0),
        (f"{WEB}/fleet/app/raw/:/fix", 1),
        (f"{WEB}/fleet/app/tree/:/fix", 1),
    ],
)
def test_reference_is_read_as_the_forge_serves_it(forge: Stub, address: str, code: int):
    """Git finds more names than a page of the forge, and the host for files a few others."""
    assert check(forge, pull(link(address))) == code


@pytest.mark.parametrize(
    ("address", "code"),
    [
        (f"{WEB}/fleet/app.git", 0),
        (f"{WEB}/fleet/app.git/", 0),
        (f"{WEB}/fleet/app.git/issues", 1),
        (f"{WEB}/fleet/app.git/blob/main/docs/a.png", 1),
        (f"{WEB}/fleet/app.git/compare/v1.0.0...v1.1.0", 1),
        (f"{RAW}/fleet/app.git/main/docs/a.png", 1),
    ],
)
def test_nothing_is_served_behind_dot_git(
    forge: Stub, capsys: pytest.CaptureFixture[str], address: str, code: int
):
    assert check(forge, pull(link(address))) == code
    said = "the forge serves nothing behind .git" in capsys.readouterr().out
    assert said == (code == 1)


@pytest.mark.parametrize(
    ("address", "asked"),
    [
        (f"{WEB}/down/n1", "/repos/down/n1"),
        (f"{WEB}/fleet/app/compare/v3.0.0...v4", "/repos/fleet/app/git/ref/tags/v3.0.0"),
        (f"{WEB}/fleet/app/blob/main/docs/a.png", "graphql"),
    ],
)
@pytest.mark.parametrize("kind", ["dropped", "null"])
def test_failure_without_a_status_is_not_repeated(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, address: str, asked: str, kind: str
):
    """A lost connection and a null answer carry no HTTP status and are kept all the same."""
    calls = []
    real = release_links.call

    def counted(url, token, **options):
        mine = url.endswith(asked) and (asked != "graphql" or "expression" in str(options))
        if not mine:
            return real(url, token, **options)
        calls.append(url)
        if kind == "dropped":
            raise release_links.CallError("no answer")
        return 200, None

    monkeypatch.setattr(release_links, "call", counted)
    assert check(forge, *(pull(link(address), number=n) for n in range(3))) == 1
    assert len(calls) == 1


def test_failed_lookup_counts_and_is_not_repeated(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    names = [f"/repos/down/n{number}" for number in range(6)]
    forge.broken.update(names)
    pulls = [pull(link(f"{WEB}/down/n{n // 2}"), number=n) for n in range(12)]
    monkeypatch.setattr(release_links, "MAX_LOOKUPS", 2)
    assert check(forge, *pulls) == 1
    assert [path for path in forge.seen if path in names] == names[:2]
    out = capsys.readouterr().out
    assert out.count("::error") == len(pulls)
    assert out.count("more than 2 addresses") == 8


def test_open_pull_leaves_the_bounds_to_the_merged_one(
    forge: Stub, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(release_links, "MAX_LOOKUPS", 2)
    many = " ".join(link(f"{WEB}/fleet/app/compare/v{n}.0.0...v9") for n in range(2, 9))
    merged = pull(link(f"{WEB}/fleet/app/compare/v1.0.0...v2"), number=8)
    assert check(forge, pull(many, state="OPEN"), merged) == 0


def test_text_cannot_start_a_workflow_command(capsys: pytest.CaptureFixture[str]):
    release_links.say("error", "a%\r\n::set-output name=x::y\x1b")
    out = capsys.readouterr().out
    assert out == "::error title=Release notes::a%25%0D%0A::set-output name=x::y?\n"


PAGE = (200, "text/html; charset=utf-8")
PICTURE = (200, "image/png")
OLD = "/fleet/app/blob/old/docs/a.png"


@pytest.mark.parametrize(
    ("path", "pages", "code"),
    [
        (OLD, {OLD: (302, "/new"), "/new": PAGE}, 0),
        (OLD, {OLD: PAGE}, 0),
        (OLD, {}, 1),
        (OLD, {OLD: (302, "/new"), "/new": (404, "text/html")}, 1),
        (OLD, {OLD: (429, "text/html")}, 1),
        (OLD, {OLD: (500, "text/html")}, 1),
        (OLD, {OLD: (302, "/login?return_to=x"), "/login?return_to=x": PAGE}, 1),
        (OLD, {OLD: (302, "http://localhost:{port}/new"), "/new": PAGE}, 1),
        (OLD, {OLD: (302, "ftp://127.0.0.1/new")}, 1),
        (OLD, {OLD: (302, OLD)}, 1),
        ("/.well-known/x.txt", {"/.well-known/x.txt": (200, "text/plain")}, 0),
        ("/gone/app", {"/gone/app": PAGE}, 0),
        ("/fleet/app/compare/v0.9.0...v1.1.0", {"/fleet/app/compare/v0.9.0...v1.1.0": PAGE}, 0),
        ("/fleet/app/raw/main", {"/fleet/app/raw/main": PAGE}, 0),
        ("/fleet/app/blob/old/a b%20\u00fc.md", {"/fleet/app/blob/old/a%20b%20%C3%BC.md": PAGE}, 0),
        ("/old/app", {"/old/app": PAGE}, 1),
        ("/fleet/app.git/issues", {"/fleet/app.git/issues": PAGE}, 1),
        ("/fleet/app/x/../y", {"/fleet/app/x/../y": PAGE, "/fleet/app/y": PAGE}, 1),
    ],
)
def test_address_that_opens_for_anyone_is_not_dead(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, path: str, pages: dict, code: int
):
    """The API does not know a renamed branch; the page does, and it is asked without a token."""
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    port = str(forge.server_port)
    forge.pages = {at: (status, to.replace("{port}", port)) for at, (status, to) in pages.items()}
    server = f"http://127.0.0.1:{port}"
    assert check(forge, pull(link(f"{server}{path}")), server=server) == code
    assert set(forge.tokens) <= {None}


@pytest.mark.parametrize(("answer", "code"), [(PICTURE, 0), (PAGE, 1)])
def test_picture_that_opens_has_to_be_a_file(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, str], code: int
):
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    forge.pages = {"/fleet/app/raw/old/docs/a.png": answer}
    server = f"http://127.0.0.1:{forge.server_port}"
    shown = f'<img src="{server}/fleet/app/blob/old/docs/a.png?raw=true">'
    assert check(forge, pull(shown), server=server) == code


@pytest.mark.parametrize(
    "path",
    [
        "/fleet/app//raw/main/docs/a.png",
        "/fleet//app/raw/main/docs/a.png",
        "/fleet/app/%72aw/main/docs/a.png",
        "/fleet/app//blob/main/docs/a.png?raw=true",
        "/fleet//app//blob/main/docs/a.png?raw=true",
        "/fleet/app/%62lob/main/docs/a.png?raw=true",
        "/fleet/app//actions/workflows/ci.yml/badge.svg",
    ],
)
def test_address_is_read_as_the_forge_reads_it(forge: Stub, opened: list[str], path: str):
    """The forge reads repeated slashes as one and an encoded kind as the plain one."""
    gone = path.replace("a.png", "gone.png")
    assert check(forge, pull(image(f"{WEB}{path}"))) == 0
    assert opened == []
    assert check(forge, pull(image(f"{WEB}{gone}"))) == (gone != path)


@pytest.mark.parametrize("path", ["fleet/app//main", "fleet//app/main", "fleet/app/main/"])
def test_raw_host_reads_repeated_slashes_as_one(forge: Stub, opened: list[str], path: str):
    assert check(forge, pull(image(f"{RAW}/{path}/docs/a.png"))) == 0
    assert opened == []
    assert check(forge, pull(image(f"{RAW}/{path}/docs/gone.png"))) == 1


@pytest.mark.parametrize(
    "path",
    [
        "//compare/v0.9.0...v1.1.0",
        "/%63ompare/v0.9.0...v1.1.0",
        "//blob/main/docs/gone.png",
        "/%62lob/main/docs/gone.png",
    ],
)
def test_dead_address_in_another_spelling_is_refused(forge: Stub, path: str):
    assert check(forge, pull(link(f"{WEB}/fleet/app{path}"))) == 1


def test_refused_picture_is_opened_first(forge: Stub, monkeypatch: pytest.MonkeyPatch):
    """A kind the tool does not know as a picture passes when it opens as a file."""
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    server = f"http://127.0.0.1:{forge.server_port}"
    shown = f'<img src="{server}/fleet/app/blob/main/docs/a.png">'
    forge.pages = {"/fleet/app/blob/main/docs/a.png": PAGE}
    assert check(forge, pull(shown), server=server) == 1
    forge.pages = {"/fleet/app/blob/main/docs/a.png": PICTURE}
    assert check(forge, pull(shown), server=server) == 0


def test_range_without_an_end_is_opened_first(forge: Stub, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    server = f"http://127.0.0.1:{forge.server_port}"
    half = link(f"{server}/fleet/app/compare/v1.0.0...")
    assert check(forge, pull(half), server=server) == 1
    forge.pages = {"/fleet/app/compare/v1.0.0...": PAGE}
    assert check(forge, pull(half), server=server) == 0


def test_folder_opens_as_a_link_and_not_as_a_picture(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    forge.pages = {"/fleet/app/raw/old/docs": PAGE}
    server = f"http://127.0.0.1:{forge.server_port}"
    address = f"{server}/fleet/app/raw/old/docs"
    assert check(forge, pull(link(address)), server=server) == 0
    assert check(forge, pull(image(address)), server=server) == 1
    assert capsys.readouterr().out.count("::error") == 1


def test_redirect_to_the_host_for_files_counts(forge: Stub, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    files = f"localhost:{forge.server_port}"
    monkeypatch.setattr(release_links, "RAW_HOST", files)
    forge.pages = {OLD: (302, f"http://{files}/new"), "/new": PICTURE}
    server = f"http://127.0.0.1:{forge.server_port}"
    assert check(forge, pull(link(server + OLD)), server=server) == 0


def test_page_that_answers_late_refutes_nothing(forge: Stub, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    monkeypatch.setattr(release_links, "TIMEOUT", 0.1)
    forge.pages, forge.slow = {OLD: PAGE}, {OLD}
    server = f"http://127.0.0.1:{forge.server_port}"
    assert check(forge, pull(link(server + OLD)), server=server) == 1


def test_dropped_page_refutes_nothing(forge: Stub, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(release_links, "page_opens", PAGE_OPENS)
    forge.dropped.add(OLD)
    server = f"http://127.0.0.1:{forge.server_port}"
    assert check(forge, pull(link(server + OLD)), server=server) == 1
    assert OLD in forge.seen


def test_only_a_dead_address_is_opened_on_its_own_host(forge: Stub, opened: list[str]):
    gone = f"{RAW}/fleet/app/main/docs/gone.png"
    other = f"{WEB}/fleet/app/blob/main/docs/gone.md"
    odd = "https://me:word@redirect.github.com/gone/app?x=1#y"
    assert check(forge, pull(GOOD + link(gone) + link(f"{other}?plain=1") + link(odd))) == 1
    assert opened == [gone, other, f"{WEB}/gone/app"]


def test_opened_page_counts_as_a_look_up(
    forge: Stub, monkeypatch: pytest.MonkeyPatch, opened: list[str], capsys
):
    """Beyond the bounds the finding stays as it is."""
    monkeypatch.setattr(release_links, "MAX_LOOKUPS", 3)
    dead = [link(f"{WEB}/gone/n{number}") for number in range(2)]
    assert check(forge, pull("".join(dead))) == 1
    assert opened == [f"{WEB}/gone/n0"]
    assert capsys.readouterr().out.count("knows no repository") == 2


def test_usage(capsys: pytest.CaptureFixture[str]):
    assert release_links.main(["release_links.py"], {}) == 2
    assert "usage" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "job", "source"),
    [
        ("release-please.yml", "release-please", "release-please-source"),
        ("merge-train-release.yml", "release", "merge-train-source"),
    ],
)
def test_both_workflows_check_before_the_release(name: str, job: str, source: str):
    steps = ciwf.load(ROOT / ".github/workflows" / name)["jobs"][job]["steps"]
    run = f'python3 "$GITHUB_WORKSPACE/{source}/tools/release_links.py" check'
    at = [index for index, step in enumerate(steps) if step.get("run") == run]
    assert len(at) == 1
    release = next(index for index, step in enumerate(steps) if step.get("id") == "release")
    checkout = next(
        index for index, step in enumerate(steps) if step.get("with", {}).get("path") == source
    )
    assert checkout < at[0] < release
    assert steps[at[0]].get("if") == steps[release].get("if")
    assert "continue-on-error" not in steps[at[0]]
    files = set(steps[checkout]["with"]["sparse-checkout"].split())
    assert files >= {f"tools/{m}.py" for m in ("release_labels", "release_links")}
    assert steps[checkout]["with"]["ref"] == "${{ job.workflow_sha }}"
