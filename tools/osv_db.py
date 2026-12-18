# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Download, check and prepare the PyPI advisory database for the offline OSV scan."""

from __future__ import annotations

import base64
import binascii
import datetime
import http.client
import json
import os
import re
import signal
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from osv_locks import (
    Pin,
    ScanError,
    package_key,
    unique_fields,
    version_key,
)

DATABASE = Path("osv-scalibr/PyPI/all.zip")
MAX_DATABASE_BYTES = 268435456
MAX_MEMBERS = 500_000
MAX_MEMBER_BYTES = 16 * 1024 * 1024
DOWNLOAD_SECONDS = 300
CHUNK_BYTES = 65536


# Package range types; Range_Type also accepts protobuf numbers
# (ossf/osv-schema 6410c13304f9, vulnerability.pb.go:85-88).
PACKAGE_RANGES = ("SEMVER", "ECOSYSTEM", 2, 3)


# OSV-Scanner v2.7.1 links ossf/osv-schema/bindings/go at 6410c13304f9.
# vulnerability.pb.go uses explicit snake_case JSON names. A one-item tuple
# denotes a repeated field, a set an enum, and dict a free protobuf Struct.
OSV_SEVERITY = {
    "type": {"UNSPECIFIED", "CVSS_V3", "CVSS_V2", "CVSS_V4", "Ubuntu"},
    "score": str,
    "source": {"SOURCE_UNSPECIFIED", "NVD", "CNA", "SELF"},
}
OSV_RANGE = {
    "type": {"UNSPECIFIED", "GIT", "SEMVER", "ECOSYSTEM"},
    "repo": str,
    "events": ({"introduced": str, "fixed": str, "limit": str, "last_affected": str},),
    "database_specific": dict,
}
OSV_AFFECTED = {
    "package": {"name": str, "ecosystem": str, "purl": str},
    "ranges": (OSV_RANGE,),
    "versions": (str,),
    "ecosystem_specific": dict,
    "database_specific": dict,
    "severity": (OSV_SEVERITY,),
}
OSV_CREDIT = {
    "name": str,
    "contact": (str,),
    "type": {
        "UNSPECIFIED",
        "OTHER",
        "FINDER",
        "REPORTER",
        "ANALYST",
        "COORDINATOR",
        "REMEDIATION_DEVELOPER",
        "REMEDIATION_REVIEWER",
        "REMEDIATION_VERIFIER",
        "TOOL",
        "SPONSOR",
    },
}
OSV_REFERENCE = {
    "type": {
        "NONE",
        "ADVISORY",
        "ARTICLE",
        "DETECTION",
        "DISCUSSION",
        "EVIDENCE",
        "FIX",
        "GIT",
        "INTRODUCED",
        "PACKAGE",
        "REPORT",
        "WEB",
    },
    "url": str,
}
OSV_ADVISORY = {
    "schema_version": str,
    "id": str,
    "published": datetime.datetime,
    "modified": datetime.datetime,
    "withdrawn": datetime.datetime,
    "aliases": (str,),
    "related": (str,),
    "upstream": (str,),
    "summary": str,
    "details": str,
    "affected": (OSV_AFFECTED,),
    "references": (OSV_REFERENCE,),
    "database_specific": dict,
    "severity": (OSV_SEVERITY,),
    "credits": (OSV_CREDIT,),
}
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep requests on the configured HTTPS database host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise ScanError(f"database server returned a redirect (HTTP {code})")


@contextmanager
def io_deadline(seconds: int, operation: str) -> Iterator[float]:
    """Interrupt blocking I/O in the CLI's main thread on a Linux runner."""

    def deadline_reached(signum: int, frame: object) -> None:
        raise TimeoutError(f"{operation} deadline exceeded")

    previous = signal.signal(signal.SIGALRM, deadline_reached)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield time.monotonic() + seconds
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def crc32c_table() -> tuple[int, ...]:
    """Build the reflected Castagnoli table. ZIP's zlib CRC uses another polynomial."""
    table = []
    for byte in range(256):
        value = byte
        for _ in range(8):
            value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
        table.append(value)
    return tuple(table)


def md5_form(value: str) -> bool:
    """Accept the form of a Google Storage MD5 field: base64 of 16 bytes."""
    try:
        return len(base64.b64decode(value, validate=True)) == 16
    except binascii.Error:
        return False


def verify_hashes(headers: list[str], crc32c: int) -> None:
    """Require the Google Storage CRC32C, in repeated or combined headers.

    Google Storage lists CRC32C for every object and MD5 only for non-composite ones,
    so CRC32C is the checksum compared; an MD5 field is accepted in its form only.
    """
    expected = base64.b64encode(crc32c.to_bytes(4, "big")).decode("ascii")
    checked = False
    for field in ",".join(headers).split(",") if headers else ():
        algorithm, _, value = field.strip().partition("=")
        if algorithm == "crc32c" and value == expected:
            checked = True
        elif algorithm != "md5" or not md5_form(value):
            raise ScanError(f"x-goog-hash mismatch or unsupported algorithm: {algorithm!r}")
    if not checked:
        raise ScanError("missing x-goog-hash crc32c")


def copy_database(response, target, deadline: float) -> None:
    """Stream a size-limited database and verify the checksums before opening it."""
    remaining = MAX_DATABASE_BYTES
    table = crc32c_table()
    crc = 0xFFFFFFFF
    # read1 may return a short chunk before EOF. A byte per iteration is the lower bound.
    for _ in range(MAX_DATABASE_BYTES + 1):
        if time.monotonic() >= deadline:
            raise TimeoutError("database download deadline exceeded")
        chunk = response.read1(min(CHUNK_BYTES, remaining + 1))
        if len(chunk) > remaining:
            raise ScanError(f"database exceeds {MAX_DATABASE_BYTES} bytes")
        if not chunk:
            verify_hashes(response.headers.get_all("x-goog-hash", []), crc ^ 0xFFFFFFFF)
            return
        for byte in chunk:
            crc = table[(crc ^ byte) & 0xFF] ^ (crc >> 8)
        target.write(chunk)
        remaining -= len(chunk)
    raise ScanError("database did not reach EOF within the download bound")


def invalid_constant(value: str) -> None:
    """Reject the non-JSON NaN and infinity extensions of Python's decoder."""
    raise ValueError(f"invalid JSON number {value}")


def valid_timestamp(value: object) -> bool:
    """Check protobuf Timestamp syntax, calendar validity and UTC range."""
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.datetime.fromisoformat(value).astimezone(datetime.UTC)
    except (ValueError, OverflowError):
        return False
    return True


def check_json_scalar(value: object, path: str) -> None:
    """Reject unpaired surrogates and numbers outside protobuf Struct's double range."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError(f"{path}: invalid Unicode string") from exc
    elif isinstance(value, (int, float)) and abs(value) > sys.float_info.max:
        raise ValueError(f"{path}: number outside double range")


def check_scalar(value: object, rule: object, path: str) -> None:
    """Mirror protojson enum names and int32 values, including strict JSON scalar types."""
    if isinstance(rule, set):
        if isinstance(value, str) and value in rule:
            return
        if isinstance(value, int) and not isinstance(value, bool) and -(2**31) <= value < 2**31:
            return
        raise ValueError(f"{path}: invalid enum value")
    if rule is datetime.datetime:
        if not valid_timestamp(value):
            raise ValueError(f"{path}: invalid timestamp")
    elif rule is str and not isinstance(value, str):
        raise ValueError(f"{path}: expected string")
    else:
        check_json_scalar(value, path)


def advisory_fields(value: object, rule: object, path: str) -> Iterator[tuple[object, object, str]]:
    """Reject unknown message keys, allowing arbitrary keys only inside Structs."""
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected object")
    for key, child in value.items():
        if isinstance(rule, dict):
            if key not in rule:
                raise ValueError(f"{path}.{key}: unknown field")
            child_rule = rule[key]
        else:
            check_json_scalar(key, path)
            child_rule = object
        yield child, child_rule, f"{path}.{key}"


def advisory_children(
    value: object, rule: object, path: str
) -> Iterator[tuple[object, object, str]]:
    """Yield typed children lazily so even a wide array costs one stack frame."""
    if isinstance(rule, tuple) or (rule is object and isinstance(value, list)):
        if not isinstance(value, list):
            raise ValueError(f"{path}: expected array")
        item = object if rule is object else rule[0]
        for index, child in enumerate(value):
            yield child, item, f"{path}[{index}]"
    elif isinstance(rule, dict) or rule is dict or (rule is object and isinstance(value, dict)):
        yield from advisory_fields(value, rule, path)
    else:
        check_scalar(value, rule, path)


def check_advisory_fields(advisory: dict) -> None:
    """Walk the pinned Vulnerability schema, pushing and popping each JSON node once."""
    stack = [advisory_children(advisory, OSV_ADVISORY, "$")]
    for _ in range(2 * MAX_MEMBER_BYTES):
        child = next(stack[-1], None)
        if child is None:
            stack.pop()
            if not stack:
                return
        else:
            stack.append(advisory_children(*child))
    raise ValueError("advisory exceeds traversal bound")


def pypi_names(advisory: dict) -> set[str]:
    """Read the normalized PyPI names that selection uses, refusing any other shape there.

    Only this path is checked for every advisory. The full schema waits until an advisory
    names a pinned package, so a new field in an unrelated record cannot stop a caller.
    """
    affected = advisory.get("affected", [])
    if not isinstance(affected, list):
        raise ValueError("$.affected: expected array")
    names = set()
    for index, record in enumerate(affected):
        path = f"$.affected[{index}]"
        if not isinstance(record, dict):
            raise ValueError(f"{path}: expected object")
        package = record.get("package", {})
        if not isinstance(package, dict):
            raise ValueError(f"{path}.package: expected object")
        for key in ("name", "ecosystem"):
            if not isinstance(package.get(key, ""), str):
                raise ValueError(f"{path}.package.{key}: expected string")
        if package.get("ecosystem") == "PyPI":
            names.add(package_key(package.get("name", "")))
    return names


def check_advisory(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> dict:
    """Read through the ZIP CRC and check the advisory before the offline reader sees it."""
    if not member.filename.endswith(".json"):
        raise ScanError(f"{member.filename!r}: scanner requires a .json member")
    if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ScanError(f"{member.filename!r}: unsupported ZIP compression")
    if member.file_size > MAX_MEMBER_BYTES:
        raise ScanError(f"{member.filename!r}: exceeds {MAX_MEMBER_BYTES} bytes")
    try:
        with archive.open(member) as stream:
            data = stream.read(MAX_MEMBER_BYTES + 1)
        if len(data) != member.file_size:
            raise ValueError("incorrect uncompressed size")
        advisory = json.loads(
            data.decode("utf-8"), parse_constant=invalid_constant, object_pairs_hook=unique_fields
        )
        ident = advisory.get("id") if isinstance(advisory, dict) else None
        if not isinstance(ident, str) or not ident.strip():
            raise ValueError("$.id: expected an advisory object with a non-empty string id")
        pypi_names(advisory)
        return advisory
    except (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, zlib.error) as exc:
        raise ScanError(f"unreadable ZIP member {member.filename!r}: {exc}") from exc


def checked_advisories(path: Path) -> Iterator[dict]:
    """Apply identical ZIP, CRC, JSON and selection bounds at fetch and scan time."""
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DATABASE_BYTES:
            raise ScanError(f"expected a regular archive of at most {MAX_DATABASE_BYTES} bytes")
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if not 1 <= len(members) <= MAX_MEMBERS:
                raise ScanError(f"ZIP archive must have 1 to {MAX_MEMBERS} members")
            for member in members:
                yield check_advisory(archive, member)
    except zipfile.BadZipFile as exc:
        raise ScanError(f"{path}: unreadable ZIP archive: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise ScanError(f"{path}: {exc}") from exc


def publish_database(opener: Callable, url: str, target: Path) -> None:
    """Stage and validate the archive under the deadline, then replace the cache after it.

    The timer is off before the replacement, so a late deadline cannot report a failed
    fetch for a cache that already changed; nothing fallible runs after the replacement.
    """
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".part")
    staged = Path(name)
    published = False
    try:
        with io_deadline(DOWNLOAD_SECONDS, "database download") as deadline:
            with os.fdopen(handle, "wb") as out, opener(url, timeout=DOWNLOAD_SECONDS) as response:
                copy_database(response, out, deadline)
            for _ in checked_advisories(staged):
                pass
        staged.replace(target)
        published = True
    finally:
        if not published:
            staged.unlink(missing_ok=True)


def fetch(base: str, cache: Path, *, opener: Callable | None = None) -> None:
    """Publish the PyPI database atomically after checksum and advisory validation."""
    address = urllib.parse.urlsplit(base)
    if address.scheme != "https" or not address.hostname:
        raise ScanError("database URL must use HTTPS and name a host")
    if address.username is not None or address.query or address.fragment:
        raise ScanError("database URL must be a base URL without user info, query or fragment")
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open
    target = cache / DATABASE
    url = f"{base.rstrip('/')}/PyPI/all.zip"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        publish_database(opener, url, target)
    except urllib.error.HTTPError as exc:
        with exc:
            raise ScanError(f"PyPI: {exc}") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ScanError(f"PyPI: {exc}") from exc


def prepare_record(record: dict, spellings: dict[str, set[str]]) -> None:
    """Expose package ranges and add only equal pin spellings to explicit versions."""
    ranges = record.get("ranges", [])
    # Scalibr c80efcc25cd9 vulnerability.go:77-90 ends a range only at fixed or
    # last_affected, so a version at or above a limit would still be reported. Any
    # limit key fails closed, an empty one too: it still enters the event sort.
    package_ranges = [item for item in ranges if item.get("type") in PACKAGE_RANGES]
    if any("limit" in event for item in package_ranges for event in item.get("events", [])):
        raise ScanError("a package range has a limit event, which the pinned matcher ignores")
    # vulnerability.go:50-60 reads SEMVER events with the package's own PyPI ordering.
    if any(item.get("type") in ("SEMVER", 2) for item in package_ranges):
        raise ScanError("a package range uses SEMVER, which the pinned matcher orders as PyPI")
    # vulnerability.go:98-108 stops at the first range that is neither ECOSYSTEM nor
    # SEMVER, so only package ranges stay. Issue 316 tracks the upstream fix for GIT
    # (google/osv-scalibr 348577b7ef16, 2026-12-06).
    if package_ranges:
        record["ranges"] = package_ranges
    versions = record.get("versions", [])
    additions = set()
    for key in {version_key(listed) for listed in versions}:
        additions.update(spellings.get(key, ()))
    versions.extend(sorted(additions.difference(versions)))


def prepare_advisory(advisory: dict, names: dict[str, dict[str, set[str]]]) -> bool:
    """Prepare every pinned PyPI record and select its whole advisory.

    Scalibr c80efcc25cd9 zip.go:209-211 drops a record that protojson cannot read, without
    a message, so a selected advisory must pass the whole pinned schema first.
    """
    found = pypi_names(advisory)
    if "*" in found:
        raise ScanError(
            f"advisory {advisory.get('id')}: the PyPI wildcard package name is unsupported"
        )
    if not found.intersection(names):
        return False
    try:
        check_advisory_fields(advisory)
    except ValueError as exc:
        raise ScanError(f"advisory {advisory.get('id')}: {exc}") from exc
    selected = False
    for record in advisory.get("affected", []):
        package = record.get("package", {})
        name = package_key(package.get("name", ""))
        if package.get("ecosystem") == "PyPI" and name in names:
            # Scalibr c80efcc25cd9 vulnerability.go:155-167 compares PyPI
            # names literally with the extractor's normalized distribution.
            package["name"] = name
            try:
                prepare_record(record, names[name])
            except ScanError as exc:
                raise ScanError(f"advisory {advisory.get('id')} for {name}: {exc}") from exc
            selected = True
    return selected


def prepare_database(
    root: Path, advisories: Iterable[dict], pins: set[Pin], *, label: str = "PyPI"
) -> None:
    """Stream selected advisories into a private ZIP, leaving the verified cache intact."""
    names: dict[str, dict[str, set[str]]] = {}
    for name, version in pins:
        names.setdefault(package_key(name), {}).setdefault(version_key(version), set()).add(version)
    target = root / DATABASE
    target.parent.mkdir(parents=True)
    count = 0
    # An empty ZIP is a valid offline database in v2.7.1. Still check the inventory.
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for advisory in advisories:
            if prepare_advisory(advisory, names):
                archive.writestr(f"{count}.json", json.dumps(advisory))
                count += 1
    sys.stdout.write(
        f"{label} database prepared with {count} advisories for {len(names)} pinned names.\n"
    )


def synthetic_advisories(ids: dict[Pin, tuple[str, str]]) -> Iterator[dict]:
    """Challenge both preparation steps with a distinct advisory pair per pin."""
    for (name, version), (listed, ranged) in ids.items():
        package = {"name": name, "ecosystem": "PyPI"}
        # A leading zero on the first integer changes every accepted spelling,
        # even with a v prefix or epoch, without relying on the scanner stripping v.
        alternate = re.sub(r"(?=[0-9])", "0", version, count=1)
        yield {"id": listed, "affected": [{"package": package, "versions": [alternate]}]}
        ranges = [
            {
                "type": "GIT",
                "repo": "https://example.invalid/proof",
                "events": [{"introduced": "0"}],
            },
            {"type": "UNSPECIFIED", "events": [{"introduced": "0"}]},
            {"type": "ECOSYSTEM", "events": [{"introduced": version}, {"last_affected": version}]},
        ]
        yield {"id": ranged, "affected": [{"package": package, "ranges": ranges}]}
