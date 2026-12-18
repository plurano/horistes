# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay OSV configuration, downloads, scan output, and the planted self-test."""

from __future__ import annotations

import base64
import copy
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
import os
import sys
import zipfile
from pathlib import Path

def matches(affected, name, version):
    '''Match a synthetic listed version or exact single-release range for this package.'''
    if affected["package"]["name"] != name:
        return False
    events = [{"introduced": version}, {"last_affected": version}]
    return version in affected.get("versions", []) or any(
        r["type"] == "ECOSYSTEM" and r["events"] == events for r in affected.get("ranges", [])
    )

args = sys.argv[1:]
assert args[:3] == ["scan", "source", "--offline"]
assert "--all-packages" in args
assert args[args.index("--format") + 1] == "json"
config = Path(args[args.index("--config") + 1]).read_text()
output = Path(args[args.index("--output-file") + 1])
locks = [Path(args[i + 1].split(":")[-1]) for i, arg in enumerate(args) if arg == "-L"]
cache = Path(os.environ["OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY"])
proof = output.name == "proof.json"
assert not proof or not config
records = []
if (cache / "osv-scalibr/PyPI/all.zip").exists():
    with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as archive:
        records = [json.loads(archive.read(member)) for member in archive.infolist()]
results = []
rc = RC
for lock in locks:
    name, _, version = lock.read_text().strip().partition("==")
    if not version:
        continue
    vulnerable = (name, version) == ("certifi", "2026.7.22")
    red = vulnerable and "ignoreUntil" not in config and not FALSE_GREEN
    if red and rc == 0 and not INCONSISTENT:
        rc = 1
    ids = [{"id": "PYSEC-2026-4320"}, {"id": "GHSA-6q48-6c7w-9gw2"}] if red else []
    if red:
        ids += [{"id": a["id"]} for a in records for affected in a.get("affected", [])
                if matches(affected, name, version) and {"id": a["id"]} not in ids]
    if proof:
        ids = [{"id": a["id"]} for a in records for affected in a.get("affected", [])
               if matches(affected, name, version)]
        if ids and rc == 0:
            rc = 1
    results.append({
        "source": {"path": str(lock.resolve()), "type": "lockfile"},
        "packages": [{
            "package": {"name": name, "version": version, "ecosystem": "PyPI"},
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


@pytest.mark.parametrize("reason", ["category B: awaiting fix", "category A: interval 5 days"])
def test_valid_exception_reason(reason: str) -> None:
    """Accept both fixed and explicit category intervals."""
    osv_scan.validate_config(ENTRY.replace("category B: planted", reason).encode(), TODAY)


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
        pytest.param(ENTRY.replace("planted", "!"), "reason has no letter", id="punctuation"),
        pytest.param(ENTRY.replace("planted", "123"), "reason has no letter", id="digits"),
        pytest.param(
            ENTRY.replace("planted", "waiting, upstream"), "reason contains a comma", id="comma"
        ),
        pytest.param("IgnoredVulns = true\n", "array of tables", id="non-array"),
        pytest.param("[[", "TOML", id="malformed-toml"),
    ],
)
def test_refuses_bad_config(text: str, error: str) -> None:
    """Report the specific TOML or exception rule that failed."""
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
    """Install the scanner double and the cache read by the requirements check."""
    fetch(tmp_path, archive())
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


@pytest.mark.parametrize(
    "name",
    [
        "package-lock.json",
        "Cargo.lock",
        "uv.lock",
        "packages.lock.json",
        "custom.txt",
        "App.deps.json",
        "packages.App.lock.json",
        "pylock.dev.toml",
    ],
)
def test_listed_non_requirements(checkout: Tree, name: str) -> None:
    """Refuse each listed path before attempting extraction or reading the database."""
    path = f"nested/{name}"
    checkout.write({path: "demo==1\n"})
    checkout.git("add", path)
    with pytest.raises(
        osv_scan.ScanError, match=rf"{re.escape(path)}.*only requirements files.*315"
    ):
        osv_scan.scan(
            Path("missing"),
            checkout.root,
            Path("absent.toml"),
            ["requirements/tools.txt", path],
            TODAY,
        )


def test_discovery_scope(
    checkout: Tree, offline_scanner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Other tracked formats stay outside discovery and the job says so once."""
    names = ("App.deps.json", "packages.App.lock.json", "Cargo.lock", "yarn.lock")
    checkout.write(dict.fromkeys(names, "unread"))
    checkout.git("add", "--", *names)
    assert (
        osv_scan.scan(
            offline_scanner, checkout.root, Path("absent.toml"), ["requirements/tools.txt"], TODAY
        )
        == 0
    )
    assert (
        capsys.readouterr().out.count("Other lock formats in this repository are not scanned.") == 1
    )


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
    lockfile = osv_scan.Lockfile.parse(f"{parser}:{path}")
    with pytest.raises(
        osv_scan.ScanError, match=rf"{re.escape(name)}: unsupported.*{re.escape(parser)}"
    ):
        osv_scan.expected_pins([lockfile])
    with pytest.raises(osv_scan.ScanError, match=re.escape(parser)):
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
    assert osv_scan.declared_pins(path) == [("clean", "1")]
    path.write_bytes(header)
    with pytest.raises(osv_scan.ScanError, match=rf"requirements\.txt:{line}: .*coding"):
        osv_scan.declared_pins(path)


@pytest.mark.parametrize("header", ["", "# ordinary\n", "#coding:utf-8\n"])
def test_utf8_requirements_bom(tmp_path: Path, header: str) -> None:
    """Reject the mark before parsing a pin, comment or coding declaration."""
    path = tmp_path / "requirements.txt"
    path.write_bytes(f"\ufeff{header}clean==1\n".encode())
    message = rf"{re.escape(str(path))}:1: unsupported UTF-8 BOM"
    with pytest.raises(osv_scan.ScanError, match=message):
        osv_scan.declared_pins(path)


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-be", "utf-32-le"])
def test_wide_requirements_bom(tmp_path: Path, encoding: str) -> None:
    """All four byte orders must fail at the first line."""
    path = tmp_path / "requirements.txt"
    path.write_bytes("\ufeffclean==1\n".encode(encoding))
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:1: .*BOM"):
        osv_scan.declared_pins(path)


@pytest.mark.parametrize("reported", ["Go", None, ""])
def test_report_ecosystem(tmp_path: Path, reported: str | None) -> None:
    """Read real report fields and require each package to match its file's ecosystem."""
    name, expected = "requirements.txt", "PyPI"
    path = tmp_path / name
    path.write_text("demo==1\n", encoding="utf-8")
    report = tmp_path / "report.json"
    package = {"name": "demo", "version": "1"}
    if reported is not None:
        package["ecosystem"] = reported
    source = {"source": {"path": str(path)}, "packages": [{"package": package}]}
    report.write_text(json.dumps({"results": [source]}), encoding="utf-8")
    with pytest.raises(
        osv_scan.ScanError, match=rf"{re.escape(name)}.*demo.*ecosystem.*{re.escape(expected)}"
    ) as error:
        osv_scan.require_coverage([osv_scan.Lockfile(path)], osv_scan.read_report(report))
    assert (reported or "missing") in str(error.value)


@pytest.mark.parametrize("version", ["", None])
def test_commit_only_report_names_release(tmp_path: Path, version: str | None) -> None:
    """A commit cannot stand in for the declared release."""
    path = tmp_path / "requirements.txt"
    path.write_text("demo==1\n")
    package = {"name": "demo", "ecosystem": "PyPI", "commit": "abc"}
    if version is not None:
        package["version"] = version
    report = tmp_path / "report.json"
    source = {"source": {"path": str(path)}, "packages": [{"package": package}]}
    report.write_text(json.dumps({"results": [source]}))
    with pytest.raises(osv_scan.ScanError, match="demo.*version"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], osv_scan.read_report(report))


def test_no_extra_scanner_sources(tmp_path: Path) -> None:
    """A package from an unlisted source has no independently verified ecosystem."""
    path = tmp_path / "requirements.txt"
    path.write_text("demo==1\n", encoding="utf-8")
    report = tmp_path / "report.json"
    sources = [
        {
            "source": {"path": str(path)},
            "packages": [{"package": {"name": "demo", "version": "1", "ecosystem": "PyPI"}}],
        },
        {
            "source": {"path": str(tmp_path / "other.lock")},
            "packages": [{"package": {"name": "hidden", "version": "1", "ecosystem": "Go"}}],
        },
    ]
    report.write_text(json.dumps({"results": sources}), encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=r"other\.lock.*hidden.*Go"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], osv_scan.read_report(report))


def test_unambiguous_scanner_ecosystem(tmp_path: Path) -> None:
    """A second ecosystem key must not overwrite the first."""
    report = tmp_path / "report.json"
    report.write_text(
        '{"results":[{"source":{"path":"requirements.txt"},"packages":[{"package":'
        '{"name":"demo","version":"1","ecosystem":"Go","ecosystem":"PyPI"}}]}]}',
        encoding="utf-8",
    )
    with pytest.raises(osv_scan.ScanError, match="duplicate JSON field"):
        osv_scan.read_report(report)


def test_listed_tracked_unsupported_lock(checkout: Tree) -> None:
    """Listing an unsupported tracked file cannot make a partial scan pass."""
    checkout.write({"web/yarn.lock": 'demo@1:\n  version "1"\n'})
    checkout.git("add", "web/yarn.lock")
    locks = ["requirements/tools.txt", "web/yarn.lock"]
    with pytest.raises(osv_scan.ScanError, match=r"web/yarn\.lock: unsupported.*yarn\.lock"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)


def test_unsupported_path_with_omission(checkout: Tree) -> None:
    """Identify a wrong format even when the caller also omitted a requirements file."""
    with pytest.raises(
        osv_scan.ScanError,
        match=r"Cargo\.lock.*only requirements files.*315.*requirements/tools.txt",
    ):
        osv_scan.scan(Path("missing"), checkout.root, Path("absent.toml"), ["Cargo.lock"], TODAY)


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
        "vendor/lib/requirements.txt",
        "app/requirements.txt",
        "app/requirements-dev.txt",
        "app/requirements/test group/linux.txt",
        "line\nbreak/requirements.txt",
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


@pytest.mark.parametrize("prefix", ["", "requirements.txt:"])
@pytest.mark.parametrize(
    "path", ["link/../pins.txt", "a/../requirements.txt", "../requirements.txt"]
)
def test_parent_component_refused(tmp_path: Path, prefix: str, path: str) -> None:
    """Collapsing a symlink and its parent can substitute a clean pin."""
    with chdir(tmp_path):
        if path == "link/../pins.txt":
            Path("pkg/build").mkdir(parents=True)
            Path("link").symlink_to("pkg/build", target_is_directory=True)
            vulnerable = lock(tmp_path, "pkg/pins.txt", osv_scan.RED_VERSION)
            lock(tmp_path, "pins.txt", osv_scan.GREEN_VERSION)
            assert Path(path).samefile(vulnerable)
        with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(path)}.*\.\. component"):
            osv_scan.Lockfile.parse(prefix + path)


@pytest.mark.parametrize("prefix", ["", "requirements.txt:"])
def test_accepted_lock_paths(tmp_path: Path, prefix: str) -> None:
    """Keep symlink names, absolute paths and dots within a filename intact."""
    target = lock(tmp_path, "requirements..txt", osv_scan.RED_VERSION)
    alias = tmp_path / "requirements.txt"
    alias.symlink_to(target)
    with chdir(tmp_path):
        paths = (("./requirements.txt", alias), (target.name, target), (str(alias), alias))
        for path, expected in paths:
            listed = osv_scan.Lockfile.parse(prefix + path)
            assert listed.path == expected
            assert listed.argument() == f"requirements.txt:{expected}"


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
        mixed: [osv_scan.Package("clean", "1", (), "PyPI")],
        other: [osv_scan.Package("certifi", "2026.10.19", (), "PyPI")],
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
        assert osv_scan.is_requirements(path)
        assert osv_scan.Lockfile(path).argument() == f"requirements.txt:{path}"
        with pytest.raises(osv_scan.ScanError, match="demo"):
            osv_scan.require_coverage(
                [osv_scan.Lockfile(path)], {path: [osv_scan.Package("demo", "2", (), "PyPI")]}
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
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:2: .*LF"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_included_requirements_cannot_hide_behind_clean_pin(tmp_path: Path) -> None:
    """Even a matching report for the first pin cannot cover an ignored include."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\n--requirement deps.txt\n", encoding="utf-8")
    (tmp_path / "deps.txt").write_text("certifi==2026.7.22\n", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:2: unsupported requirement"):
        osv_scan.require_coverage(
            [osv_scan.Lockfile(path)], {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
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
    both = [osv_scan.Package("demo-pkg", v, (), "PyPI") for v in ("2", "1")]
    osv_scan.require_coverage(locks, {path: both})
    path.write_text("".join(f"Demo_Pkg=={v}\n" for v in pins), encoding="utf-8")
    packages = [osv_scan.Package("demo-pkg", v, (), "PyPI") for v in reported]
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*demo-pkg"):
        osv_scan.require_coverage(locks, {path: packages})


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
    packages = [
        osv_scan.Package("foo-bar", "1", (), "PyPI"),
        osv_scan.Package("OTHER", "2", (), "PyPI"),
    ]
    osv_scan.require_coverage([osv_scan.Lockfile(path)], {path: packages})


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
    with pytest.raises(osv_scan.ScanError, match=message):
        osv_scan.requirement_pins(content, path)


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
    assert osv_scan.requirement_pins(content, path) == [("demo", "1")]


def test_conditional_pin_is_required(tmp_path: Path) -> None:
    """The repository's Windows-only dependency needs coverage on Linux too."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\ncolorama==0.4.6 ; sys_platform == 'win32'\n", encoding="utf-8")
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*colorama"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)
    results[path].append(osv_scan.Package("colorama", "0.4.6", (), "PyPI"))
    osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    "line", ["./local", "foo @ https://example.invalid", "foo==1 ; broken marker", "foo==1 ???"]
)
def test_unreadable_requirement_refused(tmp_path: Path, line: str) -> None:
    """Unrecognized syntax must fail even when the name was reported."""
    path = tmp_path / "requirements.txt"
    path.write_text(f"foo==1\n{line}\n", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match="requirements.txt:2"):
        results = {path: [osv_scan.Package("foo", "1", (), "PyPI")]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "prefix"), [("yarn.lock", ""), ("requirements.txt", "yarn.lock:")]
)
def test_unsupported_lock_format(tmp_path: Path, name: str, prefix: str) -> None:
    """One clean result cannot establish coverage without an independent parser."""
    path = tmp_path / name
    path.write_bytes(b'clean@1:\n  version "1"\nmissed@2:\n  version "2"\n')
    lockfile = osv_scan.Lockfile.parse(f"{prefix}{path}")
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(name)}: unsupported.*yarn\.lock"):
        osv_scan.require_coverage([lockfile], results)


def test_unsupported_parser_with_precomputed_pins(tmp_path: Path) -> None:
    """The report check must also refuse a format missing from precomputed pins."""
    path = tmp_path / "requirements.txt"
    lockfile = osv_scan.Lockfile(path, "pnpm-lock.yaml")
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(
        osv_scan.ScanError, match=r"requirements\.txt: unsupported.*pnpm-lock\.yaml"
    ):
        osv_scan.require_coverage([lockfile], results, expected={})


def test_oversized_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse an over-limit lock instead of checking a prefix."""
    path = lock(tmp_path, "requirements.txt", "1")
    monkeypatch.setattr(osv_scan, "MAX_LOCK_BYTES", 1, raising=False)
    results = {path: [osv_scan.Package("certifi", "1", (), "PyPI")]}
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
    """Report one line per finding alongside the scope and database summary."""
    red = lock(tmp_path, "red.txt", "2026.7.22")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", red) == 1
    lines = capsys.readouterr().out.splitlines()
    lines = [line for line in lines if line.startswith("OSV finding:")]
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
    cache: Path,
    data: bytes,
    url: str = URL,
    *,
    hashes: tuple[str, ...] | None = None,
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

    osv_scan.fetch(url, cache, opener=open_database)
    return calls


def test_download_only_pypi(tmp_path: Path) -> None:
    """Fetch one fixed archive and publish the verified bytes unchanged."""
    data = archive()
    assert fetch(tmp_path, data) == [f"{URL}/PyPI/all.zip"]
    assert (tmp_path / "osv-scalibr/PyPI/all.zip").read_bytes() == data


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
    """Refuse a field off the pinned schema once the advisory names a pinned package.

    Elsewhere it stays in the cache: the scanner never reads an advisory it does not select.
    """
    payload = json.dumps({"id": "OSV-1"} | fields).replace('"overflow"', "1e999")
    fetch(tmp_path, archive(extra=payload.encode()))
    advisory = json.loads(payload)
    for record in advisory.setdefault("affected", [{}]):
        record.setdefault("package", {"name": "other", "ecosystem": "PyPI"})
    assert not osv_scan.prepare_advisory(copy.deepcopy(advisory), {"demo": {"1": {"1"}}})
    for record in advisory["affected"]:
        record["package"] = {"name": "demo", "ecosystem": "PyPI"}
    with pytest.raises(osv_scan.ScanError, match=rf"advisory OSV-1: .*{re.escape(location)}"):
        osv_scan.prepare_advisory(advisory, {"demo": {"1": {"1"}}})


@pytest.mark.parametrize(
    ("fields", "location"),
    [
        ({"affected": {}}, "$.affected"),
        ({"affected": ["demo"]}, "$.affected[0]"),
        ({"affected": [{"package": "demo"}]}, "$.affected[0].package"),
        ({"affected": [{"package": {"name": []}}]}, "$.affected[0].package.name"),
        ({"affected": [{"package": {"name": "demo", "ecosystem": 1}}]}, "ecosystem"),
    ],
)
def test_selection_fields_are_checked_in_every_advisory(
    tmp_path: Path, fields: dict, location: str
) -> None:
    """A malformed package name could hide a pinned advisory, so fetch refuses it anywhere."""
    good = archive(extra=json.dumps(sample_advisory()).encode())
    fetch(tmp_path, good)
    with pytest.raises(osv_scan.ScanError, match=rf"PyPI.*extra\.json.*{re.escape(location)}"):
        fetch(tmp_path, archive(extra=json.dumps({"id": "OSV-1"} | fields).encode()))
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
            offline_scanner, tmp_path, f"day{offset}", osv_scan.RED_VERSION, config
        )
        assert rc == expected


def test_offline_caller_locks(tmp_path: Path, offline_scanner: Path) -> None:
    """Check that the pinned scanner accounts for the caller's universal lock files."""
    locks = [f"requirements.txt:{ROOT}/requirements/{name}" for name in ("tools.txt", "fuzz.txt")]
    # git ls-files lists the tracked files of the working directory's checkout.
    with chdir(ROOT):
        assert osv_scan.scan(offline_scanner, tmp_path, tmp_path / "absent.toml", locks, TODAY) == 0


def test_download_requires_https(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="HTTPS"):
        fetch(tmp_path, archive(), "http://example.invalid")


def test_redirect_does_not_reach_another_host() -> None:
    response = io.BytesIO()
    with pytest.raises(osv_scan.ScanError, match="redirect"):
        osv_scan.NoRedirect().redirect_request(None, response, 302, "", {}, "https://example.org")
    assert response.closed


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
    """The download alarm must interrupt a stalled read."""

    class BlockedRead(io.BytesIO):
        def read1(self, size: int = -1) -> bytes:
            signal.raise_signal(signal.SIGALRM)
            return b""

    def opener(address: str, *, timeout: float) -> BlockedRead:
        return BlockedRead()

    with pytest.raises(osv_scan.ScanError, match="PyPI.*deadline exceeded"):
        osv_scan.fetch(URL, tmp_path, opener=opener)


@pytest.mark.parametrize("data", [b"not a zip", archive(False)], ids=["broken", "empty"])
def test_download_rejects_unusable_archive(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(osv_scan.ScanError, match="PyPI.*ZIP"):
        fetch(tmp_path, data)


def test_planted_self_test_passes(tmp_path: Path) -> None:
    osv_scan.self_test(stub(tmp_path), TODAY)


def test_planted_self_test_needs_no_downloaded_database(tmp_path: Path) -> None:
    """A feed that lost the old fixture records, or the whole archive, cannot stop the self-test."""
    scanner = stub(tmp_path)
    (tmp_path / osv_scan.DATABASE).unlink()
    osv_scan.self_test(scanner, TODAY)


def test_planted_self_test_refuses_a_red_case_with_rc_zero(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="planted red"):
        osv_scan.self_test(stub(tmp_path, false_green=True), TODAY)


@pytest.mark.parametrize(
    ("rc", "ids"),
    [
        (1, ()),
        (1, ("OTHER-1",)),
        (1, ("PYSEC-2026-4320",)),
        (0, (osv_scan.PLANTED_ID,)),
        (0, ()),
    ],
)
def test_planted_red_case_needs_the_exit_code_and_the_known_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rc: int, ids: tuple[str, ...]
) -> None:
    """Neither exit code 1 alone nor the planted ID alone proves that the scanner works."""
    original = osv_scan.planted_scan

    def report(scanner, root, label, version, config):
        """Replace only the red case, leaving the two clean cases intact."""
        if label == "red":
            return rc, osv_scan.Package("certifi", version, ids, "PyPI")
        return original(scanner, root, label, version, config)

    monkeypatch.setattr(osv_scan, "planted_scan", report)
    with pytest.raises(osv_scan.ScanError, match="planted red scan must exit 1 with"):
        osv_scan.self_test(stub(tmp_path), TODAY)


@pytest.mark.parametrize("case", ["green", "dated"])
@pytest.mark.parametrize(
    ("rc", "ids"),
    [(1, ("OTHER-1",)), (1, (osv_scan.PLANTED_ID,)), (0, ("OTHER-1",)), (1, ())],
)
def test_planted_self_test_refuses_any_other_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, rc: int, ids: tuple[str, ...]
) -> None:
    """The fixed release and the dated exception must come back clean, whatever name is found."""
    original = osv_scan.planted_scan

    def report(scanner, root, label, version, config):
        """Replace only the selected case, leaving the red control intact."""
        if label == case:
            return rc, osv_scan.Package("certifi", version, ids, "PyPI")
        return original(scanner, root, label, version, config)

    monkeypatch.setattr(osv_scan, "planted_scan", report)
    with pytest.raises(osv_scan.ScanError, match=f"planted {case} scan must exit 0 without"):
        osv_scan.self_test(stub(tmp_path), TODAY)


def test_planted_scans_hold_only_the_planted_advisory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No feed record for a planted release, old fixture IDs included, reaches the self-test."""
    scanner = stub(tmp_path)
    affected = [{"package": {"name": "certifi", "ecosystem": "PyPI"}, "versions": []}]
    affected[0]["versions"] = [osv_scan.RED_VERSION, osv_scan.GREEN_VERSION]
    records = [
        {"id": "PYSEC-2026-4320", "affected": affected},
        {"id": "GHSA-6q48-6c7w-9gw2", "affected": affected},
        {"id": "PYSEC-2027-1", "aliases": ["PYSEC-2026-4320"], "affected": affected},
        {"id": "GHSA-aaaa-bbbb-cccc", "affected": affected},
    ]
    with zipfile.ZipFile(tmp_path / osv_scan.DATABASE, "w") as zipped:
        for record in records:
            zipped.writestr(f"{record['id']}.json", json.dumps(record))
    seen = {}
    inputs = {}
    original = osv_scan.run_scanner

    def scan(scanner, cache, config, locks, output):
        """Record the IDs, the pin and the exceptions that each planted case hands over."""
        with zipfile.ZipFile(cache / osv_scan.DATABASE) as zipped:
            seen[output.stem] = {json.loads(zipped.read(name))["id"] for name in zipped.namelist()}
        inputs[output.stem] = (locks[0].path.read_text(), config.read_bytes())
        return original(scanner, cache, config, locks, output)

    monkeypatch.setattr(osv_scan, "run_scanner", scan)
    osv_scan.self_test(scanner, TODAY)
    assert seen == dict.fromkeys(("red", "green", "dated"), {"HORISTES-PLANTED-1"})
    tomorrow = TODAY + datetime.timedelta(days=1)
    assert inputs == {
        "red": ("certifi==2026.7.22\n", b""),
        "green": ("certifi==2026.10.19\n", b""),
        "dated": ("certifi==2026.7.22\n", osv_scan.planted_exception(tomorrow, dated=True)),
    }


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
    with pytest.raises(osv_scan.ScanError, match=message):
        osv_scan.expected_pins([osv_scan.Lockfile(path)])


@pytest.mark.parametrize(
    ("version", "listed"),
    [
        ("2.2.4.0", "v2.2.4"),
        ("1.0b0", "1.0-beta"),
        ("2026.7.22", "2026.07.22"),
        ("2026.7.22.0", "2026.7.22"),
        ("0!01.0", "V1"),
        ("v1.0", "1.0.0"),
        ("1.0rc01", "1.0c1"),
        ("1.0a0", "  01_ALPHA  "),
        ("1.0rc0.post0.dev0", "1-preview_rev-dev"),
        ("1.0rc2.post3.dev4", "V00!1pre_02.r-03DEV.04"),
        ("1.0.post1", "1-01"),
        ("1", "1.0.0"),
        ("0.0", "0"),
        ("2!1.0rc1.post2.dev3", "2!1rc1.post2.dev3"),
    ],
)
def test_versions_only_spelling(
    checkout: Tree,
    offline_scanner: Path,
    version: str,
    listed: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Include every affected record and normalize names before comparing release zeros."""
    path = "requirements/tools.txt"
    checkout.write({path: f"Foo.Bar=={version}\n"})
    package = {"name": "foo_BAR", "ecosystem": "PyPI"}
    affected = [
        {"package": {"name": "other", "ecosystem": "PyPI"}, "versions": [version]},
        {"package": package, "versions": [listed]},
    ]
    advisory = {"id": "TEST-1", "affected": affected}
    fetch(checkout.root, archive(extra=json.dumps(advisory).encode()))
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY) == 1
    assert "TEST-1" in capsys.readouterr().out


@pytest.mark.parametrize("limit", ["MAX_DATABASE_BYTES", "MAX_MEMBERS", "MAX_MEMBER_BYTES"])
def test_cached_database_bounds(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """A cached archive beyond the fetch bounds cannot bypass preparation."""
    fetch(checkout.root, archive())
    monkeypatch.setattr(osv_scan, limit, 0)
    with pytest.raises(osv_scan.ScanError, match="bytes|members"):
        osv_scan.scan(
            Path("missing-scanner"),
            checkout.root,
            Path("absent.toml"),
            ["requirements/tools.txt"],
            TODAY,
        )


def test_proof_double_matches_each_release(tmp_path: Path) -> None:
    """Each file must receive only its pin's listed and single-release range IDs."""
    scanner = stub(tmp_path)
    first = lock(tmp_path, "requirements-first.txt", "1")
    second = lock(tmp_path, "requirements-second.txt", "2")
    locks = [osv_scan.Lockfile(first), osv_scan.Lockfile(second)]
    ids = {
        ("certifi", "1"): ("LIST-1", "RANGE-1"),
        ("certifi", "2"): ("LIST-2", "RANGE-2"),
        ("other", "1"): ("OTHER-LIST", "OTHER-RANGE"),
    }
    records = list(osv_scan.synthetic_advisories(ids))
    events = [{"introduced": "1"}, {"last_affected": "2"}]
    affected = {
        "package": {"name": "certifi", "ecosystem": "PyPI"},
        "ranges": [{"type": "ECOSYSTEM", "events": events}],
    }
    records.append({"id": "SPLIT-BOUNDS", "affected": [affected]})
    cache = tmp_path / "proof"
    osv_scan.prepare_database(cache, records, set(ids))
    config = tmp_path / "empty.toml"
    config.write_bytes(b"")
    rc, results = osv_scan.run_scanner(scanner, cache, config, locks, tmp_path / "proof.json")
    assert rc == 1
    assert results == {
        first: [osv_scan.Package("certifi", "1", ("LIST-1", "RANGE-1"), "PyPI")],
        second: [osv_scan.Package("certifi", "2", ("LIST-2", "RANGE-2"), "PyPI")],
    }


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("only-list", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("only-range", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("listed", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("wrong-id", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("missing-real", "no packages.*second.txt"),
        ("extra-proof", "unexpected packages.*extra"),
        ("exit-zero", "exit 0 disagrees.*proof"),
    ],
)
def test_proof_per_file(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, fault: str, error: str
) -> None:
    """An identical pin in another file or a different release's id cannot supply a match."""
    checkout.write({"requirements/second.txt": "certifi==2026.10.19\n"})
    paths = ["requirements/tools.txt", "requirements/second.txt"]
    scanner = stub(checkout.root)
    original = osv_scan.run_scanner
    calls = []

    def incomplete(binary, cache, config, locks, output):
        """Lose only the second file's evidence, keeping its package in the inventory."""
        calls.append(cache)
        rc, results = original(binary, cache, config, locks, output)
        second = locks[1].path
        if output.name != "proof.json":
            if fault == "missing-real":
                del results[second]
        elif fault == "exit-zero":
            rc = 0
        elif fault == "extra-proof":
            results[second].append(osv_scan.Package("extra", "1", (), "PyPI"))
        elif fault in {"only-list", "only-range"}:
            ids = sorted(results[second][0].ids)
            assert len(ids) == 2
            kept = ids[0 if fault == "only-list" else 1]
            results[second] = [osv_scan.Package("certifi", "2026.10.19", (kept,), "PyPI")]
        elif fault in {"listed", "wrong-id"}:
            ids = ("SYNTHETIC-999",) if fault == "wrong-id" else ()
            results[second] = [osv_scan.Package("certifi", "2026.10.19", ids, "PyPI")]
        return rc, results

    monkeypatch.setattr(osv_scan, "run_scanner", incomplete)
    with pytest.raises(osv_scan.ScanError, match=error):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), paths, TODAY)
    assert len(calls) == (2 if fault == "missing-real" else 1)
    assert not calls[0].exists()


GIT_RANGE = {"type": "GIT", "repo": "https://example.org/demo", "events": [{"introduced": "0"}]}
PACKAGE_RANGE = {"type": "ECOSYSTEM", "events": [{"introduced": "1"}, {"fixed": "3"}]}


@pytest.mark.parametrize(
    "record",
    [
        {"ranges": [GIT_RANGE, PACKAGE_RANGE]},
        {"ranges": [GIT_RANGE, dict(PACKAGE_RANGE, type="SEMVER")]},
        {"ranges": [dict(GIT_RANGE, type=1), dict(PACKAGE_RANGE, type=3)]},
        {"ranges": [PACKAGE_RANGE, GIT_RANGE]},
        {"ranges": [GIT_RANGE], "versions": ["2"]},
    ],
)
def test_range_order(
    checkout: Tree, offline_scanner: Path, capsys: pytest.CaptureFixture[str], record: dict
) -> None:
    """A Git range must leave package ranges and listed releases usable."""
    path = "requirements/tools.txt"
    checkout.write({path: "demo==2\n"})
    affected = {"package": {"name": "demo", "ecosystem": "PyPI"}, **record}
    advisory = {"id": "TEST-2", "affected": [affected]}
    fetch(checkout.root, archive(extra=json.dumps(advisory).encode()))
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY) == 1
    assert "TEST-2" in capsys.readouterr().out


def test_empty_selection(
    checkout: Tree, offline_scanner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A valid source archive can yield an empty offline database and a complete inventory."""
    path = "requirements/tools.txt"
    checkout.write({path: "unrelated==1\n"})
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY) == 0
    assert "0 advisories for 1 pinned" in capsys.readouterr().out


def test_offline_match_isolated(
    checkout: Tree, offline_scanner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check both temporary databases, caller exceptions and cleanup at the scanner boundary."""
    path = "requirements/tools.txt"
    checkout.write({path: "certifi==2026.7.22\nother==2!1.0rc1.post2.dev3\n"})
    database = checkout.root / "osv-scalibr/PyPI/all.zip"
    before = database.read_bytes()
    day = datetime.date.today()
    config = checkout.root / "caller.toml"
    # The caller's own dated exception for the feed record, not the planted one.
    tomorrow = day + datetime.timedelta(days=1)
    config.write_text(ENTRY.replace("2026-11-24", str(tomorrow)), encoding="utf-8")
    original = osv_scan.run_scanner
    calls = []

    def observe(scanner, cache, explicit, locks, output):
        """Require one prepared pair per pin and isolate both configs and reports."""
        calls.append(cache)
        assert cache != checkout.root
        with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as archive_file:
            records = [json.loads(archive_file.read(info)) for info in archive_file.infolist()]
        if output.name == "proof.json":
            assert explicit.read_bytes() == b""
            assert len({a["id"] for a in records}) == len(records) == 4
            for name, version in (("certifi", "2026.7.22"), ("other", "2!1.0rc1.post2.dev3")):
                pair = [r for a in records for r in a["affected"] if r["package"]["name"] == name]
                assert len(pair) == 2
                (listed,) = [r["versions"] for r in pair if "versions" in r]
                assert len(listed) == 2 and listed[0] != listed[1] == version
                (ranged,) = [r for r in pair if "ranges" in r]
                assert "versions" not in ranged
                assert [r["type"] for r in ranged["ranges"]] == ["ECOSYSTEM"]
        else:
            assert explicit.read_bytes() == config.read_bytes()
            assert [a["id"] for a in records] == ["PYSEC-2026-4320"]
        return original(scanner, cache, explicit, locks, output)

    monkeypatch.setattr(osv_scan, "run_scanner", observe)
    assert osv_scan.scan(offline_scanner, checkout.root, config, [path], day) == 0
    assert len(set(calls)) == 2 and all(not cache.exists() for cache in calls)
    assert database.read_bytes() == before


def test_planted_self_test_with_the_real_scanner(tmp_path: Path, offline_scanner: Path) -> None:
    """The pinned scanner reports the synthetic record on red and clears green and dated."""
    (tmp_path / osv_scan.DATABASE).unlink()
    osv_scan.self_test(offline_scanner, datetime.date.today())


@pytest.mark.parametrize("kind", ["ECOSYSTEM", "SEMVER", 2, 3])
def test_limit_event_of_a_package_range_is_refused(kind: str | int) -> None:
    """The pinned matcher ignores limit, so a pin at or above it would be reported."""
    ranges = [{"type": kind, "events": [{"introduced": "1"}, {"limit": "2"}]}]
    advisory = {"id": "PYSEC-1", "affected": [{"package": PACKAGE, "ranges": ranges}]}
    with pytest.raises(osv_scan.ScanError, match="PYSEC-1 for demo: .*limit event"):
        osv_scan.prepare_advisory(advisory, {"demo": {"2": {"2"}}})


@pytest.mark.parametrize(
    "package",
    [{"name": "other", "ecosystem": "PyPI"}, {"name": "demo", "ecosystem": "npm"}],
    ids=["other-name", "other-ecosystem"],
)
def test_limit_event_outside_the_pinned_records_is_kept(package: dict) -> None:
    """Records the scan does not select and Git ranges keep their limit events."""
    ranges = [{"type": "ECOSYSTEM", "events": [{"introduced": "1"}, {"limit": "2"}]}]
    advisory = {"id": "PYSEC-1", "affected": [{"package": package, "ranges": ranges}]}
    assert not osv_scan.prepare_advisory(advisory, {"demo": {"2": {"2"}}})
    git = [{"type": "GIT", "repo": "https://example.invalid/r", "events": [{"limit": "a"}]}]
    advisory = {"id": "PYSEC-2", "affected": [{"package": PACKAGE, "ranges": git}]}
    assert osv_scan.prepare_advisory(advisory, {"demo": {"2": {"2"}}})
    assert advisory["affected"][0]["ranges"] == git
    # The matcher skips an empty limit, so it changes no result.
    empty = [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"limit": ""}]}]
    advisory = {"id": "PYSEC-3", "affected": [{"package": PACKAGE, "ranges": empty}]}
    assert osv_scan.prepare_advisory(advisory, {"demo": {"2": {"2"}}})


PACKAGE = {"name": "demo", "ecosystem": "PyPI"}


def test_prepared_records(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, offline_scanner: Path
) -> None:
    """Preserve unrelated records, literal versions, metadata and all equivalent pin spellings."""
    paths = ["requirements/tools.txt", "requirements/second.txt"]
    checkout.write({paths[0]: "Foo._Bar==1.0\n", paths[1]: "foo-bar==1.0.0\n"})
    package = {"name": "foo-bar", "ecosystem": "PyPI"}
    other = {"package": {"name": "foo-bar", "ecosystem": "Go"}, "versions": ["1"]}
    literal = ["1garbage", "1.0+", "1+cpu", "1!1", "1.0rc0", "1-"]
    mixed = {"package": package, "ranges": [GIT_RANGE, PACKAGE_RANGE], "versions": ["1", "01"]}
    untouched = {"package": package, "ranges": [GIT_RANGE], "versions": literal}
    advisory = {"id": "TEST-3", "aliases": ["OSV-3"], "affected": [other, mixed, untouched]}
    fetch(checkout.root, archive(extra=json.dumps(advisory).encode()))
    original = osv_scan.run_scanner

    def observe(scanner, cache, explicit, locks, output):
        """Compare the scanner's inputs with the original advisory after just two edits."""
        if output.name != "proof.json":
            with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as database:
                (member,) = database.infolist()
                actual = json.loads(database.read(member))
            updated = dict(mixed, ranges=[PACKAGE_RANGE], versions=["1", "01", "1.0", "1.0.0"])
            assert actual == dict(advisory, affected=[other, updated, untouched])
        return original(scanner, cache, explicit, locks, output)

    monkeypatch.setattr(osv_scan, "run_scanner", observe)
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), paths, TODAY) == 1
