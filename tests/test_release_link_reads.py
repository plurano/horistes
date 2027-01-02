# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""How the check of release notes reads the forge: failed reads, limits and opened pages."""

from __future__ import annotations

import sys

import pytest
import release_forge
from conftest import ROOT, STUB_GH_TOKEN
from release_forge import GOOD, RAW, WEB, Stub, check, image, link, pull

sys.path.insert(0, str(ROOT / "tools"))
import release_links

PAGE_OPENS = release_links.page_opens
opened = release_forge.opened
forge = release_forge.forge


@pytest.mark.parametrize("broken", ["/repos/fleet/app", "/repos/old/app", "graphql"])
def test_failed_read_is_no_pass(forge: Stub, broken: str):
    forge.broken.add(broken)
    assert check(forge, pull(link(f"{WEB}/old/app"))) == 1


@pytest.mark.parametrize("name", ["a/../../b", "..", "a/./b", "a//b", "/a", "a/", "", "o:v1"])
def test_name_that_git_refuses_is_never_requested(forge: Stub, name: str):
    known = release_links.Forge(
        f"http://127.0.0.1:{forge.server_port}", "", STUB_GH_TOKEN, "fleet/app"
    )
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


@pytest.mark.parametrize(
    "answer",
    [[], "x", 1, True, {}, {"data": [1]}, {"data": {}}, {"data": {"repository": {}}}],
)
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
