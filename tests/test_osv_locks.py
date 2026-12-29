# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay lockfile discovery, requirements parsing and pin spelling for the OSV scan."""

from __future__ import annotations

import re
from pathlib import Path

import osv_locks
import pytest


def lock(tmp_path: Path, name: str, version: str = "") -> Path:
    path = tmp_path / name
    path.write_text(f"certifi=={version}\n" if version else "", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("parser", "name"),
    [
        ("Cargo.lock", "poetry.lock"),
        ("Cargo.lock", "Cargo.lock"),
        ("uv.lock", "custom.txt"),
        ("package-lock.json", "custom.json"),
        ("packages.lock.json", "custom.json"),
        *[
            ("requirements.txt", name)
            for name in (
                "poetry.lock",
                "App.deps.json",
                "packages.App.lock.json",
                "go.mod",
                "pom.xml",
                "pylock.dev.toml",
                "uv.lock",
                "Cargo.lock",
                "packages.lock.json",
                "package-lock.json",
                "npm-shrinkwrap.json",
                "yarn.lock",
            )
        ],
    ],
)
def test_override_cannot_switch_formats(tmp_path: Path, parser: str, name: str) -> None:
    """Even matching name/version pairs cannot justify a different extractor."""
    path = tmp_path / name
    content = '[[package]]\nname="clean"\nversion="1"'
    if parser == "requirements.txt":
        content = "clean==1\n"
    if parser.endswith(".json"):
        content = '{"dependencies":{}}'
    path.write_text(content, encoding="utf-8")
    lockfile = osv_locks.Lockfile.parse(f"{parser}:{path}")
    with pytest.raises(
        osv_locks.ScanError, match=rf"{re.escape(name)}: unsupported.*{re.escape(parser)}"
    ):
        osv_locks.expected_pins([lockfile])
    with pytest.raises(osv_locks.ScanError, match=re.escape(parser)):
        lockfile.argument()


@pytest.mark.parametrize(
    ("header", "line"),
    [
        (b"# coding: unicode_escape\nclean==1\n# x\\ncertifi==2026.7.22", 1),
        (b"clean==1\n# -*- coding=utf-8 -*-", 2),
        (b"# header\n# encoding:\tiso-8859-1\n# \xff", 2),
        (b"#coding:utf-8\nclean==1", 1),
    ],
)
def test_pip_coding_declaration(tmp_path: Path, header: bytes, line: int) -> None:
    """Check pip's byte pattern before decoding, including declarations on line two."""
    path = tmp_path / "requirements.txt"
    path.write_bytes(b"# ordinary\nclean==1\n# coding: unicode_escape")
    assert osv_locks.declared_pins(path) == [("clean", "1")]
    path.write_bytes(header)
    with pytest.raises(osv_locks.ScanError, match=rf"requirements\.txt:{line}: .*coding"):
        osv_locks.declared_pins(path)


@pytest.mark.parametrize("header", ["", "# ordinary\n", "#coding:utf-8\n"])
def test_utf8_requirements_bom(tmp_path: Path, header: str) -> None:
    """Reject the mark before parsing a pin, comment or coding declaration."""
    path = tmp_path / "requirements.txt"
    path.write_bytes(f"\ufeff{header}clean==1\n".encode())
    message = rf"{re.escape(str(path))}:1: unsupported UTF-8 BOM"
    with pytest.raises(osv_locks.ScanError, match=message):
        osv_locks.declared_pins(path)


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-be", "utf-32-le"])
def test_wide_requirements_bom(tmp_path: Path, encoding: str) -> None:
    """All four byte orders must fail at the first line."""
    path = tmp_path / "requirements.txt"
    path.write_bytes("\ufeffclean==1\n".encode(encoding))
    with pytest.raises(osv_locks.ScanError, match=r"requirements\.txt:1: .*BOM"):
        osv_locks.declared_pins(path)


@pytest.mark.parametrize(
    ("name", "parser"), [("dev-requirements.txt", ""), ("custom.lock", "requirements.txt")]
)
def test_mixed_requirements_missing_package(tmp_path: Path, name: str, parser: str) -> None:
    """A clean pin and a certifi result in another file cannot hide a skipped pin."""
    mixed = tmp_path / name
    mixed.write_text("clean==1\ncertifi==2026.7.22\n", encoding="utf-8")
    other = lock(tmp_path, "requirements.txt", "2026.10.19")
    results = {
        mixed: [osv_locks.Package("clean", "1", (), "PyPI")],
        other: [osv_locks.Package("certifi", "2026.10.19", (), "PyPI")],
    }
    with pytest.raises(osv_locks.ScanError, match=rf"{name}.*certifi"):
        locks = [osv_locks.Lockfile(mixed, parser), osv_locks.Lockfile(other)]
        osv_locks.require_coverage(locks, results)


@pytest.mark.parametrize(
    "separator", ["\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
)
def test_non_lf_requirement_break(tmp_path: Path, separator: str) -> None:
    """Check physical lines before a comment can hide a second pin."""
    path = tmp_path / "requirements.txt"
    suffix = "" if separator == "\r\n" else "certifi==2026.7.22\n"
    path.write_bytes(f"clean==1\n# comment{separator}{suffix}".encode())
    results = {path: [osv_locks.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_locks.ScanError, match=r"requirements\.txt:2: .*LF"):
        osv_locks.require_coverage([osv_locks.Lockfile(path)], results)


def test_included_requirements_cannot_hide_behind_clean_pin(tmp_path: Path) -> None:
    """Even a matching report for the first pin cannot cover an ignored include."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\n--requirement deps.txt\n", encoding="utf-8")
    (tmp_path / "deps.txt").write_text("certifi==2026.7.22\n", encoding="utf-8")
    with pytest.raises(osv_locks.ScanError, match=r"requirements\.txt:2: unsupported requirement"):
        osv_locks.require_coverage(
            [osv_locks.Lockfile(path)], {path: [osv_locks.Package("clean", "1", (), "PyPI")]}
        )


@pytest.mark.parametrize(
    ("pins", "reported"),
    [
        (["1", "2"], ["2"]),
        (["1"], ["1.0"]),
        (["1"], ["1", "2"]),
        (["1"], ["1", "1"]),
        (["1", "1"], ["1"]),
        (["1", "1"], ["1", "1"]),
    ],
)
def test_exact_pin_multiset(tmp_path: Path, pins: list[str], reported: list[str]) -> None:
    """Require distinct exact versions in both directions after name normalization."""
    path = tmp_path / "requirements.txt"
    locks = [osv_locks.Lockfile(path)]
    path.write_text("Demo_Pkg[a,b]==1 ; python_version < '3.12'\ndemo.pkg==2\n", encoding="utf-8")
    both = [osv_locks.Package("demo-pkg", v, (), "PyPI") for v in ("2", "1")]
    osv_locks.require_coverage(locks, {path: both})
    path.write_text("".join(f"Demo_Pkg=={v}\n" for v in pins), encoding="utf-8")
    packages = [osv_locks.Package("demo-pkg", v, (), "PyPI") for v in reported]
    with pytest.raises(osv_locks.ScanError, match="requirements.txt.*demo-pkg"):
        osv_locks.require_coverage(locks, {path: packages})


def test_missing_source_names_the_pin(tmp_path: Path) -> None:
    """Include the missing declaration even for a wholly absent result."""
    path = lock(tmp_path, "requirements.txt", "2026.7.22")
    with pytest.raises(osv_locks.ScanError, match="requirements.txt.*certifi"):
        osv_locks.require_coverage([osv_locks.Lockfile(path)], {})


def test_requirements_normalization(tmp_path: Path) -> None:
    """Match normalized names, extras, comments and uv's continued hashes."""
    path = tmp_path / "requirements.txt"
    path.write_text(
        "\n  # comment\nFoo._-Bar[extra]==1 \\\n    --hash=sha256:abcd\nother == 2  # via foo\n",
        encoding="utf-8",
    )
    packages = [
        osv_locks.Package("foo-bar", "1", (), "PyPI"),
        osv_locks.Package("OTHER", "2", (), "PyPI"),
    ]
    osv_locks.require_coverage([osv_locks.Lockfile(path)], {path: packages})


HASH = "sha256:" + "ab" * 32


@pytest.mark.parametrize(
    ("content", "line"),
    [
        ("demo==1 # generated \\\nother==2\n", 1),
        ("demo==1\t# generated\\\nother==2\n", 1),
        (f"demo==1 \\\n    --hash={HASH} # via x \\\n    --hash={HASH}\n", 2),
    ],
    ids=["pin", "tab", "hash"],
)
def test_inline_comment_before_a_continuation_is_refused(
    tmp_path: Path, content: str, line: int
) -> None:
    """pip joins the next line into the comment; the extractor would read it as a pin."""
    path = tmp_path / "requirements.txt"
    message = rf"requirements\.txt:{line}: unsupported requirement continuation after an inline"
    with pytest.raises(osv_locks.ScanError, match=message):
        osv_locks.requirement_pins(content, path)


@pytest.mark.parametrize(
    "content",
    [
        "# note \\\ndemo==1\n",
        "#a #b \\\ndemo==1\n",
        "  # note \\\ndemo==1\n",
        "demo==1 # note\n",
        f"demo==1 \\\n    --hash={HASH}\n",
    ],
    ids=["comment", "comment-with-hash-sign", "indented-comment", "inline", "continued-hash"],
)
def test_comment_lines_and_plain_continuations_stay_accepted(tmp_path: Path, content: str) -> None:
    """pip does not join a line that starts as a comment, so it ends there."""
    path = tmp_path / "requirements.txt"
    assert osv_locks.requirement_pins(content, path) == [("demo", "1")]


def test_conditional_pin_is_required(tmp_path: Path) -> None:
    """The repository's Windows-only dependency needs coverage on Linux too."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\ncolorama==0.4.6 ; sys_platform == 'win32'\n", encoding="utf-8")
    results = {path: [osv_locks.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_locks.ScanError, match="requirements.txt.*colorama"):
        osv_locks.require_coverage([osv_locks.Lockfile(path)], results)
    results[path].append(osv_locks.Package("colorama", "0.4.6", (), "PyPI"))
    osv_locks.require_coverage([osv_locks.Lockfile(path)], results)


@pytest.mark.parametrize(
    "line", ["./local", "foo @ https://example.invalid", "foo==1 ; broken marker", "foo==1 ???"]
)
def test_unreadable_requirement_refused(tmp_path: Path, line: str) -> None:
    """Unrecognized syntax must fail even when the name was reported."""
    path = tmp_path / "requirements.txt"
    path.write_text(f"foo==1\n{line}\n", encoding="utf-8")
    with pytest.raises(osv_locks.ScanError, match="requirements.txt:2"):
        results = {path: [osv_locks.Package("foo", "1", (), "PyPI")]}
        osv_locks.require_coverage([osv_locks.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "prefix"), [("yarn.lock", ""), ("requirements.txt", "yarn.lock:")]
)
def test_unsupported_lock_format(tmp_path: Path, name: str, prefix: str) -> None:
    """One clean result cannot establish coverage without an independent parser."""
    path = tmp_path / name
    path.write_bytes(b'clean@1:\n  version "1"\nmissed@2:\n  version "2"\n')
    lockfile = osv_locks.Lockfile.parse(f"{prefix}{path}")
    results = {path: [osv_locks.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_locks.ScanError, match=rf"{re.escape(name)}: unsupported.*yarn\.lock"):
        osv_locks.require_coverage([lockfile], results)


def test_unsupported_parser_with_precomputed_pins(tmp_path: Path) -> None:
    """The report check must also refuse a format missing from precomputed pins."""
    path = tmp_path / "requirements.txt"
    lockfile = osv_locks.Lockfile(path, "pnpm-lock.yaml")
    results = {path: [osv_locks.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(
        osv_locks.ScanError, match=r"requirements\.txt: unsupported.*pnpm-lock\.yaml"
    ):
        osv_locks.require_coverage([lockfile], results, expected={})


def test_oversized_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse an over-limit lock instead of checking a prefix."""
    path = lock(tmp_path, "requirements.txt", "1")
    monkeypatch.setattr(osv_locks, "MAX_LOCK_BYTES", 1, raising=False)
    results = {path: [osv_locks.Package("certifi", "1", (), "PyPI")]}
    with pytest.raises(osv_locks.ScanError, match="requirements.txt.*bytes"):
        osv_locks.require_coverage([osv_locks.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("1.0+cpu", "local"),
        ("1.0garbage", "PEP 440"),
    ],
)
def test_requirement_spelling(tmp_path: Path, version: str, reason: str) -> None:
    """Refuse invalid and local versions with the offending pin."""
    path = lock(tmp_path, "requirements.txt", version)
    message = rf"requirements.txt:1.*certifi.*{re.escape(version)}.*{re.escape(reason)}"
    with pytest.raises(osv_locks.ScanError, match=message):
        osv_locks.expected_pins([osv_locks.Lockfile(path)])


# Pinned from the single PUBLIC_VERSION pattern before it was split in two (PR 314).
PUBLIC_VERSIONS = [
    ("1", True, "1"),
    ("1.0", True, "1"),
    ("01.002.0", True, "1.2"),
    ("v1.0", True, "1"),
    ("V2", True, "2"),
    ("1!2.0", True, "1!2"),
    ("0!1", True, "1"),
    ("1.0a1", True, "1a1"),
    ("1.0A", True, "1a0"),
    ("1.0alpha", True, "1a0"),
    ("1.0.beta.2", True, "1b2"),
    ("1.0-b-3", True, "1b3"),
    ("1.0c1", True, "1rc1"),
    ("1.0pre", True, "1rc0"),
    ("1.0preview4", True, "1rc4"),
    ("1.0rc", True, "1rc0"),
    ("1.0RC_7", True, "1rc7"),
    ("1.0-1", True, "1.post1"),
    ("1.0-0", True, "1.post0"),
    ("1.0post", True, "1.post0"),
    ("1.0.post2", True, "1.post2"),
    ("1.0_rev3", True, "1.post3"),
    ("1.0r", True, "1.post0"),
    ("1.0dev", True, "1.dev0"),
    ("1.0.dev0", True, "1.dev0"),
    ("1.0-dev_5", True, "1.dev5"),
    ("1.0a1.post2.dev3", True, "1a1.post2.dev3"),
    ("1.0rc1-1", True, "1rc1.post1"),
    ("1.0rc1-1.dev2", True, "1rc1.post1.dev2"),
    ("2026.7.22", True, "2026.7.22"),
    ("", False, ""),
    ("v", False, "v"),
    ("1.", False, "1."),
    (".1", False, ".1"),
    ("1..0", False, "1..0"),
    ("1.0+local", False, "1.0+local"),
    ("1.0-", False, "1.0-"),
    ("1.0--1", False, "1.0--1"),
    ("1.0a1a2", False, "1.0a1a2"),
    ("1.0dev1dev2", False, "1.0dev1dev2"),
    ("1.0post1post2", False, "1.0post1post2"),
    ("1!", False, "1!"),
    ("!1", False, "!1"),
    ("1.0 ", False, "1"),
    ("a1.0", False, "a1.0"),
    ("1.0_", False, "1.0_"),
    ("1.0.x", False, "1.0.x"),
    ("vv1", False, "vv1"),
    ("1.0-a", True, "1a0"),
    ("1-1-1", False, "1-1-1"),
    ("1.0.post-1", True, "1.post1"),
    ("1.0rc.", True, "1rc0"),
    ("1.0dev.", True, "1.dev0"),
    ("1_0", False, "1_0"),
    ("1-0", True, "1.post0"),
]


@pytest.mark.parametrize(("version", "public", "key"), PUBLIC_VERSIONS)
def test_public_version_keeps_the_single_pattern_results(
    version: str, public: bool, key: str
) -> None:
    """The release and suffix patterns accept and normalize exactly what one pattern did."""
    assert (osv_locks.public_version(version) is not None) == public
    assert osv_locks.version_key(version) == key


@pytest.mark.parametrize(
    "line",
    ["demo[a,,b]==1", "demo[ a]==1", "demo[a ]==1", "demo[]==1", "demo[a,-b]==1", "demo[a b]==1"],
)
def test_malformed_extras_are_refused(tmp_path: Path, line: str) -> None:
    """Extras keep the list grammar: names, commas, blanks only after a comma."""
    with pytest.raises(
        osv_locks.ScanError, match="requirements.txt:1: unsupported requirement syntax"
    ):
        osv_locks.requirement_pins(line + "\n", tmp_path / "requirements.txt")


@pytest.mark.parametrize("line", ["demo[a]==1", "demo[a, b]==1", "demo[a,\tb.c-d_e]==1"])
def test_well_formed_extras_are_accepted(tmp_path: Path, line: str) -> None:
    """Extras with blanks after commas and dotted names still pass."""
    assert osv_locks.requirement_pins(line + "\n", tmp_path / "requirements.txt") == [("demo", "1")]
