# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""A stand-in forge for the tests of release_links.py, and the notes it judges."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import ROOT, STUB_GH_TOKEN

sys.path.insert(0, str(ROOT / "tools"))
import release_links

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
        "TOKEN": STUB_GH_TOKEN,
        "REPO": "fleet/app",
        "GITHUB_API_URL": f"http://127.0.0.1:{forge.server_port}",
    }
    if server:
        env["GITHUB_SERVER_URL"] = server
    return release_links.main(["release_links.py", "check"], env)
