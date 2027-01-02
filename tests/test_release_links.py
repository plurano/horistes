# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Release notes judged against a stand-in forge before they are published (record 0159)."""

from __future__ import annotations

import sys
from collections.abc import Callable

import pytest
import release_forge
from conftest import ROOT
from release_forge import GOOD, RAW, WEB, Stub, check, image, link, pull

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
import release_links

opened = release_forge.opened
forge = release_forge.forge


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
        ("refs/tags/main...v1.1.0", 1),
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


def test_range_up_to_a_branch_does_not_hide_the_tag_of_the_release(forge: Stub):
    ranges = (link(f"{WEB}/fleet/app/compare/v1.0.0...{head}") for head in ("app", "app/v1.1.0"))
    file = link(f"{WEB}/fleet/app/blob/app/v1.1.0/docs/new.md")
    assert check(forge, pull("".join(ranges) + file)) == 0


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
