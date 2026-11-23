# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay OSV configuration, downloads, scan output, and the planted self-test."""

from __future__ import annotations

import datetime
import io
import signal
import sys
import zipfile
from pathlib import Path

import osv_scan
import pytest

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
    for day in ("2026-11-23", "2026-11-24", "2026-11-26"):
        osv_scan.validate_config(ENTRY.replace("2026-11-24", day).encode(), TODAY)
    osv_scan.validate_config(b"", TODAY)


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
    return osv_scan.scan(
        scanner, scanner.parent, config, [f"requirements.txt:{path}" for path in locks], TODAY
    )


def test_all_listed_files_are_scanned(tmp_path: Path) -> None:
    first = lock(tmp_path, "first lock.txt", "2026.10.19")
    second = lock(tmp_path, "second.txt", "2026.10.19")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", first, second) == 0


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


def archive(member: bool = True) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        if member:
            zipped.writestr("OSV.json", "{}")
    return data.getvalue()


def fetch(cache: Path, data: bytes, url: str = URL) -> list[str]:
    calls = []

    def open_database(address: str, *, timeout: float) -> io.BytesIO:
        assert timeout == 300
        calls.append(address)
        return io.BytesIO(data)

    osv_scan.fetch(url, ["npm"], cache, opener=open_database)
    return calls


def test_download_adds_pypi_and_places_readable_zip(tmp_path: Path) -> None:
    data = archive()
    assert fetch(tmp_path, data) == [f"{URL}/PyPI/all.zip", f"{URL}/npm/all.zip"]
    for ecosystem in ("PyPI", "npm"):
        assert (tmp_path / "osv-scalibr" / ecosystem / "all.zip").read_bytes() == data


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
