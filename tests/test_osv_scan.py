# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay OSV configuration, downloads, scan output, and the planted self-test."""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import json
import re
import shutil
import signal
import sys
import zipfile
from contextlib import chdir
from email.message import Message
from pathlib import Path

import osv_scan
import pytest
from conftest import ROOT, Tree

TODAY = datetime.date(2026, 11, 23)
ENTRY = """\
[[IgnoredVulns]]
id = "PYSEC-2026-4320"
ignoreUntil = 2026-11-24
reason = "category B: planted"
"""
URL = "https://osv-vulnerabilities.storage.googleapis.com"
SCANNER = """\
import json
import sys
import tomllib
from pathlib import Path

args = sys.argv[1:]
assert args[:3] == ["scan", "source", "--offline"]
assert "--all-packages" in args
assert args[args.index("--format") + 1] == "json"
config = Path(args[args.index("--config") + 1]).read_text()
output = Path(args[args.index("--output-file") + 1])
locks = [Path(args[i + 1].split(":")[-1]) for i, arg in enumerate(args) if arg == "-L"]
results = []
rc = RC
for lock in locks:
    version = lock.read_text().strip().removeprefix("certifi==")
    if lock.name == "poetry.lock":
        version = tomllib.loads(version)["package"][0]["version"]
    if not version:
        continue
    red = version == "2026.7.22" and "ignoreUntil" not in config and not FALSE_GREEN
    if red and rc == 0 and not INCONSISTENT:
        rc = 1
    ids = [{"id": "PYSEC-2026-4320"}, {"id": "GHSA-6q48-6c7w-9gw2"}] if red else []
    results.append({
        "source": {"path": str(lock.resolve()), "type": "lockfile"},
        "packages": [{
            "package": {"name": "certifi", "version": version, "ecosystem": "PyPI"},
            "vulnerabilities": ids,
        }],
    })
output.write_text("{" if BROKEN else json.dumps({"results": results}))
sys.exit(rc)
"""


def test_valid_config_and_boundaries() -> None:
    """Tomorrow and the category limit are both valid."""
    for day in ("2026-11-24", "2026-11-26"):
        osv_scan.validate_config(ENTRY.replace("2026-11-24", day).encode(), TODAY)
    osv_scan.validate_config(
        ENTRY.replace("PYSEC-2026-4320", "GHSA-6q48-6c7w-9gw2").encode(), TODAY
    )
    osv_scan.validate_config(b"", TODAY)


@pytest.mark.parametrize("day", ["2026-11-22", "2026-11-23"])
def test_scanner_expiry(day: str) -> None:
    """The first inactive day cannot be today or earlier."""
    with pytest.raises(osv_scan.ScanError, match=f"scanner.*expired.*{day}"):
        osv_scan.validate_config(ENTRY.replace("2026-11-24", day).encode(), TODAY)


@pytest.mark.parametrize("ident", ["", "PYSEC-1,GHSA-2", "PYSEC-1 GHSA-2", "bad", "GHSA-"])
def test_one_advisory_per_exception(ident: str) -> None:
    """Reject missing, malformed and bundled advisory identifiers."""
    with pytest.raises(osv_scan.ScanError, match="id must be"):
        osv_scan.validate_config(ENTRY.replace("PYSEC-2026-4320", ident).encode(), TODAY)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(
            ENTRY.replace("ignoreUntil = 2026-11-24\n", ""),
            "entry 1.*PYSEC-2026-4320.*ignoreUntil",
            id="missing-date",
        ),
        pytest.param(ENTRY.replace("11-24", "11-24T00:00:00"), "TOML local date", id="datetime"),
        pytest.param(ENTRY.replace("2026-11-24", '"2026-11-24"'), "TOML local date", id="string"),
        pytest.param("enabled = true\n" + ENTRY, "enabled", id="unknown-top-key"),
        pytest.param(ENTRY + "enabled = true\n", "entry 1.*enabled", id="unknown-entry-key"),
        pytest.param(ENTRY + ENTRY, "entry 2.*duplicate id", id="duplicate-id"),
        pytest.param(ENTRY.replace("category B", "category X"), "category", id="bad-category"),
        pytest.param(ENTRY.replace("11-24", "11-22"), "expired on 2026-11-22", id="expired"),
        pytest.param(ENTRY.replace("11-24", "11-27"), "more than 3 days ahead", id="too-far"),
        pytest.param(ENTRY.replace("PYSEC-2026-4320", "  "), "non-empty", id="empty-id"),
        pytest.param(ENTRY.replace("B: planted", "B:  "), "category", id="empty-reason"),
        pytest.param("IgnoredVulns = true\n", "array of tables", id="non-array"),
        pytest.param("[[", "TOML", id="malformed-toml"),
    ],
)
def test_refuses_bad_config(text: str, error: str) -> None:
    with pytest.raises(osv_scan.ScanError, match=error):
        osv_scan.validate_config(text.encode(), TODAY)


def stub(
    tmp_path: Path,
    rc: int = 0,
    *,
    broken: bool = False,
    false_green: bool = False,
    inconsistent: bool = False,
) -> Path:
    path = tmp_path / "scanner"
    settings = (
        f"RC = {rc}\nBROKEN = {broken}\nFALSE_GREEN = {false_green}\n"
        f"INCONSISTENT = {inconsistent}\n"
    )
    path.write_text(f"#!{sys.executable}\n" + settings + SCANNER, encoding="utf-8")
    path.chmod(0o700)
    return path


def lock(tmp_path: Path, name: str, version: str = "") -> Path:
    path = tmp_path / name
    path.write_text(f"certifi=={version}\n" if version else "", encoding="utf-8")
    return path


def scan(scanner: Path, config: Path, *locks: Path) -> int:
    """Run stub scans inside an isolated checkout, independent of the host index."""
    Tree(scanner.parent).git("init")
    with chdir(scanner.parent):
        return osv_scan.scan(
            scanner, scanner.parent, config, [f"requirements.txt:{path}" for path in locks], TODAY
        )


@pytest.fixture
def checkout(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> Tree:
    """Start with one tracked requirements file in the caller's working directory."""
    tree.git("init")
    tree.write({"requirements/tools.txt": "certifi==2026.10.19\n"})
    tree.git("add", "requirements/tools.txt")
    monkeypatch.chdir(tree.root)
    return tree


def test_unlisted_poetry_lock_blocks_scan(checkout: Tree) -> None:
    """Refuse an omitted tracked lock before invoking the scanner, then accept both."""
    checkout.write({"poetry.lock": '[[package]]\nname="certifi"\nversion="2026.10.19"\n'})
    checkout.git("add", "poetry.lock")
    locks = ["requirements.txt:./requirements/tools.txt"]
    config = Path("absent.toml")
    with pytest.raises(osv_scan.ScanError, match=r"unlisted.*poetry\.lock"):
        osv_scan.scan(Path("missing-scanner"), checkout.root, config, locks, TODAY)
    locks.append("poetry.lock")
    assert osv_scan.scan(stub(checkout.root), checkout.root, config, locks, TODAY) == 0


def test_tracked_lock_without_parser_stays_visible(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing parser support must never remove a tracked name from discovery."""
    checkout.write({"nested/poetry.lock": '[[package]]\nname="demo"\nversion="1"\n'})
    checkout.git("add", "nested/poetry.lock")
    monkeypatch.setattr(osv_scan, "SUPPORTED_LOCKS", osv_scan.SUPPORTED_LOCKS - {"poetry.lock"})
    locks = ["requirements/tools.txt"]
    with pytest.raises(osv_scan.ScanError, match=r"nested/poetry\.lock"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)


def test_listed_tracked_unsupported_lock(checkout: Tree) -> None:
    """Listing an unsupported tracked file cannot make a partial scan pass."""
    checkout.write({"web/yarn.lock": 'demo@1:\n  version "1"\n'})
    checkout.git("add", "web/yarn.lock")
    locks = ["requirements/tools.txt", "web/yarn.lock"]
    with pytest.raises(osv_scan.ScanError, match=r"web/yarn\.lock: unsupported.*yarn\.lock"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)


def test_empty_list_names_omitted_locks(checkout: Tree) -> None:
    """Name omissions even when the caller supplied an empty array."""
    with pytest.raises(osv_scan.ScanError, match=r"unlisted.*requirements/tools\.txt"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), [], TODAY)


def test_empty_list_without_tracked_locks(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty checkout still needs at least one explicit scan target."""
    tree.git("init")
    monkeypatch.chdir(tree.root)
    with pytest.raises(osv_scan.ScanError, match="expected 1 to"):
        osv_scan.scan(stub(tree.root), tree.root, Path("absent.toml"), [], TODAY)


def test_tracked_lock_names_and_vendored_paths(checkout: Tree) -> None:
    """Report every omission, keeping embedded newlines inside a single Git path."""
    paths = (
        "vendor/lib/Cargo.lock",
        "third_party/app/package-lock.json",
        "nested/Pipfile.lock",
        "composer.lock",
        "npm-shrinkwrap.json",
        "packages.lock.json",
        "uv.lock",
        "pdm.lock",
        "pylock.toml",
        "pylock.dev.toml",
        "app/requirements.txt",
        "app/requirements-dev.txt",
        "app/requirements/test group/linux.txt",
        "line\nbreak/poetry.lock",
    )
    checkout.write(dict.fromkeys(paths, "planted"))
    checkout.git("add", "--", *paths)
    locks = ["requirements.txt:requirements/tools.txt"]
    with pytest.raises(osv_scan.ScanError, match="unlisted") as caught:
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)
    for path in paths:
        assert repr(path) in str(caught.value)


def test_tracked_file_limit_and_non_locks(checkout: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count all tracked paths, excluding untracked locks and unpinned inputs from coverage."""
    checkout.write({"requirements/tools.in": "certifi", "notes.txt": "", "poetry.lock": ""})
    checkout.git("add", "requirements/tools.in", "notes.txt")
    scanner = stub(checkout.root)
    locks = ["requirements.txt:requirements/tools.txt"]
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_FILES", 3, raising=False)
    assert osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY) == 0
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_FILES", 2)
    with pytest.raises(osv_scan.ScanError, match="3 tracked files.*2"):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY)


def test_git_listing_size_limit(checkout: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Include the NUL terminator in the byte budget and never accept a truncated list."""
    size = len(b"requirements/tools.txt\0")
    scanner = stub(checkout.root)
    locks = ["requirements.txt:requirements/tools.txt"]
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_BYTES", size, raising=False)
    assert osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY) == 0
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_BYTES", size - 1)
    with pytest.raises(osv_scan.ScanError, match="git ls-files.*bytes"):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY)


def test_missing_repository_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Failure to enumerate the checkout cannot yield a passing scan."""
    monkeypatch.chdir(tmp_path)
    lock(tmp_path, "requirements.txt", "2026.10.19")
    with pytest.raises(osv_scan.ScanError, match="git ls-files"):
        osv_scan.scan(stub(tmp_path), tmp_path, Path("absent.toml"), ["requirements.txt"], TODAY)


def test_all_listed_files_are_scanned(tmp_path: Path) -> None:
    first = lock(tmp_path, "first lock.txt", "2026.10.19")
    second = lock(tmp_path, "second.txt", "2026.10.19")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", first, second) == 0


@pytest.mark.parametrize(
    ("name", "parser"), [("dev-requirements.txt", ""), ("custom.lock", "requirements.txt")]
)
def test_mixed_requirements_missing_package(tmp_path: Path, name: str, parser: str) -> None:
    """A clean pin and a certifi result in another file cannot hide a skipped pin."""
    mixed = tmp_path / name
    mixed.write_text("clean==1\ncertifi==2026.7.22\n", encoding="utf-8")
    other = lock(tmp_path, "requirements.txt", "2026.10.19")
    results = {
        mixed: [osv_scan.Package("clean", "1", ())],
        other: [osv_scan.Package("certifi", "2026.10.19", ())],
    }
    with pytest.raises(osv_scan.ScanError, match=rf"{name}.*certifi"):
        locks = [osv_scan.Lockfile(mixed, parser), osv_scan.Lockfile(other)]
        osv_scan.require_coverage(locks, results)


def test_requirements_paths_share_discovery_and_parsing(checkout: Tree) -> None:
    """Discover each path and check its version even without a parser prefix."""
    names = ("dev-requirements.txt", "requirements-dev.txt", "requirements/x.txt")
    checkout.write(dict.fromkeys(names, "demo==1\n"))
    checkout.git("add", "--", *names)
    with pytest.raises(osv_scan.ScanError, match="unlisted") as caught:
        osv_scan.require_listed_locks([osv_scan.Lockfile(checkout.root / "requirements/tools.txt")])
    for name in names:
        assert name in str(caught.value)
        path = checkout.root / name
        assert osv_scan.lock_format(osv_scan.Lockfile(path)) == "requirements.txt"
        assert osv_scan.Lockfile(path).argument() == f"requirements.txt:{path}"
        with pytest.raises(osv_scan.ScanError, match="demo"):
            osv_scan.require_coverage(
                [osv_scan.Lockfile(path)], {path: [osv_scan.Package("demo", "2", ())]}
            )


@pytest.mark.parametrize(
    "line",
    [
        "--requirement deps.txt",
        "-r deps.txt",
        "-c constraints.txt",
        "-e ./local",
        "--index-url https://example.invalid",
        "--require-hashes",
        "--hash=sha256:abcd",
        "foo (==2)",
        "foo>=2",
        "https://example.invalid/foo.whl",
        "./local",
        "foo==2 ; os_name == '${NAME}'",
        "foo==2 \\",
        "foo==2 \\\n    --hash=bad",
        "foo==2 \\\nbar==3",
        "foo==2\\\n--hash=sha256:abcd",
    ],
)
def test_refuse_before_extraction(checkout: Tree, line: str) -> None:
    """Reject options and malformed continuations before the scanner can follow includes."""
    checkout.write({"requirements/tools.txt": f"clean==1\n{line}\n"})
    number = 3 if "\n" in line else 2
    with pytest.raises(osv_scan.ScanError, match=rf"tools\.txt:{number}: unsupported requirement"):
        osv_scan.scan(
            Path("missing-scanner"),
            checkout.root,
            Path("absent.toml"),
            ["requirements.txt:requirements/tools.txt"],
            TODAY,
        )


@pytest.mark.parametrize(
    "separator", ["\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
)
def test_non_lf_requirement_break(tmp_path: Path, separator: str) -> None:
    """Check physical lines before a comment can hide a second pin."""
    path = tmp_path / "requirements.txt"
    suffix = "" if separator == "\r\n" else "certifi==2026.7.22\n"
    path.write_bytes(f"clean==1\n# comment{separator}{suffix}".encode())
    results = {path: [osv_scan.Package("clean", "1", ())]}
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:2: .*LF"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("poetry.lock", '[[package]]\nname="clean"\r\nversion="1"\n'),
        ("composer.lock", '{\n"packages":[{"name":"clean","version":"1"}]\r}'),
    ],
)
def test_non_lf_structured_lock(tmp_path: Path, name: str, content: str) -> None:
    """Refuse non-LF separators even when the TOML or JSON reader accepts them."""
    path = tmp_path / name
    path.write_bytes(content.encode())
    results = {path: [osv_scan.Package("clean", "1", ())]}
    with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(name)}:2: .*LF"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_included_requirements_cannot_hide_behind_clean_pin(tmp_path: Path) -> None:
    """Even a matching report for the first pin cannot cover an ignored include."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\n--requirement deps.txt\n", encoding="utf-8")
    (tmp_path / "deps.txt").write_text("certifi==2026.7.22\n", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:2: unsupported requirement"):
        osv_scan.require_coverage(
            [osv_scan.Lockfile(path)], {path: [osv_scan.Package("clean", "1", ())]}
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
    locks = [osv_scan.Lockfile(path)]
    path.write_text("Demo_Pkg[a,b]==1 ; python_version < '3.12'\ndemo.pkg==2\n", encoding="utf-8")
    both = [osv_scan.Package("demo-pkg", v, ()) for v in ("2", "1")]
    osv_scan.require_coverage(locks, {path: both})
    path.write_text("".join(f"Demo_Pkg=={v}\n" for v in pins), encoding="utf-8")
    packages = [osv_scan.Package("demo-pkg", v, ()) for v in reported]
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*demo-pkg"):
        osv_scan.require_coverage(locks, {path: packages})


@pytest.mark.parametrize(
    ("name", "content"),
    [
        *[
            (kind, '[[package]]\nname="demo"\nversion="1"')
            for kind in ("uv.lock", "Cargo.lock", "poetry.lock", "pdm.lock")
        ],
        ("pylock.dev.toml", '[[packages]]\nname="demo"\nversion="1"'),
        ("Pipfile.lock", '{"develop":{"demo":{"version":"==1"}}}'),
        ("composer.lock", '{"packages":[],"packages-dev":[{"name":"demo","version":"1"}]}'),
        ("package-lock.json", '{"packages":{"node_modules/demo":{"version":"1"}}}'),
        ("npm-shrinkwrap.json", '{"dependencies":{"alias":{"version":"npm:demo@1"}}}'),
        ("packages.lock.json", '{"dependencies":{"net8.0":{"DEMO":{"resolved":"1"}}}}'),
    ],
)
def test_structured_versions(tmp_path: Path, name: str, content: str) -> None:
    """A correct name cannot compensate for a different version in any supported format."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    locks = [osv_scan.Lockfile(path)]
    osv_scan.require_coverage(locks, {path: [osv_scan.Package("demo", "1", ())]})
    with pytest.raises(osv_scan.ScanError, match=rf"{name}.*demo.*1"):
        osv_scan.require_coverage(locks, {path: [osv_scan.Package("demo", "2", ())]})


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("Pipfile.lock", '{"default":{"demo":{"version":">=1"}}}'),
        ("uv.lock", '[[package]]\nname="demo"'),
        ("pylock.toml", '[[packages]]\nname="demo"\nversion=1'),
        ("package-lock.json", '{"dependencies":{"demo":{"version":"npm:demo@"}}}'),
    ],
)
def test_missing_exact_version(tmp_path: Path, name: str, content: str) -> None:
    """Refuse unreadable versions even when the scanner supplies a version."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=name):
        osv_scan.require_coverage(
            [osv_scan.Lockfile(path)], {path: [osv_scan.Package("demo", "1", ())]}
        )


def test_missing_source_names_the_pin(tmp_path: Path) -> None:
    """Include the missing declaration even for a wholly absent result."""
    path = lock(tmp_path, "requirements.txt", "2026.7.22")
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*certifi"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], {})


def test_requirements_normalization(tmp_path: Path) -> None:
    """Match normalized names, extras, comments and uv's continued hashes."""
    path = tmp_path / "requirements.txt"
    path.write_text(
        "\n  # comment\nFoo._-Bar[extra]==1 \\\n    --hash=sha256:abcd\nother == 2  # via foo\n",
        encoding="utf-8",
    )
    packages = [osv_scan.Package("foo-bar", "1", ()), osv_scan.Package("OTHER", "2", ())]
    osv_scan.require_coverage([osv_scan.Lockfile(path)], {path: packages})


def test_conditional_pin_is_required(tmp_path: Path) -> None:
    """The repository's Windows-only dependency needs coverage on Linux too."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\ncolorama==0.4.6 ; sys_platform == 'win32'\n", encoding="utf-8")
    results = {path: [osv_scan.Package("clean", "1", ())]}
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*colorama"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)
    results[path].append(osv_scan.Package("colorama", "0.4.6", ()))
    osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    "line", ["./local", "foo @ https://example.invalid", "foo==1 ; broken marker", "foo==1 ???"]
)
def test_unreadable_requirement_refused(tmp_path: Path, line: str) -> None:
    """Unrecognized syntax must fail even when the name was reported."""
    path = tmp_path / "requirements.txt"
    path.write_text(f"foo==1\n{line}\n", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match="requirements.txt:2"):
        results = {path: [osv_scan.Package("foo", "1", ())]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("uv.lock", '[[package]]\nname="missed"\nversion="1"'),
        ("Cargo.lock", '[[package]]\nname="missed"\nversion="1"'),
        ("poetry.lock", '[[package]]\nname="missed"\nversion="1"'),
        ("pdm.lock", '[[package]]\nname="missed"\nversion="1"'),
        ("pylock.dev.toml", '[[packages]]\nname="missed"\nversion="1"'),
        ("Pipfile.lock", '{"default": {}, "develop": {"missed": {"version":"==1"}}}'),
        (
            "composer.lock",
            '{"packages": [], "packages-dev": [{"name": "vendor/missed","version":"1"}]}',
        ),
        ("package-lock.json", '{"packages":{"":{}, "node_modules/@scope/missed":{"version":"1"}}}'),
        (
            "npm-shrinkwrap.json",
            '{"packages":{"node_modules/alias":{"name":"missed","version":"1"}}}',
        ),
        ("packages.lock.json", '{"dependencies":{"net8.0":{"missed":{"resolved":"1"}}}}'),
        (
            "package-lock.json",
            '{"dependencies":{"foo":{"version":"1","dependencies":{"missed":{"version":"1"}}}}}',
        ),
    ],
)
def test_structured_lock_missing_package(tmp_path: Path, name: str, content: str) -> None:
    """Read package pins independently from standard TOML and JSON lock tables."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=rf"{name}.*missed"):
        results = {path: [osv_scan.Package("foo", "1", ())]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_lock_parser_override_and_virtual_root(tmp_path: Path) -> None:
    """Honor explicit parser names and exclude uv's virtual project root."""
    path = tmp_path / "requirements.txt"
    path.write_text(
        '[[package]]\nname="root"\nsource={virtual="."}\n[[package]]\nname="foo_bar"\nversion="1"\n',
        encoding="utf-8",
    )
    results = {path: [osv_scan.Package("foo-bar", "1", ())]}
    osv_scan.require_coverage([osv_scan.Lockfile(path, "uv.lock")], results)


@pytest.mark.parametrize(
    ("name", "prefix"), [("yarn.lock", ""), ("requirements.txt", "yarn.lock:")]
)
def test_unsupported_lock_format(tmp_path: Path, name: str, prefix: str) -> None:
    """One clean result cannot establish coverage without an independent parser."""
    path = tmp_path / name
    path.write_bytes(b'clean@1:\n  version "1"\nmissed@2:\n  version "2"\n')
    lockfile = osv_scan.Lockfile.parse(f"{prefix}{path}")
    results = {path: [osv_scan.Package("clean", "1", ())]}
    with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(name)}: unsupported.*yarn\.lock"):
        osv_scan.require_coverage([lockfile], results)


def test_unsupported_parser_with_precomputed_pins(tmp_path: Path) -> None:
    """The report check must also refuse a format missing from precomputed pins."""
    path = tmp_path / "requirements.txt"
    lockfile = osv_scan.Lockfile(path, "pnpm-lock.yaml")
    results = {path: [osv_scan.Package("clean", "1", ())]}
    with pytest.raises(
        osv_scan.ScanError, match=r"requirements\.txt: unsupported.*pnpm-lock\.yaml"
    ):
        osv_scan.require_coverage([lockfile], results, expected={})


@pytest.mark.parametrize("name", ["poetry.lock", "composer.lock"])
def test_malformed_lock_refused(tmp_path: Path, name: str) -> None:
    """An unreadable package table cannot fall back to per-file coverage."""
    path = tmp_path / name
    path.write_text("[", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=name):
        results = {path: [osv_scan.Package("foo", "1", ())]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_oversized_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse an over-limit lock instead of checking a prefix."""
    path = lock(tmp_path, "requirements.txt", "1")
    monkeypatch.setattr(osv_scan, "MAX_LOCK_BYTES", 1, raising=False)
    results = {path: [osv_scan.Package("certifi", "1", ())]}
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*bytes"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_rc_zero_cannot_hide_a_missing_lock(tmp_path: Path) -> None:
    first = lock(tmp_path, "green.txt", "2026.10.19")
    second = lock(tmp_path, "empty.txt")
    with pytest.raises(osv_scan.ScanError, match="no packages.*empty.txt"):
        scan(stub(tmp_path), tmp_path / "absent.toml", first, second)


def test_rc_one_reports_each_vulnerable_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    red = lock(tmp_path, "red.txt", "2026.7.22")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", red) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "certifi 2026.7.22" in lines[0]
    assert "PYSEC-2026-4320" in lines[0] and "GHSA-6q48-6c7w-9gw2" in lines[0]


def test_zero_exit_with_a_reported_vulnerability_is_refused(tmp_path: Path) -> None:
    red = lock(tmp_path, "red.txt", "2026.7.22")
    with pytest.raises(osv_scan.ScanError, match="exit 0 disagrees"):
        scan(stub(tmp_path, inconsistent=True), tmp_path / "absent.toml", red)


@pytest.mark.parametrize("rc", [127, 128])
def test_scanner_setup_failures_are_refused(tmp_path: Path, rc: int) -> None:
    green = lock(tmp_path, "green.txt", "2026.10.19")
    with pytest.raises(osv_scan.ScanError, match=f"exit {rc}"):
        scan(stub(tmp_path, rc), tmp_path / "absent.toml", green)


def test_unreadable_report_is_refused(tmp_path: Path) -> None:
    green = lock(tmp_path, "green.txt", "2026.10.19")
    with pytest.raises(osv_scan.ScanError, match="JSON"):
        scan(stub(tmp_path, broken=True), tmp_path / "absent.toml", green)


def test_caller_config_is_validated_even_in_direct_scan(tmp_path: Path) -> None:
    config = tmp_path / "osv-scanner.toml"
    config.write_text(ENTRY.replace("category B", "category X"), encoding="utf-8")
    red = lock(tmp_path, "red.txt", "2026.7.22")
    with pytest.raises(osv_scan.ScanError, match="category"):
        scan(tmp_path / "missing-scanner", config, red)


def test_dangling_config_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "osv-scanner.toml"
    config.symlink_to("absent.toml")
    with pytest.raises(osv_scan.ScanError, match="osv-scanner.toml.*dangling symlink"):
        osv_scan.check_config(config, TODAY)


def archive(member: bool = True, *, extra: bytes | None = None) -> bytes:
    """Make a stable ZIP with an optional second advisory."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        if member:
            info = zipfile.ZipInfo("OSV.json")
            info.create_system = 3
            zipped.writestr(info, '{"id":"OSV-1"}')
        if extra is not None:
            zipped.writestr("extra.json", extra)
    return data.getvalue()


def fetch(
    cache: Path, data: bytes, url: str = URL, *, hashes: tuple[str, ...] | None = None
) -> list[str]:
    """Serve local bytes and HTTP response headers without network access."""
    calls = []

    def open_database(address: str, *, timeout: float) -> io.BytesIO:
        """Return the requested integrity headers or a correct MD5 by default."""
        assert timeout == 300
        calls.append(address)
        response = io.BytesIO(data)
        response.headers = Message()
        md5 = base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()
        for value in hashes if hashes is not None else (f"md5={md5}",):
            response.headers["X-Goog-Hash"] = value
        return response

    osv_scan.fetch(url, ["npm"], cache, opener=open_database)
    return calls


def test_download_adds_pypi_and_places_readable_zip(tmp_path: Path) -> None:
    data = archive()
    assert fetch(tmp_path, data) == [f"{URL}/PyPI/all.zip", f"{URL}/npm/all.zip"]
    for ecosystem in ("PyPI", "npm"):
        assert (tmp_path / "osv-scalibr" / ecosystem / "all.zip").read_bytes() == data


@pytest.mark.parametrize(
    "hashes",
    [
        ("crc32c=fkoItg==",),
        ("crc32c=fkoItg==", "md5=nc3zg0YWuLGLKJZ0lZ6QXQ=="),
        ("crc32c=fkoItg==, md5=nc3zg0YWuLGLKJZ0lZ6QXQ==",),
    ],
)
def test_storage_hash_forms(tmp_path: Path, hashes: tuple[str, ...]) -> None:
    """Check CRC32C independently computed with crcmod on the fixed ZIP fixture."""
    fetch(tmp_path, archive(), hashes=hashes)


@pytest.mark.parametrize(
    "hashes",
    [
        (),
        ("unknown=x",),
        ("md5=AAAAAAAAAAAAAAAAAAAAAA==",),
        ("crc32c=AAAAAA==", "md5=nc3zg0YWuLGLKJZ0lZ6QXQ=="),
        ("crc32c=fkoItg==, md5=bad",),
    ],
)
def test_bad_storage_hash(tmp_path: Path, hashes: tuple[str, ...]) -> None:
    """Missing or mismatched checksums must stop publication."""
    with pytest.raises(osv_scan.ScanError, match="PyPI.*x-goog-hash"):
        fetch(tmp_path, archive(), hashes=hashes)
    assert not (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").exists()


@pytest.mark.parametrize(
    "bad",
    [
        b"{",
        b"[]",
        b"{}",
        b'{"id":""}',
        b'{"id":" "}',
        b'{"id":3}',
        b'{"id":"x","v":NaN}',
        b'{"id":"x","id":"y"}',
    ],
)
def test_bad_second_advisory(tmp_path: Path, bad: bytes) -> None:
    """A usable first advisory must not conceal a malformed second one."""
    fetch(tmp_path, archive())
    with pytest.raises(osv_scan.ScanError, match="PyPI.*extra.json"):
        fetch(tmp_path, archive(extra=bad))
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == archive()


@pytest.mark.parametrize(
    ("fields", "location"),
    [
        ({"affected": {}}, "affected"),
        ({"aliases": "CVE-2026-1234"}, "aliases"),
        ({"aliases": [None]}, "aliases[0]"),
        ({"extra": 1}, "extra"),
        ({"summary": "\ud800"}, "summary"),
        ({"database_specific": {"rank": "overflow"}}, "database_specific.rank"),
        ({"database_specific": {"rank": 10**400}}, "database_specific.rank"),
        (
            {"affected": [{"ranges": [{"database_specific": []}]}]},
            "affected[0].ranges[0].database_specific",
        ),
        (
            {"affected": [{"ranges": [{"events": [{"lastAffected": "1"}]}]}]},
            "affected[0].ranges[0].events[0].lastAffected",
        ),
        ({"schemaVersion": "1.7.0"}, "schemaVersion"),
        ({"modified": "yesterday"}, "modified"),
        ({"published": "2026-02-30T00:00:00Z"}, "published"),
        ({"withdrawn": 123}, "withdrawn"),
        ({"affected": [{"package": {"name": []}}]}, "affected[0].package.name"),
        ({"affected": [{"versions": [3]}]}, "affected[0].versions[0]"),
        ({"affected": [{"ecosystem_specific": []}]}, "affected[0].ecosystem_specific"),
        ({"affected": [{"ranges": [{"events": ["1"]}]}]}, "affected[0].ranges[0].events[0]"),
        (
            {"affected": [{"ranges": [{"events": [{"fixed": 2}]}]}]},
            "affected[0].ranges[0].events[0].fixed",
        ),
        ({"affected": [{"ranges": [{"type": "semver"}]}]}, "affected[0].ranges[0].type"),
        ({"affected": [{"severity": [{"source": "other"}]}]}, "affected[0].severity[0].source"),
        ({"severity": [{"score": 5}]}, "severity[0].score"),
        ({"severity": [{"type": True}]}, "severity[0].type"),
        ({"references": [{"url": {}}]}, "references[0].url"),
        ({"references": [{"type": 2**31}]}, "references[0].type"),
        ({"credits": [{"contact": [False]}]}, "credits[0].contact[0]"),
        ({"credits": [{"unknown": None}]}, "credits[0].unknown"),
        ({"database_specific": "metadata"}, "database_specific"),
    ],
)
def test_advisory_schema(tmp_path: Path, fields: dict, location: str) -> None:
    """Reject a bad second member by filename and field path before replacing the cache."""
    good = archive(extra=json.dumps(sample_advisory()).encode())
    fetch(tmp_path, good)
    with pytest.raises(osv_scan.ScanError, match=rf"PyPI.*extra\.json.*{re.escape(location)}"):
        payload = json.dumps({"id": "OSV-1"} | fields).replace('"overflow"', "1e999")
        fetch(tmp_path, archive(extra=payload.encode()))
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == good


def sample_advisory() -> dict:
    """Exercise all nested message types, enum forms and free metadata fields."""
    severity = [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N", "source": "NVD"}]
    metadata = {"reviewed": True, "extra": [None, {"score": 4.5}]}
    affected = {
        "package": {"name": "demo", "ecosystem": "PyPI", "purl": "pkg:pypi/demo"},
        "ranges": [
            {
                "type": "ECOSYSTEM",
                "events": [{"introduced": "0"}, {"fixed": "2"}],
                "database_specific": metadata,
            }
        ],
        "versions": ["1"],
        "severity": severity,
        "ecosystem_specific": metadata,
        "database_specific": metadata,
    }
    advisory = {
        "id": "OSV-1",
        "schema_version": "1.7.0",
        "aliases": ["CVE-2026-1234"],
        "published": "2026-02-28T15:00:00+01:00",
        "modified": "2026-03-01T10:11:12.123456789Z",
        "affected": [affected],
        "severity": severity,
        "database_specific": metadata,
        "references": [{"type": "WEB", "url": "https://example.invalid"}],
        "credits": [{"type": 2, "name": "Finder", "contact": ["user@example.invalid"]}],
    }
    return advisory


def test_corrupt_member(tmp_path: Path) -> None:
    """Recompute the download checksum but leave the second ZIP member's CRC stale."""
    broken = archive(extra=b'{"id":"OSV-2"}').replace(b"OSV-2", b"OSV-3")
    with pytest.raises(osv_scan.ScanError, match="PyPI.*extra.json"):
        fetch(tmp_path, broken)


def test_member_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept one member at the limit and refuse a second one."""
    monkeypatch.setattr(osv_scan, "MAX_MEMBERS", 1, raising=False)
    fetch(tmp_path, archive())
    with pytest.raises(osv_scan.ScanError, match="members"):
        fetch(tmp_path, archive(extra=b'{"id":"OSV-2"}'))


def test_member_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept an exact size and reject a member above the uncompressed limit."""
    monkeypatch.setattr(osv_scan, "MAX_MEMBER_BYTES", len(b'{"id":"OSV-1"}'), raising=False)
    fetch(tmp_path, archive())
    monkeypatch.setattr(osv_scan, "MAX_MEMBER_BYTES", 1)
    with pytest.raises(osv_scan.ScanError, match="OSV.json.*bytes"):
        fetch(tmp_path, archive())


def test_unusable_database_ecosystem(tmp_path: Path) -> None:
    """A direct database fetch must reject an unsafe cache path before opening it."""
    with pytest.raises(osv_scan.ScanError, match="ecosystem"):
        osv_scan.fetch_database(URL, "../escape", tmp_path, lambda *a, **kw: io.BytesIO(archive()))
    assert not (tmp_path / "escape").exists()


def test_member_invisible_to_scanner(tmp_path: Path) -> None:
    """OSV's local reader skips members without a .json suffix."""
    data = archive().replace(b"OSV.json", b"OSV.text")
    with pytest.raises(osv_scan.ScanError, match="OSV.text"):
        fetch(tmp_path, data)


def test_compression_unreadable_by_scanner(tmp_path: Path) -> None:
    """Python reads bzip2 ZIP members that the scanner's Go reader skips."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_BZIP2) as zipped:
        zipped.writestr("OSV.json", '{"id":"OSV-1"}')
    with pytest.raises(osv_scan.ScanError, match="OSV.json.*compression"):
        fetch(tmp_path, data.getvalue())


@pytest.fixture
def offline_scanner(tmp_path: Path) -> Path:
    """Use a local scanner with a synthetic database and no downloads."""
    binary = shutil.which("osv-scanner")
    if binary is None:
        pytest.skip("local OSV-Scanner unavailable")
    affected = {"package": {"name": "certifi", "ecosystem": "PyPI"}, "versions": ["2026.7.22"]}
    advisory = {"id": "PYSEC-2026-4320", "affected": [affected]}
    fetch(tmp_path, archive(extra=json.dumps(advisory).encode()))
    return Path(binary)


def test_offline_scanner_expiry(tmp_path: Path, offline_scanner: Path) -> None:
    """Exercise both dates with a local scanner and a synthetic offline advisory."""
    today = datetime.date.today()
    for offset, expected in ((0, 1), (1, 0)):
        day = today + datetime.timedelta(days=offset)
        config = osv_scan.planted_exception(day, dated=True)
        rc, _ = osv_scan.planted_scan(
            offline_scanner, tmp_path, tmp_path, f"day{offset}", osv_scan.RED_VERSION, config
        )
        assert rc == expected


def test_offline_caller_locks(tmp_path: Path, offline_scanner: Path) -> None:
    """Check that the pinned scanner accounts for the caller's universal lock files."""
    locks = [f"requirements.txt:{ROOT}/requirements/{name}" for name in ("tools.txt", "fuzz.txt")]
    assert osv_scan.scan(offline_scanner, tmp_path, tmp_path / "absent.toml", locks, TODAY) == 0


def test_download_requires_https(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="HTTPS"):
        fetch(tmp_path, archive(), "http://example.invalid")


def test_redirect_does_not_reach_another_host() -> None:
    response = io.BytesIO()
    with pytest.raises(osv_scan.ScanError, match="redirect"):
        osv_scan.NoRedirect().redirect_request(None, response, 302, "", {}, "https://example.org")
    assert response.closed


def test_unknown_ecosystem_is_refused(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="ecosystem"):
        osv_scan.fetch(URL, ["unsafe"], tmp_path, opener=pytest.fail)


def test_download_size_limit_accepts_exact_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = archive()
    monkeypatch.setattr(osv_scan, "MAX_DATABASE_BYTES", len(data))
    fetch(tmp_path, data)
    with pytest.raises(osv_scan.ScanError, match="PyPI.*byte"):
        fetch(tmp_path, data + b"x")
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == data


def test_download_deadline_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter((0.0, 301.0))
    monkeypatch.setattr(osv_scan.time, "monotonic", lambda: next(ticks))
    with pytest.raises(osv_scan.ScanError, match="PyPI.*deadline"):
        fetch(tmp_path, archive())
    assert not (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").exists()


def test_download_deadline_interrupts_a_read(tmp_path: Path) -> None:
    class BlockedRead(io.BytesIO):
        def read1(self, size: int = -1) -> bytes:
            signal.raise_signal(signal.SIGALRM)
            return b""

    def opener(address: str, *, timeout: float) -> BlockedRead:
        return BlockedRead()

    with pytest.raises(osv_scan.ScanError, match="PyPI.*deadline exceeded"):
        osv_scan.fetch(URL, [], tmp_path, opener=opener)


@pytest.mark.parametrize("data", [b"not a zip", archive(False)], ids=["broken", "empty"])
def test_download_rejects_unusable_archive(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(osv_scan.ScanError, match="PyPI.*ZIP"):
        fetch(tmp_path, data)


def test_planted_self_test_passes(tmp_path: Path) -> None:
    osv_scan.self_test(stub(tmp_path), tmp_path, TODAY)


def test_planted_self_test_refuses_a_red_case_with_rc_zero(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="planted red"):
        osv_scan.self_test(stub(tmp_path, false_green=True), tmp_path, TODAY)
