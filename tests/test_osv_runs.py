# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay exception config, scanner exit codes and reports, and the planted self-test on a stub."""

from __future__ import annotations

import datetime
import json
import re
import zipfile
from contextlib import chdir
from pathlib import Path

import osv_db
import osv_locks
import osv_scan
import pytest
from conftest import Tree
from test_osv_locks import lock
from test_osv_scan import ENTRY, TODAY, scan, stub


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
    with pytest.raises(osv_locks.ScanError, match=f"scanner.*expired.*{day}"):
        osv_scan.validate_config(ENTRY.replace("2026-11-24", day).encode(), TODAY)


@pytest.mark.parametrize("ident", ["", "PYSEC-1,GHSA-2", "PYSEC-1 GHSA-2", "bad", "GHSA-"])
def test_one_advisory_per_exception(ident: str) -> None:
    """Reject missing, malformed and bundled advisory identifiers."""
    with pytest.raises(osv_locks.ScanError, match="id must be"):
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
    with pytest.raises(osv_locks.ScanError, match=error):
        osv_scan.validate_config(text.encode(), TODAY)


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
        osv_locks.ScanError, match=rf"{re.escape(name)}.*demo.*ecosystem.*{re.escape(expected)}"
    ) as error:
        osv_locks.require_coverage([osv_locks.Lockfile(path)], osv_scan.read_report(report))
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
    with pytest.raises(osv_locks.ScanError, match="demo.*version"):
        osv_locks.require_coverage([osv_locks.Lockfile(path)], osv_scan.read_report(report))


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
    with pytest.raises(osv_locks.ScanError, match=r"other\.lock.*hidden.*Go"):
        osv_locks.require_coverage([osv_locks.Lockfile(path)], osv_scan.read_report(report))


def test_unambiguous_scanner_ecosystem(tmp_path: Path) -> None:
    """A second ecosystem key must not overwrite the first."""
    report = tmp_path / "report.json"
    report.write_text(
        '{"results":[{"source":{"path":"requirements.txt"},"packages":[{"package":'
        '{"name":"demo","version":"1","ecosystem":"Go","ecosystem":"PyPI"}}]}]}',
        encoding="utf-8",
    )
    with pytest.raises(osv_locks.ScanError, match="duplicate JSON field"):
        osv_scan.read_report(report)


def test_empty_list_without_tracked_locks(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty checkout still needs at least one explicit scan target."""
    tree.git("init")
    monkeypatch.chdir(tree.root)
    with pytest.raises(osv_locks.ScanError, match="expected 1 to"):
        osv_scan.scan(stub(tree.root), tree.root, Path("absent.toml"), [], TODAY)


def test_missing_repository_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Failure to enumerate the checkout cannot yield a passing scan."""
    # A --basetemp inside a checkout would otherwise let git find that repository.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    lock(tmp_path, "requirements.txt", "2026.10.19")
    with pytest.raises(osv_locks.ScanError, match="git ls-files"):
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
        with pytest.raises(osv_locks.ScanError, match=rf"{re.escape(path)}.*\.\. component"):
            osv_locks.Lockfile.parse(prefix + path)


@pytest.mark.parametrize("prefix", ["", "requirements.txt:"])
def test_accepted_lock_paths(tmp_path: Path, prefix: str) -> None:
    """Keep symlink names, absolute paths and dots within a filename intact."""
    target = lock(tmp_path, "requirements..txt", osv_scan.RED_VERSION)
    alias = tmp_path / "requirements.txt"
    alias.symlink_to(target)
    with chdir(tmp_path):
        paths = (("./requirements.txt", alias), (target.name, target), (str(alias), alias))
        for path, expected in paths:
            listed = osv_locks.Lockfile.parse(prefix + path)
            assert listed.path == expected
            assert listed.argument() == f"requirements.txt:{expected}"


def test_all_listed_files_are_scanned(tmp_path: Path) -> None:
    first = lock(tmp_path, "first lock.txt", "2026.10.19")
    second = lock(tmp_path, "second.txt", "2026.10.19")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", first, second) == 0


def test_rc_zero_cannot_hide_a_missing_lock(tmp_path: Path) -> None:
    first = lock(tmp_path, "green.txt", "2026.10.19")
    second = lock(tmp_path, "empty.txt")
    with pytest.raises(osv_locks.ScanError, match="no packages.*empty.txt"):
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
    with pytest.raises(osv_locks.ScanError, match="exit 0 disagrees"):
        scan(stub(tmp_path, inconsistent=True), tmp_path / "absent.toml", red)


@pytest.mark.parametrize("rc", [127, 128])
def test_scanner_setup_failures_are_refused(tmp_path: Path, rc: int) -> None:
    green = lock(tmp_path, "green.txt", "2026.10.19")
    with pytest.raises(osv_locks.ScanError, match=f"exit {rc}"):
        scan(stub(tmp_path, rc), tmp_path / "absent.toml", green)


def test_unreadable_report_is_refused(tmp_path: Path) -> None:
    green = lock(tmp_path, "green.txt", "2026.10.19")
    with pytest.raises(osv_locks.ScanError, match="JSON"):
        scan(stub(tmp_path, broken=True), tmp_path / "absent.toml", green)


def test_caller_config_is_validated_even_in_direct_scan(tmp_path: Path) -> None:
    config = tmp_path / "osv-scanner.toml"
    config.write_text(ENTRY.replace("category B", "category X"), encoding="utf-8")
    red = lock(tmp_path, "red.txt", "2026.7.22")
    with pytest.raises(osv_locks.ScanError, match="category"):
        scan(tmp_path / "missing-scanner", config, red)


def test_dangling_config_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "osv-scanner.toml"
    config.symlink_to("absent.toml")
    with pytest.raises(osv_locks.ScanError, match="osv-scanner.toml.*dangling symlink"):
        osv_scan.check_config(config, TODAY)


def test_planted_self_test_passes(tmp_path: Path) -> None:
    osv_scan.self_test(stub(tmp_path), TODAY)


def test_planted_self_test_needs_no_downloaded_database(tmp_path: Path) -> None:
    """A feed that lost the old fixture records, or the whole archive, cannot stop the self-test."""
    scanner = stub(tmp_path)
    (tmp_path / osv_db.DATABASE).unlink()
    osv_scan.self_test(scanner, TODAY)


def test_planted_self_test_refuses_a_red_case_with_rc_zero(tmp_path: Path) -> None:
    with pytest.raises(osv_locks.ScanError, match="planted red"):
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
            return rc, osv_locks.Package("certifi", version, ids, "PyPI")
        return original(scanner, root, label, version, config)

    monkeypatch.setattr(osv_scan, "planted_scan", report)
    with pytest.raises(osv_locks.ScanError, match="planted red scan must exit 1 with"):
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
            return rc, osv_locks.Package("certifi", version, ids, "PyPI")
        return original(scanner, root, label, version, config)

    monkeypatch.setattr(osv_scan, "planted_scan", report)
    with pytest.raises(osv_locks.ScanError, match=f"planted {case} scan must exit 0 without"):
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
    with zipfile.ZipFile(tmp_path / osv_db.DATABASE, "w") as zipped:
        for record in records:
            zipped.writestr(f"{record['id']}.json", json.dumps(record))
    seen = {}
    inputs = {}
    original = osv_scan.run_scanner

    def scan(scanner, cache, config, locks, output):
        """Record the IDs, the pin and the exceptions that each planted case hands over."""
        with zipfile.ZipFile(cache / osv_db.DATABASE) as zipped:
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


def test_proof_double_matches_each_release(tmp_path: Path) -> None:
    """Each file must receive only its pin's listed and single-release range IDs."""
    scanner = stub(tmp_path)
    first = lock(tmp_path, "requirements-first.txt", "1")
    second = lock(tmp_path, "requirements-second.txt", "2")
    locks = [osv_locks.Lockfile(first), osv_locks.Lockfile(second)]
    ids = {
        ("certifi", "1"): ("LIST-1", "RANGE-1"),
        ("certifi", "2"): ("LIST-2", "RANGE-2"),
        ("other", "1"): ("OTHER-LIST", "OTHER-RANGE"),
    }
    records = list(osv_db.synthetic_advisories(ids))
    events = [{"introduced": "1"}, {"last_affected": "2"}]
    affected = {
        "package": {"name": "certifi", "ecosystem": "PyPI"},
        "ranges": [{"type": "ECOSYSTEM", "events": events}],
    }
    records.append({"id": "SPLIT-BOUNDS", "affected": [affected]})
    cache = tmp_path / "proof"
    osv_db.prepare_database(cache, records, set(ids))
    config = tmp_path / "empty.toml"
    config.write_bytes(b"")
    rc, results = osv_scan.run_scanner(scanner, cache, config, locks, tmp_path / "proof.json")
    assert rc == 1
    assert results == {
        first: [osv_locks.Package("certifi", "1", ("LIST-1", "RANGE-1"), "PyPI")],
        second: [osv_locks.Package("certifi", "2", ("LIST-2", "RANGE-2"), "PyPI")],
    }


def test_equal_spellings_share_one_proof_pair() -> None:
    """Equal releases get one listed and one ranged advisory; each spelling keeps both IDs."""
    pins = {("demo", "1.0"), ("demo", "1.00"), ("demo", "01.0"), ("demo", "2"), ("other", "1.0")}
    ids, representatives = osv_scan.proof_ids(pins)
    assert set(ids) == pins
    assert ids[("demo", "1.0")] == ids[("demo", "1.00")] == ids[("demo", "01.0")]
    assert len({ids[("demo", "1.0")], ids[("demo", "2")], ids[("other", "1.0")]}) == 3
    assert sorted(representatives.values()) == sorted(set(ids.values()))
    assert len(representatives) == 3
