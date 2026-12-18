# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay the PyPI database download, its integrity and schema checks, and record preparation."""

from __future__ import annotations

import base64
import copy
import io
import json
import re
import shutil
import signal
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from email.message import Message
from pathlib import Path

import osv_db
import osv_locks
import pytest

URL = "https://osv-vulnerabilities.storage.googleapis.com"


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
        """Return the requested integrity headers or a correct CRC32C by default."""
        assert timeout == 300
        calls.append(address)
        response = io.BytesIO(data)
        response.headers = Message()
        crc = 0xFFFFFFFF
        table = osv_db.crc32c_table()
        for byte in data:
            crc = table[(crc ^ byte) & 0xFF] ^ (crc >> 8)
        crc32c = base64.b64encode((crc ^ 0xFFFFFFFF).to_bytes(4, "big")).decode()
        for value in hashes if hashes is not None else (f"crc32c={crc32c}",):
            response.headers["X-Goog-Hash"] = value
        return response

    osv_db.fetch(url, cache, opener=open_database)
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
        # MD5 is read for its form only: CRC32C is the compared checksum.
        ("crc32c=fkoItg==", "md5=AAAAAAAAAAAAAAAAAAAAAA=="),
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
        ("md5=nc3zg0YWuLGLKJZ0lZ6QXQ==",),
        ("crc32c=AAAAAA==", "md5=nc3zg0YWuLGLKJZ0lZ6QXQ=="),
        ("crc32c=fkoItg==, md5=bad",),
        ("crc32c=fkoItg==, md5=AAAA",),
        ("crc32c=fkoItg==, sha256=AAAA",),
    ],
)
def test_bad_storage_hash(tmp_path: Path, hashes: tuple[str, ...]) -> None:
    """Missing or mismatched checksums must stop publication."""
    with pytest.raises(osv_locks.ScanError, match="PyPI.*x-goog-hash"):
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
    with pytest.raises(osv_locks.ScanError, match="PyPI.*extra.json"):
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
    assert not osv_db.prepare_advisory(copy.deepcopy(advisory), {"demo": {"1": {"1"}}})
    for record in advisory["affected"]:
        record["package"] = {"name": "demo", "ecosystem": "PyPI"}
    with pytest.raises(osv_locks.ScanError, match=rf"advisory OSV-1: .*{re.escape(location)}"):
        osv_db.prepare_advisory(advisory, {"demo": {"1": {"1"}}})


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
    with pytest.raises(osv_locks.ScanError, match=rf"PyPI.*extra\.json.*{re.escape(location)}"):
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
    with pytest.raises(osv_locks.ScanError, match="PyPI.*extra.json"):
        fetch(tmp_path, broken)


def test_member_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept one member at the limit and refuse a second one."""
    monkeypatch.setattr(osv_db, "MAX_MEMBERS", 1, raising=False)
    fetch(tmp_path, archive())
    with pytest.raises(osv_locks.ScanError, match="members"):
        fetch(tmp_path, archive(extra=b'{"id":"OSV-2"}'))


def test_member_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept an exact size and reject a member above the uncompressed limit."""
    monkeypatch.setattr(osv_db, "MAX_MEMBER_BYTES", len(b'{"id":"OSV-1"}'), raising=False)
    fetch(tmp_path, archive())
    monkeypatch.setattr(osv_db, "MAX_MEMBER_BYTES", 1)
    with pytest.raises(osv_locks.ScanError, match="OSV.json.*bytes"):
        fetch(tmp_path, archive())


def test_member_invisible_to_scanner(tmp_path: Path) -> None:
    """OSV's local reader skips members without a .json suffix."""
    data = archive().replace(b"OSV.json", b"OSV.text")
    with pytest.raises(osv_locks.ScanError, match="OSV.text"):
        fetch(tmp_path, data)


def test_compression_unreadable_by_scanner(tmp_path: Path) -> None:
    """Python reads bzip2 ZIP members that the scanner's Go reader skips."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_BZIP2) as zipped:
        zipped.writestr("OSV.json", '{"id":"OSV-1"}')
    with pytest.raises(osv_locks.ScanError, match="OSV.json.*compression"):
        fetch(tmp_path, data.getvalue())


def test_download_requires_https(tmp_path: Path) -> None:
    with pytest.raises(osv_locks.ScanError, match="HTTPS"):
        fetch(tmp_path, archive(), "http://example.invalid")


def test_redirect_does_not_reach_another_host() -> None:
    response = io.BytesIO()
    with pytest.raises(osv_locks.ScanError, match="redirect"):
        osv_db.NoRedirect().redirect_request(None, response, 302, "", {}, "https://example.org")
    assert response.closed


def test_download_size_limit_accepts_exact_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = archive()
    monkeypatch.setattr(osv_db, "MAX_DATABASE_BYTES", len(data))
    fetch(tmp_path, data)
    with pytest.raises(osv_locks.ScanError, match="PyPI.*byte"):
        fetch(tmp_path, data + b"x")
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == data


def test_download_deadline_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter((0.0, 301.0))
    monkeypatch.setattr(osv_db.time, "monotonic", lambda: next(ticks))
    with pytest.raises(osv_locks.ScanError, match="PyPI.*deadline"):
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

    with pytest.raises(osv_locks.ScanError, match="PyPI.*deadline exceeded"):
        osv_db.fetch(URL, tmp_path, opener=opener)


@pytest.mark.parametrize("data", [b"not a zip", archive(False)], ids=["broken", "empty"])
def test_download_rejects_unusable_archive(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(osv_locks.ScanError, match="PyPI.*ZIP"):
        fetch(tmp_path, data)


@pytest.mark.parametrize("kind", ["ECOSYSTEM", "SEMVER", 2, 3])
def test_limit_event_of_a_package_range_is_refused(kind: str | int) -> None:
    """The pinned matcher ignores limit, so a pin at or above it would be reported."""
    ranges = [{"type": kind, "events": [{"introduced": "1"}, {"limit": "2"}]}]
    advisory = {"id": "PYSEC-1", "affected": [{"package": PACKAGE, "ranges": ranges}]}
    with pytest.raises(osv_locks.ScanError, match="PYSEC-1 for demo: .*limit event"):
        osv_db.prepare_advisory(advisory, {"demo": {"2": {"2"}}})


@pytest.mark.parametrize(
    "package",
    [{"name": "other", "ecosystem": "PyPI"}, {"name": "demo", "ecosystem": "npm"}],
    ids=["other-name", "other-ecosystem"],
)
def test_limit_event_outside_the_pinned_records_is_kept(package: dict) -> None:
    """Records the scan does not select and Git ranges keep their limit events."""
    ranges = [{"type": "ECOSYSTEM", "events": [{"introduced": "1"}, {"limit": "2"}]}]
    advisory = {"id": "PYSEC-1", "affected": [{"package": package, "ranges": ranges}]}
    assert not osv_db.prepare_advisory(advisory, {"demo": {"2": {"2"}}})
    git = [{"type": "GIT", "repo": "https://example.invalid/r", "events": [{"limit": "a"}]}]
    advisory = {"id": "PYSEC-2", "affected": [{"package": PACKAGE, "ranges": git}]}
    assert osv_db.prepare_advisory(advisory, {"demo": {"2": {"2"}}})
    assert advisory["affected"][0]["ranges"] == git
    # The matcher skips an empty limit, so it changes no result.
    empty = [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"limit": ""}]}]
    advisory = {"id": "PYSEC-3", "affected": [{"package": PACKAGE, "ranges": empty}]}
    assert osv_db.prepare_advisory(advisory, {"demo": {"2": {"2"}}})


PACKAGE = {"name": "demo", "ecosystem": "PyPI"}


@pytest.mark.parametrize("kind", ["SEMVER", 2])
def test_semver_range_of_a_pinned_record_is_refused(kind: str | int) -> None:
    """The pinned matcher compares SEMVER events with the PyPI ordering, not SemVer."""
    events = [{"introduced": "1.0.0-alpha.1"}, {"fixed": "1.0.0"}]
    advisory = {
        "id": "PYSEC-4",
        "affected": [{"package": dict(PACKAGE), "ranges": [{"type": kind, "events": events}]}],
    }
    with pytest.raises(osv_locks.ScanError, match="PYSEC-4 for demo: .*SEMVER"):
        osv_db.prepare_advisory(advisory, {"demo": {"2": {"2"}}})


@pytest.mark.parametrize("other", ["UNSPECIFIED", 0, "GIT", 1])
def test_only_package_ranges_stay_in_a_pinned_record(other: str | int) -> None:
    """The pinned matcher stops at the first range that is not a package range."""
    first: dict = {"type": other, "events": [{"introduced": "0"}]}
    if other in ("GIT", 1):
        first["repo"] = "https://example.invalid/r"
    package = {"type": "ECOSYSTEM", "events": [{"introduced": "1"}, {"fixed": "3"}]}
    record = {"package": dict(PACKAGE), "ranges": [first, package]}
    assert osv_db.prepare_advisory({"id": "PYSEC-5", "affected": [record]}, {"demo": {"2": {"2"}}})
    assert record["ranges"] == [package]


def test_wildcard_package_name_is_refused() -> None:
    """An advisory for every PyPI package cannot be dropped as matching no pin."""
    record = {"package": {"name": "*", "ecosystem": "PyPI"}, "versions": ["1"]}
    with pytest.raises(osv_locks.ScanError, match="PYSEC-6: .*wildcard"):
        osv_db.prepare_advisory({"id": "PYSEC-6", "affected": [record]}, {"demo": {"2": {"2"}}})


def test_published_archive_is_not_failed_by_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the archive is published, no later filesystem step can fail the fetch."""

    def planted(*_args: object, **_kwargs: object) -> None:
        raise OSError(5, "planted EIO")

    monkeypatch.setattr(Path, "unlink", planted)
    monkeypatch.setattr(shutil, "rmtree", planted)
    data = archive()
    fetch(tmp_path, data)
    assert (tmp_path / "osv-scalibr/PyPI/all.zip").read_bytes() == data


def test_failed_validation_keeps_the_old_archive_and_no_staged_file(tmp_path: Path) -> None:
    """A rejected download leaves the published archive alone and removes its staged copy."""
    good = archive()
    fetch(tmp_path, good)
    with pytest.raises(osv_locks.ScanError, match="PyPI"):
        fetch(tmp_path, b"not a zip")
    folder = tmp_path / "osv-scalibr/PyPI"
    assert (folder / "all.zip").read_bytes() == good
    assert [path.name for path in folder.iterdir()] == ["all.zip"]


def test_a_late_deadline_cannot_follow_a_committed_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deadline firing as the download ends keeps the old cache instead of failing after it."""
    old = archive()
    fetch(tmp_path, old)

    @contextmanager
    def late(seconds: int, operation: str) -> Iterator[float]:
        yield time.monotonic() + seconds
        raise TimeoutError(f"{operation} deadline exceeded")

    monkeypatch.setattr(osv_db, "io_deadline", late)
    new = archive(extra=b'{"id":"OSV-2"}')
    assert new != old
    with pytest.raises(osv_locks.ScanError, match="PyPI.*deadline exceeded"):
        fetch(tmp_path, new)
    folder = tmp_path / "osv-scalibr/PyPI"
    assert (folder / "all.zip").read_bytes() == old
    assert [path.name for path in folder.iterdir()] == ["all.zip"]
