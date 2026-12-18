# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check pinned Python requirements offline against a prepared PyPI database."""

from __future__ import annotations

import argparse
import base64
import codecs
import datetime
import hashlib
import http.client
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mel import category_problem, reason_problem

DATABASE = Path("osv-scalibr/PyPI/all.zip")
MAX_DATABASE_BYTES = 268435456
MAX_MEMBERS = 500_000
MAX_MEMBER_BYTES = 16 * 1024 * 1024
DOWNLOAD_SECONDS = 300
CHUNK_BYTES = 65536
MAX_CONFIG_BYTES = 1024 * 1024
MAX_REPORT_BYTES = 64 * 1024 * 1024
SCAN_SECONDS = 300
LOCAL_IO_SECONDS = 30
MAX_TRACKED_FILES = 20_000
MAX_TRACKED_BYTES = 16 * 1024 * 1024
MAX_LOCKFILES = 1024
MAX_LOCK_BYTES = 64 * 1024 * 1024
EXCEPTION_KEYS = frozenset({"id", "ignoreUntil", "reason"})
ADVISORY_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+")
CATEGORY_REASON = re.compile(r"category ([ABCD]): (\S.*)")
# The planted cases read this record only, so no change in the feed can fail or hide them.
PLANTED_ID = "HORISTES-PLANTED-1"
# Package range types; Range_Type also accepts protobuf numbers
# (ossf/osv-schema 6410c13304f9, vulnerability.pb.go:85-88).
PACKAGE_RANGES = ("SEMVER", "ECOSYSTEM", 2, 3)
RED_VERSION = "2026.7.22"
GREEN_VERSION = "2026.10.19"
# OSV-Scanner v2.7.1 pkg/osvscanner/internal/scanners/lockfile.go:47-79.
# Block parser overrides on known names. Discovery uses only is_requirements.
KNOWN_LOCKS = {
    "go.mod",
    "pom.xml",
    "Cargo.lock",
    "uv.lock",
    "packages.lock.json",
    "package-lock.json",
    "Pipfile.lock",
    "poetry.lock",
    "pdm.lock",
    "pylock.toml",
    "composer.lock",
    "npm-shrinkwrap.json",
    "apk-installed",
    "dpkg-status",
    "pubspec.lock",
    "package_config.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "buildscript-gradle.lockfile",
    "gradle.lockfile",
    "verification-metadata.xml",
    "mix.lock",
    "renv.lock",
    "deps.json",
    "packages.config",
    "conan.lock",
    "bun.lock",
    "Gemfile.lock",
    "gems.locked",
    "cabal.project.freeze",
    "stack.yaml.lock",
}
NON_LF_BREAK = re.compile(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]")
PACKAGE_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
PIN = r"==[ \t]*([A-Za-z0-9][A-Za-z0-9._!+-]*)"
HASH = r"--hash=[A-Za-z0-9]+:[A-Fa-f0-9]+"
HASH_LINE = re.compile(rf"(?:[ \t]+{HASH})+")
REQUIREMENT = re.compile(
    rf"({PACKAGE_NAME})(?:\[{PACKAGE_NAME}(?:,[ \t]*{PACKAGE_NAME})*\])?[ \t]*{PIN}"
    r"(?:[ \t]*;[ \t]*(?:sys_platform|python_version|python_full_version|os_name|platform_system)"
    r"""[ \t]*(?:==|!=|<=|>=|<|>)[ \t]*(?:'[^'$\r]+'|"[^"$\r]+"))?"""
    rf"(?:[ \t]+{HASH})*"
)
Pin = tuple[str, str]
# PyPA version specifiers, Normalization and the permissive appendix grammar.
# https://packaging.python.org/en/latest/specifications/version-specifiers/#normalization
# Local labels cannot equal an accepted public pin. The offline job uses only stdlib.
PUBLIC_VERSION = re.compile(
    r"v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:[._-]?(?P<pre>alpha|a|beta|b|preview|pre|c|rc)[._-]?(?P<pre_n>[0-9]*))?"
    r"(?:-(?P<implicit>[0-9]+)|[._-]?(?:post|rev|r)[._-]?(?P<post>[0-9]*))?"
    r"(?:[._-]?dev[._-]?(?P<dev>[0-9]*))?",
    re.ASCII | re.IGNORECASE,
)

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


class ScanError(ValueError):
    """The setup, exception list, or scan cannot be trusted."""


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


def verify_hashes(headers: list[str], md5: bytes, crc32c: int) -> None:
    """Check every Google Storage checksum, including repeated or combined headers."""
    actual = {
        "md5": base64.b64encode(md5).decode("ascii"),
        "crc32c": base64.b64encode(crc32c.to_bytes(4, "big")).decode("ascii"),
    }
    if not headers:
        raise ScanError("missing x-goog-hash")
    for field in ",".join(headers).split(","):
        algorithm, _, expected = field.strip().partition("=")
        if actual.get(algorithm) != expected:
            raise ScanError(f"x-goog-hash mismatch or unsupported algorithm: {algorithm!r}")


def copy_database(response, target, deadline: float) -> None:
    """Stream a size-limited database and verify the checksums before opening it."""
    remaining = MAX_DATABASE_BYTES
    md5 = hashlib.md5(usedforsecurity=False)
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
            verify_hashes(
                response.headers.get_all("x-goog-hash", []), md5.digest(), crc ^ 0xFFFFFFFF
            )
            return
        md5.update(chunk)
        for byte in chunk:
            crc = table[(crc ^ byte) & 0xFF] ^ (crc >> 8)
        target.write(chunk)
        remaining -= len(chunk)
    raise ScanError("database did not reach EOF within the download bound")


def invalid_constant(value: str) -> None:
    """Reject the non-JSON NaN and infinity extensions of Python's decoder."""
    raise ValueError(f"invalid JSON number {value}")


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate fields, which make the scanner's protobuf decoder skip an advisory."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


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
        if type(value) is int and -(2**31) <= value < 2**31:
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
        with io_deadline(DOWNLOAD_SECONDS, "database download") as deadline:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
                staged = Path(temporary) / target.name
                with opener(url, timeout=DOWNLOAD_SECONDS) as response, staged.open("wb") as out:
                    copy_database(response, out, deadline)
                for _ in checked_advisories(staged):
                    pass
                staged.replace(target)
    except urllib.error.HTTPError as exc:
        with exc:
            raise ScanError(f"PyPI: {exc}") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ScanError(f"PyPI: {exc}") from exc


def exception_id(entry: object, index: int, today: datetime.date) -> str:
    """Require one advisory and an exception still active under the scanner's cutoff."""
    if not isinstance(entry, dict):
        raise ScanError(f"entry {index} (id unavailable): expected a table")
    ident = entry.get("id")
    label = f"entry {index} (id {ident!r})"
    if set(entry) != EXCEPTION_KEYS:
        fields = ", ".join(sorted(set(entry) ^ EXCEPTION_KEYS))
        raise ScanError(f"{label}: missing or unsupported keys: {fields}")
    if not isinstance(ident, str) or not ADVISORY_ID.fullmatch(ident):
        raise ScanError(f"{label}: id must be a single non-empty advisory identifier")
    day = entry["ignoreUntil"]
    if type(day) is not datetime.date:
        raise ScanError(f"{label}: ignoreUntil must be a TOML local date")
    if day <= today:
        raise ScanError(f"{label}: scanner treats this exception as expired on {day}")
    reason = entry["reason"]
    match = CATEGORY_REASON.fullmatch(reason) if isinstance(reason, str) else None
    if match is None:
        raise ScanError(f"{label}: reason must be 'category <A|B|C|D>: <text>'")
    try:
        problem = reason_problem(match[2]) or category_problem(day, match[1], match[2], today)
    except ValueError as exc:
        raise ScanError(f"{label}: invalid category interval") from exc
    if problem:
        raise ScanError(f"{label}: {problem}")
    return ident


def validate_config(raw: bytes, today: datetime.date) -> None:
    try:
        config = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ScanError(f"invalid TOML: {exc}") from exc
    extra = config.keys() - {"IgnoredVulns"}
    if extra:
        raise ScanError(f"unsupported top-level TOML keys: {', '.join(sorted(extra))}")
    entries = config.get("IgnoredVulns", [])
    if not isinstance(entries, list):
        raise ScanError("IgnoredVulns must be an array of tables")
    seen = set()
    for index, entry in enumerate(entries, 1):
        ident = exception_id(entry, index, today)
        if ident in seen:
            raise ScanError(f"entry {index} (id {ident!r}): duplicate id")
        seen.add(ident)


def read_bounded(path: Path, limit: int) -> bytes:
    try:
        mode = path.stat().st_mode
    except FileNotFoundError as exc:
        if path.is_symlink():
            raise ScanError(f"{path!s}: dangling symlink") from exc
        raise
    if not stat.S_ISREG(mode):
        raise ScanError(f"{path!s}: expected a regular file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ScanError(f"{path!s}: exceeds {limit} bytes")
    return data


def check_config(path: Path, today: datetime.date) -> bytes:
    try:
        data = read_bounded(path, MAX_CONFIG_BYTES)
    except FileNotFoundError:
        data = b""
    try:
        validate_config(data, today)
    except ScanError as exc:
        raise ScanError(f"{path!s}: {exc}") from exc
    return data


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    ids: tuple[str, ...]
    ecosystem: str | None


@dataclass(frozen=True)
class Lockfile:
    path: Path
    parser: str = ""

    @classmethod
    def parse(cls, value: str) -> Lockfile:
        """Split an optional parser prefix from a caller path."""
        prefix, sep, path = value.partition(":")
        if not sep:
            prefix, path = "", prefix
        elif not re.fullmatch(r"[\w.-]+", prefix) or not path.strip():
            raise ScanError(f"invalid lock-file specifier: {value!r}")
        if ".." in Path(path).parts:
            raise ScanError(f"{path!r}: lock-file path contains a .. component")
        return cls(Path(os.path.abspath(path)), prefix)

    def argument(self) -> str:
        """Select the requirements extractor for nested filenames it cannot infer."""
        check_format(self)
        return f"requirements.txt:{self.path}"


def packages_in(source: dict) -> Iterator[Package]:
    """Retain the reported ecosystem for per-file validation, including missing values."""
    for entry in json_array(source["packages"]):
        package = entry["package"]
        ids = tuple(text_field(vuln["id"]) for vuln in json_array(entry.get("vulnerabilities", [])))
        name = text_field(package["name"])
        ecosystem = package.get("ecosystem")
        version = package.get("version")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"{name}: missing or invalid version")
        yield Package(name, version, ids, ecosystem)


def json_array(value: object) -> list:
    if not isinstance(value, list):
        raise ValueError("expected array")
    return value


def text_field(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("expected non-empty string")
    return value


def read_report(path: Path) -> dict[Path, list[Package]]:
    """Collect all package records by absolute source path without ambiguous JSON keys."""
    try:
        report = json.loads(read_bounded(path, MAX_REPORT_BYTES), object_pairs_hook=unique_fields)
        sources: dict[Path, list[Package]] = {}
        for result in json_array(report["results"]):
            source = Path(os.path.abspath(text_field(result["source"]["path"])))
            sources.setdefault(source, []).extend(packages_in(result))
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError) as exc:
        raise ScanError(f"unreadable scanner JSON: {exc}") from exc
    return sources


def run_scanner(
    scanner: Path, cache: Path, config: Path, locks: list[Lockfile], output: Path
) -> tuple[int, dict[Path, list[Package]]]:
    command = [
        str(scanner.absolute()),
        "scan",
        "source",
        "--offline",
        "--config",
        str(config),
        "--all-packages",
        "--format",
        "json",
        "--output-file",
        str(output),
    ]
    for lock in locks:
        command.extend(("-L", lock.argument()))
    env = {**os.environ, "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": str(cache.absolute())}
    try:
        run = subprocess.run(
            command, env=env, capture_output=True, check=False, timeout=SCAN_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScanError(f"cannot run scanner: {exc}") from exc
    if run.returncode not in (0, 1):
        detail = run.stderr[:4096].decode("utf-8", errors="replace").strip()
        raise ScanError(f"scanner exit {run.returncode}: {detail!r}")
    return run.returncode, read_report(output)


def is_requirements(path: Path) -> bool:
    """Select *requirements*.txt and any .txt below a requirements directory."""
    return path.name.endswith(".txt") and (
        "requirements" in path.name or "requirements" in path.parts[:-1]
    )


def check_format(lock: Lockfile) -> None:
    """Only allow a requirements override on a path without a known lock name."""
    name = lock.path.name
    if not lock.parser and is_requirements(lock.path):
        return
    known = name in KNOWN_LOCKS or re.fullmatch(
        r"pylock\..*\.toml|.*\.deps\.json|packages\..*\.lock\.json", name, re.DOTALL
    )
    if lock.parser == "requirements.txt" and not known:
        return
    raise ScanError(
        f"{lock.path}: unsupported format {lock.parser or name!r}, "
        "only requirements files are supported (issue 315)"
    )


def tracked_files() -> list[bytes]:
    """Read the caller's NUL-delimited Git index under the enclosing scan deadline."""
    try:
        with tempfile.TemporaryFile() as listing:
            subprocess.run(
                ["git", "ls-files", "-z"],
                stdout=listing,
                check=True,
                timeout=LOCAL_IO_SECONDS,
            )
            listing.seek(0)
            data = listing.read(MAX_TRACKED_BYTES + 1)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScanError(f"git ls-files failed: {exc}") from exc
    if len(data) > MAX_TRACKED_BYTES:
        raise ScanError(f"git ls-files output exceeds {MAX_TRACKED_BYTES} bytes")
    paths = data.split(b"\0", MAX_TRACKED_FILES + 1)
    if not paths[-1]:
        paths.pop()
    if len(paths) > MAX_TRACKED_FILES:
        count = data.count(b"\0")
        raise ScanError(f"{count} tracked files exceed cap of {MAX_TRACKED_FILES}")
    return paths


def require_listed_locks(locks: list[Lockfile]) -> None:
    """Report unsupported inputs alongside every omitted tracked requirements file."""
    errors = []
    for lock in locks:
        try:
            check_format(lock)
        except ScanError as exc:
            errors.append(str(exc))
    root = Path.cwd()
    listed = {lock.path for lock in locks}
    missing = []
    for raw in tracked_files():
        path = Path(os.fsdecode(raw))
        if is_requirements(path) and root / path not in listed:
            missing.append(str(path))
    if missing:
        errors.append(f"unlisted tracked requirements files: {missing!r}")
    if errors:
        raise ScanError("; ".join(errors))


def check_pin_spelling(path: Path, line: int, name: str, version: str) -> None:
    """Refuse invalid versions and downstream builds outside public release matching."""
    if PUBLIC_VERSION.fullmatch(version):
        return
    pin = f"{path}:{line}: {name}=={version}"
    if "+" in version:
        raise ScanError(f"{pin}: unsupported local version")
    raise ScanError(f"{pin}: expected a public PEP 440 version")


def strip_inline_comment(physical: str, path: Path, number: int) -> str:
    """Drop an inline comment, refusing one that precedes a line continuation.

    pip joins a line that ends in a backslash with the next one before it strips comments,
    unless the line itself starts as a comment, so the comment swallows the next line. The
    extractor strips the comment first and would read that line as a pin of its own.
    """
    raw = re.split(r"[ \t]#", physical, maxsplit=1)[0]
    joined = raw != physical and physical.endswith("\\") and not raw.startswith("#")
    if joined and raw.strip(" \t"):
        raise ScanError(
            f"{path}:{number}: unsupported requirement continuation after an inline comment"
        )
    return raw


def requirement_pins(content: str, path: Path) -> list[Pin]:
    """Accept only exact pins and their hash continuations, retaining physical line numbers."""
    pins = []
    continuation = 0
    separator = ""
    for number, raw in enumerate(content.split("\n"), 1):
        raw = strip_inline_comment(raw, path, number)
        if not raw.strip(" \t") or raw.startswith("#"):
            if continuation:
                raise ScanError(f"{path}:{continuation}: unsupported requirement continuation")
            continue
        line = raw.removesuffix("\\").rstrip(" \t")
        if continuation:
            if not HASH_LINE.fullmatch(separator + line):
                raise ScanError(f"{path}:{number}: unsupported requirement continuation")
        else:
            match = REQUIREMENT.fullmatch(line.lstrip(" \t"))
            if not match:
                raise ScanError(f"{path}:{number}: unsupported requirement syntax")
            check_pin_spelling(path, number, match[1], match[2])
            pins.append((match[1], match[2]))
        continuation = number if raw.endswith("\\") else 0
        # Scalibr joins physical lines without inserting a space before --hash.
        separator = " " if raw.endswith((" \\", "\t\\")) else ""
    if continuation:
        raise ScanError(f"{path}:{continuation}: unsupported requirement continuation")
    return pins


def check_requirements_encoding(raw: bytes, path: Path) -> None:
    """Inspect bytes before decoding so even a non-UTF-8 body gets a line diagnostic."""
    if raw.startswith(codecs.BOM_UTF8):
        raise ScanError(f"{path}:1: unsupported UTF-8 BOM (byte order mark)")
    if raw.startswith(
        (codecs.BOM_UTF32_BE, codecs.BOM_UTF32_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF16_LE)
    ):
        raise ScanError(f"{path}:1: unsupported UTF-16/32 BOM")
    # pip 26.2.2, pip/_internal/req/req_file.py:98,596-606.
    for number, line in enumerate(raw.split(b"\n", 2)[:2], 1):
        if line.startswith(b"#") and re.search(rb"coding[:=]\s*([-\w.]+)", line):
            raise ScanError(f"{path}:{number}: unsupported coding declaration")


def declared_pins(path: Path) -> list[Pin]:
    """Reject non-LF breaks before any parser can normalize or discard them."""
    try:
        raw = read_bounded(path, MAX_LOCK_BYTES)
        check_requirements_encoding(raw, path)
        content = raw.decode("utf-8")
        if match := NON_LF_BREAK.search(content):
            number = content.count("\n", 0, match.start()) + 1
            raise ScanError(f"{path}:{number}: only LF line breaks are supported")
        return requirement_pins(content, path)
    except ScanError:
        raise
    except (OSError, ValueError) as exc:
        raise ScanError(f"{path}: unreadable requirements: {exc}") from exc


def package_key(name: str) -> str:
    """Normalize distribution names per PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def pin_counts(pins: Iterable[Pin]) -> Counter[Pin]:
    """Preserve duplicate pins while normalizing distribution names."""
    return Counter((package_key(name), version) for name, version in pins)


def expected_pins(locks: list[Lockfile]) -> dict[Lockfile, Counter[Pin]]:
    """Check all formats before reading the caller's requirements."""
    for lock in locks:
        check_format(lock)
    return {lock: pin_counts(declared_pins(lock.path)) for lock in locks}


def ecosystem_failures(path: Path, packages: list[Package], expected: str) -> Iterator[str]:
    """Report each mismatched or absent ecosystem alongside its source and package."""
    for package in packages:
        if package.ecosystem != expected:
            yield (
                f"{path}: {package.name}: ecosystem {package.ecosystem or 'missing'!r}, "
                f"expected {expected}"
            )


def coverage_failures(
    lock: Lockfile, packages: list[Package], expected: dict[Lockfile, Counter[Pin]]
) -> list[str]:
    """Compare exact pins per file and reject repeated requirements."""
    failures = []
    if not packages:
        failures.append(f"no packages in scanner output for {lock.path}")
    check_format(lock)
    declared = expected[lock]
    failures.extend(ecosystem_failures(lock.path, packages, "PyPI"))
    reported = pin_counts((pkg.name, pkg.version) for pkg in packages)
    for label, counts in (("declared", declared), ("reported", reported)):
        duplicates = [pin for pin, count in counts.items() if count > 1]
        if duplicates:
            failures.append(f"{lock.path}: duplicate {label} pins: {duplicates!r}")
    if missing := declared - reported:
        failures.append(f"{lock.path}: missing packages in scanner output: {sorted(missing)!r}")
    if extra := reported - declared:
        failures.append(f"{lock.path}: unexpected packages in scanner output: {sorted(extra)!r}")
    return failures


def require_coverage(
    locks: list[Lockfile],
    results: dict[Path, list[Package]],
    expected: dict[Lockfile, Counter[Pin]] | None = None,
) -> None:
    """Check all listed files and reject packages with no verified source."""
    if expected is None:
        expected = expected_pins(locks)
    failures = []
    for lock in locks:
        failures.extend(coverage_failures(lock, results.get(lock.path, []), expected))
    for path in results.keys() - {lock.path for lock in locks}:
        for package in results[path]:
            failures.append(
                f"{path}: unexpected source for {package.name}, ecosystem {package.ecosystem!r}"
            )
    if failures:
        raise ScanError("; ".join(failures))


def version_key(version: str) -> str:
    """Compare public PEP 440 versions symmetrically, leaving other strings literal."""
    match = PUBLIC_VERSION.fullmatch(version.strip())
    if not match:
        return version

    def number(value: str) -> str:
        """Normalize decimal fields without an integer conversion size limit."""
        return value.lstrip("0") or "0"

    epoch = number(match["epoch"] or "")
    parts = [number(part) for part in match["release"].split(".")]
    for _ in range(len(parts) - 1):
        if parts[-1] != "0":
            break
        parts.pop()
    release = ".".join(parts)
    key = (epoch + "!" if epoch != "0" else "") + release
    if match["pre"]:
        label = match["pre"].lower()
        key += (label[0] if label[0] in "ab" else "rc") + number(match["pre_n"])
    post = match["implicit"] or match["post"]
    if post is not None:
        key += ".post" + number(post)
    if match["dev"] is not None:
        key += ".dev" + number(match["dev"])
    return key


def prepare_record(record: dict, spellings: dict[str, set[str]]) -> None:
    """Expose package ranges and add only equal pin spellings to explicit versions."""
    ranges = record.get("ranges", [])
    # Scalibr c80efcc25cd9 vulnerability.go:77-90 ends a range only at fixed or
    # last_affected, so a version at or above a limit would still be reported.
    package_ranges = [item for item in ranges if item.get("type") in PACKAGE_RANGES]
    if any(event.get("limit") for item in package_ranges for event in item.get("events", [])):
        raise ScanError("a package range has a limit event, which the pinned matcher ignores")
    # Remove with issue 316 after upgrading past google/osv-scalibr 348577b7ef16
    # (2026-12-06). The pinned matcher stops at GIT.
    if package_ranges:
        record["ranges"] = [item for item in ranges if item.get("type") not in ("GIT", 1)]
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
    if not pypi_names(advisory).intersection(names):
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
            {"type": "ECOSYSTEM", "events": [{"introduced": version}, {"last_affected": version}]},
        ]
        yield {"id": ranged, "affected": [{"package": package, "ranges": ranges}]}


def require_matches(
    scanner: Path, locks: list[Lockfile], expected: dict[Lockfile, Counter[Pin]], pins: set[Pin]
) -> None:
    """Require both synthetic IDs on each pin in each file, without caller exceptions."""
    ids = {
        pin: (f"SYNTHETIC-LIST-{i}", f"SYNTHETIC-RANGE-{i}") for i, pin in enumerate(sorted(pins))
    }
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        prepare_database(root, synthetic_advisories(ids), pins, label="Match proof")
        config = root / "empty.toml"
        config.write_bytes(b"")
        rc, results = run_scanner(scanner, root, config, locks, root / "proof.json")
    require_coverage(locks, results, expected)
    failures = []
    for lock in locks:
        for package in results[lock.path]:
            pin = (package_key(package.name), package.version)
            if not set(ids[pin]).issubset(package.ids):
                failures.append(f"{lock.path}: scanner does not match {pin[0]} {pin[1]}")
    if failures:
        raise ScanError("; ".join(failures))
    if rc != 1:
        raise ScanError(f"scanner exit {rc} disagrees with the match proof")


def report_findings(results: dict[Path, list[Package]]) -> bool:
    found = False
    for packages in results.values():
        for package in packages:
            if package.ids:
                found = True
                line = f"OSV finding: {package.name} {package.version}: {', '.join(package.ids)}"
                sys.stdout.write(line.replace("\r", r"\r").replace("\n", r"\n") + "\n")
    return found


def scan(
    scanner: Path, cache: Path, config: Path, lockfiles: list[str], today: datetime.date
) -> int:
    """Check tracked requirements and prove both match paths before scanning offline."""
    sys.stdout.write(
        "OSV scans requirements only. Other lock formats in this repository are not scanned.\n"
    )
    if len(lockfiles) > MAX_LOCKFILES:
        raise ScanError(f"expected 1 to {MAX_LOCKFILES} lock files")
    locks = [Lockfile.parse(item) for item in lockfiles]
    require_listed_locks(locks)
    if not locks:
        raise ScanError(f"expected 1 to {MAX_LOCKFILES} lock files")
    checked_config = check_config(config, today)
    expected = expected_pins(locks)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        pins = {pin for counts in expected.values() for pin in counts}
        prepare_database(root, checked_advisories(cache / DATABASE), pins)
        require_matches(scanner, locks, expected, pins)
        explicit = root / "scanner.toml"
        explicit.write_bytes(checked_config)
        rc, results = run_scanner(scanner, root, explicit, locks, root / "report.json")
    found = report_findings(results)
    require_coverage(locks, results, expected)
    if found != (rc == 1):
        raise ScanError(f"scanner exit {rc} disagrees with the vulnerability report")
    if rc == 0:
        sys.stdout.write(f"OSV scanned {len(locks)} listed requirements files.\n")
    return rc


def planted_advisory() -> dict:
    """The one synthetic advisory of the self-test: certifi RED_VERSION is affected."""
    package = {"name": "certifi", "ecosystem": "PyPI"}
    return {"id": PLANTED_ID, "affected": [{"package": package, "versions": [RED_VERSION]}]}


def planted_exception(day: datetime.date, *, dated: bool) -> bytes:
    expiry = f"ignoreUntil = {day}\n" if dated else ""
    return (
        f'[[IgnoredVulns]]\nid = "{PLANTED_ID}"\n' + expiry + 'reason = "category B: planted"\n'
    ).encode()


def require_undated_refusal(day: datetime.date, today: datetime.date) -> None:
    try:
        validate_config(planted_exception(day, dated=False), today)
    except ScanError as exc:
        if "ignoreUntil" in str(exc):
            return
        raise ScanError(f"planted undated exception refused for the wrong reason: {exc}") from exc
    raise ScanError("checker accepted the planted undated exception")


def planted_scan(
    scanner: Path, root: Path, label: str, version: str, config: bytes
) -> tuple[int, Package]:
    """Scan one planted certifi pin against nothing but the synthetic planted advisory.

    The downloaded feed is not read, so no advisory added to it or removed from it can fail or
    hide a case.
    """
    lock = Lockfile(root / f"{label}.txt", "requirements.txt")
    lock.path.write_text(f"certifi=={version}\n", encoding="utf-8")
    explicit = root / f"{label}.toml"
    explicit.write_bytes(config)
    try:
        prepared = root / label
        prepare_database(prepared, [planted_advisory()], {("certifi", version)}, label="Planted")
        rc, results = run_scanner(scanner, prepared, explicit, [lock], root / f"{label}.json")
        require_coverage([lock], results)
        packages = results[lock.path]
        if len(packages) != 1 or (packages[0].name, packages[0].version) != ("certifi", version):
            raise ScanError(f"expected certifi {version} in scanner output")
    except ScanError as exc:
        raise ScanError(f"planted {label}: {exc}") from exc
    return rc, packages[0]


def self_test(scanner: Path, today: datetime.date) -> None:
    """Prove the scanner on planted pins: red reported, clean and dated cases exit 0."""
    day = today + datetime.timedelta(days=1)
    dated = planted_exception(day, dated=True)
    validate_config(dated, today)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        rc, red = planted_scan(scanner, root, "red", RED_VERSION, b"")
        if rc != 1 or PLANTED_ID not in red.ids:
            raise ScanError("planted red scan must exit 1 with the known certifi advisory")
        for label, version, config in (
            ("green", GREEN_VERSION, b""),
            ("dated", RED_VERSION, dated),
        ):
            rc, package = planted_scan(scanner, root, label, version, config)
            if rc != 0 or package.ids:
                raise ScanError(f"planted {label} scan must exit 0 without findings")
    require_undated_refusal(day, today)
    sys.stdout.write("OSV self-test passed (red, green, dated and undated exceptions).\n")


def string_list(value: str) -> list[str]:
    try:
        items = json.loads(value)
    except (ValueError, RecursionError) as exc:
        raise argparse.ArgumentTypeError("expected a JSON array of strings") from exc
    if not isinstance(items, list) or any(not isinstance(s, str) or not s.strip() for s in items):
        raise argparse.ArgumentTypeError("expected a JSON array of non-empty strings")
    return items


def arguments() -> argparse.Namespace:
    """Parse the offline scan and its prerequisite commands."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    download = commands.add_parser("fetch")
    download.add_argument("--database-url", required=True)
    download.add_argument("--cache", type=Path, required=True)
    check = commands.add_parser("check-config")
    plant = commands.add_parser("self-test")
    run = commands.add_parser("scan")
    for command in (check, plant, run):
        command.add_argument(
            "--today", type=datetime.date.fromisoformat, default=datetime.date.today()
        )
    for command in (check, run):
        command.add_argument("--config", type=Path, default=Path("osv-scanner.toml"))
    for command in (plant, run):
        command.add_argument("--scanner", type=Path, required=True)
    run.add_argument("--cache", type=Path, required=True)
    run.add_argument("--lockfiles", type=string_list, required=True)
    return parser.parse_args()


def main() -> int:
    """Bound each CLI operation, including both scanner runs for caller files."""
    args = arguments()
    try:
        if args.command == "fetch":
            fetch(args.database_url, args.cache)
        elif args.command == "check-config":
            with io_deadline(LOCAL_IO_SECONDS, "configuration check"):
                check_config(args.config, args.today)
        elif args.command == "self-test":
            with io_deadline(3 * SCAN_SECONDS + LOCAL_IO_SECONDS, "self-test"):
                self_test(args.scanner, args.today)
        else:
            with io_deadline(2 * SCAN_SECONDS + LOCAL_IO_SECONDS, "scan"):
                return scan(args.scanner, args.cache, args.config, args.lockfiles, args.today)
    except (OSError, ValueError) as exc:
        message = str(exc).replace("\r", r"\r").replace("\n", r"\n")
        sys.stderr.write(f"OSV scan: {message}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
