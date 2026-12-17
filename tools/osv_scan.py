# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Gate explicit lock files on known vulnerabilities using a pinned offline OSV scanner.

Fetch whole ecosystem databases, validate the dated exception file, and verify
the scanner on planted requirements. Check each release against a synthetic
advisory before scanning the same files against the real cache. Tracked
unsupported locks block the scan whether listed or omitted.
"""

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
from mel import category_problem

ECOSYSTEMS = frozenset(
    {"PyPI", "npm", "Go", "crates.io", "Maven", "NuGet", "Packagist", "RubyGems"}
)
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
PLANTED_IDS = frozenset({"PYSEC-2026-4320", "GHSA-6q48-6c7w-9gw2"})
RED_VERSION = "2026.7.22"
GREEN_VERSION = "2026.10.19"
SUPPORTED_LOCKS = {
    "requirements.txt": "PyPI",
    "uv.lock": "PyPI",
    "package-lock.json": "npm",
    "Cargo.lock": "crates.io",
    "packages.lock.json": "NuGet",
}
# OSV-Scanner v2.7.1 pkg/osvscanner/internal/scanners/lockfile.go:47-79.
# Discover locks and installed/resolved inventories, excluding project manifests
# that specify build inputs (go.mod and pom.xml). Both still block parser overrides.
PROJECT_MANIFESTS = {"go.mod", "pom.xml"}
KNOWN_LOCKS = (
    SUPPORTED_LOCKS.keys()
    | PROJECT_MANIFESTS
    | {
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
)
# npm 12.2.3 @npmcli/arborist/lib/shrinkwrap.js:90-118,252-310,1043-1195.
NPM_COMMON = {
    "version",
    "resolved",
    "integrity",
    "dev",
    "optional",
    "devOptional",
    "peer",
    "extraneous",
}
NPM_LEGACY = NPM_COMMON | {"dependencies", "requires", "bundled"}
NPM_PACKAGE = NPM_COMMON | {
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
    # Workspace patterns, bundled names and accepted ranges describe no extra installs.
    "workspaces",
    "bundleDependencies",
    "acceptDependencies",
    "name",
    "peerDependenciesMeta",
    "funding",
    "engines",
    "os",
    "cpu",
    "libc",
    "_integrity",
    "license",
    "hasInstallScript",
    "bin",
    "deprecated",
    "inBundle",
}
# uv 48b0225da220, crates/uv-lock/src/lock/mod.rs, LockWire and PackageWire.
UV_LOCK = {
    "version",
    "revision",
    "requires-python",
    "resolution-markers",
    "supported-markers",
    "required-markers",
    "options",
    "conflicts",
    "manifest",
    "package",
}
# ResolverManifest (lines 6881–6919) describes inputs to resolution, never installs.
UV_MANIFEST = {
    "members",
    "default-groups",
    "group-requires-python",
    "requirements",
    "dependency-groups",
    "constraints",
    "overrides",
    "excludes",
    "build-constraints",
    "dependency-metadata",
}
UV_PACKAGE = {
    "name",
    "version",
    "source",
    "sdist",
    "wheels",
    "resolution-markers",
    "dependencies",
    "optional-dependencies",
    "dev-dependencies",
    "dependency-groups",
    "metadata",
    "default-groups",
    "group-requires-python",
}
UV_SOURCES = {"registry", "git", "url", "path", "directory", "editable", "virtual"}
UV_EDGE = {"name", "version", "source", "extra", "marker"}
UV_REQUEST = (UV_SOURCES - {"registry"}) | {
    "name",
    "extras",
    "groups",
    "marker",
    "specifier",
    "index",
    "conflict",
    "subdirectory",
}
NPM_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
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
# PyPA version specifiers, Appendix: Parsing version strings with regular expressions.
# https://packaging.python.org/en/latest/specifications/version-specifiers/#appendix-parsing-version-strings-with-regular-expressions
NUMBER = r"(?:0|[1-9][0-9]*)"
PUBLIC_VERSION = re.compile(
    rf"(?P<epoch>[1-9][0-9]*!)?(?P<release>{NUMBER}(?:\.{NUMBER})*)"
    rf"(?P<suffix>(?:(?:a|b|rc){NUMBER})?(?:\.post{NUMBER})?(?:\.dev{NUMBER})?)"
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
        check_advisory_fields(advisory)
        return advisory
    except (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, zlib.error) as exc:
        raise ScanError(f"unreadable ZIP member {member.filename!r}: {exc}") from exc


def checked_advisories(path: Path) -> Iterator[dict]:
    """Apply identical ZIP, CRC and schema bounds at fetch and cached spelling check."""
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


def fetch_database(base: str, ecosystem: str, cache: Path, opener: Callable) -> None:
    """Publish a database atomically only after every advisory passes validation."""
    if ecosystem not in ECOSYSTEMS:
        raise ScanError(f"unsupported ecosystem: {ecosystem!r}")
    target = cache / "osv-scalibr" / ecosystem / "all.zip"
    url = f"{base}/{ecosystem}/all.zip"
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
            raise ScanError(f"{ecosystem}: {exc}") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ScanError(f"{ecosystem}: {exc}") from exc


def fetch(base: str, ecosystems: list[str], cache: Path, *, opener: Callable | None = None) -> None:
    address = urllib.parse.urlsplit(base)
    if address.scheme != "https" or not address.hostname:
        raise ScanError("database URL must use HTTPS and name a host")
    if address.username is not None or address.query or address.fragment:
        raise ScanError("database URL must be a base URL without user info, query or fragment")
    if len(ecosystems) > len(ECOSYSTEMS) or set(ecosystems) - ECOSYSTEMS:
        raise ScanError(f"ecosystems must be selected from {', '.join(sorted(ECOSYSTEMS))}")
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open
    for ecosystem in dict.fromkeys(["PyPI", *ecosystems]):
        fetch_database(base.rstrip("/"), ecosystem, cache, opener)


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
        problem = category_problem(day, match[1], match[2], today)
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
        prefix, sep, path = value.partition(":")
        if not sep:
            return cls(Path(os.path.abspath(prefix)))
        if not re.fullmatch(r"[\w.-]+", prefix) or not path.strip():
            raise ScanError(f"invalid lock-file specifier: {value!r}")
        return cls(Path(os.path.abspath(path)), prefix)

    def argument(self) -> str:
        """Select the requirements extractor for nested filenames it cannot infer."""
        if supported_format(self) == "requirements.txt":
            return f"requirements.txt:{self.path}"
        return str(self.path)


def packages_in(source: dict) -> Iterator[Package]:
    """Retain the reported ecosystem for per-file validation, including missing values."""
    for entry in json_array(source["packages"]):
        package = entry["package"]
        ids = tuple(text_field(vuln["id"]) for vuln in json_array(entry.get("vulnerabilities", [])))
        name = text_field(package["name"])
        ecosystem = package.get("ecosystem")
        # Only an explicitly declared NuGet Project can match this empty version.
        project = ecosystem == "NuGet" and package.get("version") == ""
        yield Package(name, "" if project else release(package, name), ids, ecosystem)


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
    """Recognize Scalibr basenames and any .txt below a requirements directory."""
    return path.name.endswith(".txt") and (
        "requirements" in path.name or "requirements" in path.parts[:-1]
    )


def lock_format(lock: Lockfile) -> str:
    """Identify the filename independently of any requested parser."""
    name = lock.path.name
    if is_requirements(lock.path):
        return "requirements.txt"
    if name.startswith("pylock.") and name.endswith(".toml"):
        return "pylock.toml"
    return name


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


def is_lockfile(path: Path) -> bool:
    """Select standard locks and pinned requirements, including nested requirements trees."""
    kind = lock_format(Lockfile(path))
    return kind in KNOWN_LOCKS and kind not in PROJECT_MANIFESTS


def require_listed_locks(locks: list[Lockfile]) -> None:
    """Refuse all omitted tracked locks before running the caller's scanner."""
    root = Path.cwd()
    listed = {lock.path for lock in locks}
    missing = []
    for raw in tracked_files():
        path = Path(os.fsdecode(raw))
        if is_lockfile(path) and root / path not in listed:
            missing.append(str(path))
    if missing:
        raise ScanError(f"unlisted tracked lock files: {missing!r}")


def check_pin_spelling(path: Path, line: int, name: str, version: str) -> None:
    """Require canonical public versions, offering only unambiguous corrections."""
    if PUBLIC_VERSION.fullmatch(version):
        return
    pin = f"{path}:{line}: {name}=={version}"
    # pip 26.2.2 packaging/specifiers.py:969 retains explicit local labels.
    # Scalibr c80efcc25cd9 requirements.go:349 keeps them literally, so a
    # versions-only public advisory cannot match the downstream build.
    if "+" in version:
        raise ScanError(f"{pin}: unsupported local version")
    simple = re.sub(r"(?<![0-9])0+(?=[0-9])", "", version.lower().removeprefix("v"))
    simple = simple.removeprefix("0!")
    hint = f", use {simple}" if PUBLIC_VERSION.fullmatch(simple) else ""
    raise ScanError(f"{pin}: expected canonical PEP 440 version{hint}")


def requirement_pins(content: str, path: Path) -> list[Pin]:
    """Accept only exact pins and their hash continuations, retaining physical line numbers."""
    pins = []
    continuation = 0
    separator = ""
    for number, raw in enumerate(content.split("\n"), 1):
        raw = re.split(r"[ \t]#", raw, maxsplit=1)[0]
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


def check_fields(data: dict, allowed: set[str], section: str) -> None:
    """Fail closed on sections that the independent reader cannot account for."""
    unknown = data.keys() - allowed
    if unknown:
        raise ValueError(f"{section}: unsupported fields {sorted(unknown)!r}")


def schema_version(data: dict, versions: tuple[int, ...], key: str = "version") -> int:
    """Require a known integer layout, including strict JSON number types."""
    version = data.get(key)
    if type(version) is not int or version not in versions:
        raise ValueError(f"unsupported {key} {version!r}")
    return version


def release(entry: dict, name: str, key: str = "version") -> str:
    """Keep the package name in a missing or invalid version diagnostic."""
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}: missing or invalid {key}")
    return value


def cargo_pins(data: dict) -> list[Pin]:
    """Read every resolved package, including source-less members and Git checkouts."""
    if "patch" in data:
        raise ValueError("unsupported patch table (patch.unused)")
    check_fields(data, {"version", "package", "metadata"}, "Cargo.lock")
    if "version" in data:
        schema_version(data, (3, 4))
    # Legacy metadata stores checksums for package records, never additional installs.
    for key, value in data.get("metadata", {}).items():
        if not key.startswith("checksum ") or not isinstance(value, str):
            raise ValueError(f"unsupported Cargo metadata {key!r}")
    pins = []
    for entry in json_array(data["package"]):
        name = text_field(entry["name"])
        check_fields(entry, {"name", "version", "source", "checksum", "dependencies"}, name)
        pins.append((name, release(entry, name)))
    return pins


def check_uv_fields(entry: dict) -> None:
    """Check known edge and metadata fields without treating requests as resolutions."""
    metadata = entry.get("metadata", {})
    check_fields(
        metadata,
        {"requires-dist", "provides-extras", "requires-dev", "dependency-groups"},
        "metadata",
    )
    for section, direct, groups, fields in (
        (
            entry,
            "dependencies",
            ("optional-dependencies", "dev-dependencies", "dependency-groups"),
            UV_EDGE,
        ),
        (metadata, "requires-dist", ("requires-dev", "dependency-groups"), UV_REQUEST),
    ):
        arrays = [section.get(direct, [])]
        for group in groups:
            arrays.extend(section.get(group, {}).values())
        for edges in arrays:
            for edge in json_array(edges):
                check_fields(edge, fields, direct)


def uv_pins(data: dict) -> list[Pin]:
    """Match Scalibr's sole omission, the local virtual dot root, even if versioned."""
    check_fields(data, UV_LOCK, "uv.lock")
    schema_version(data, (1,))
    check_fields(data.get("manifest", {}), UV_MANIFEST, "manifest")
    pins = []
    for entry in json_array(data["package"]):
        name = text_field(entry["name"])
        check_fields(entry, UV_PACKAGE, name)
        check_uv_fields(entry)
        source = entry["source"]
        if source == {"virtual": "."}:
            if entry.get("sdist") or entry.get("wheels"):
                raise ValueError(f"{name}: virtual root declares distribution artifacts")
            continue
        check_fields(source, UV_SOURCES | {"subdirectory"}, f"{name} source")
        if len(source.keys() & UV_SOURCES) != 1 or (
            "subdirectory" in source and "url" not in source
        ):
            raise ValueError(f"{name}: ambiguous source")
        pins.append((name, release(entry, name)))
    return pins


def npm_pin(name: str, entry: dict, *, legacy: bool) -> Pin:
    """Resolve legacy aliases and require a release version independent of artifact URL."""
    version = release(entry, name)
    if legacy and version.startswith("npm:"):
        name, _, version = version[4:].rpartition("@")
    if not name or not NPM_VERSION.fullmatch(version):
        raise ValueError(f"{name}: unsupported npm version {entry['version']!r}")
    return name, version


def npm_name(location: str) -> str:
    """Infer a scoped or plain package name as Scalibr does for unnamed targets."""
    path = Path(location)
    scope = path.parent.name
    return f"{scope}/{path.name}" if scope.startswith("@") else path.name


def npm_link_target(location: str, entry: dict, packages: dict) -> str:
    """Only a local link with an independently counted target can omit its version."""
    check_fields(entry, {"link", "resolved"}, location)
    target = entry.get("resolved", "")
    if not target or ":" in target or target.startswith("/") or target not in packages:
        raise ValueError(f"{location}: invalid local link")
    if "link" in packages[target] or "resolved" in packages[target]:
        raise ValueError(f"{location}: expected local link target")
    return target


def npm_packages(packages: dict, workspaces: set[Pin]) -> tuple[list[Pin], dict[Pin, Pin]]:
    """Count link targets once and map v2 local file references to their releases."""
    installed = {}
    links = {}
    for location, entry in packages.items():
        if location == "":
            check_fields(entry, NPM_PACKAGE - {"resolved", "integrity"}, "packages root")
            continue
        if entry.get("link") is True:
            target = npm_link_target(location, entry, packages)
            links[npm_name(location), f"file:{target}"] = target
            continue
        check_fields(entry, NPM_PACKAGE, location)
        name = text_field(entry.get("name", npm_name(location)))
        installed[location] = npm_pin(name, entry, legacy=False)
    # Scalibr c80efcc25cd9 packagelockjson.go:227-232,289-292 treats
    # unresolved paths outside node_modules as local. Require a validated link too.
    targets = set(links.values())
    external = set()
    for location, pin in installed.items():
        if (
            location in targets
            and "node_modules" not in location.split("/")
            and "resolved" not in packages[location]
        ):
            workspaces.add(pin)
        else:
            external.add(pin)
    # A second installation of the same release must never inherit an exemption.
    workspaces.difference_update(external)
    return list(installed.values()), {key: installed[target] for key, target in links.items()}


def legacy_npm_pins(dependencies: dict, links: dict[Pin, Pin], workspaces: set[Pin]) -> list[Pin]:
    """Walk every nested dependencies map, bounded by the input size."""
    pins = []
    pending = [dependencies]
    for _ in range(MAX_LOCK_BYTES):
        if not pending:
            return pins
        for name, entry in pending.pop().items():
            check_fields(entry, NPM_LEGACY, name)
            link = links.get((name, release(entry, name)))
            if link and "resolved" not in entry:
                pins.append(link)
            else:
                pin = npm_pin(text_field(name), entry, legacy=True)
                workspaces.discard(pin)
                pins.append(pin)
            if "dependencies" in entry:
                pending.append(entry["dependencies"])
    raise ValueError("too many npm dependency maps")


def npm_pins(data: dict, workspaces: set[Pin]) -> list[Pin]:
    """In v2 both representations must independently declare the same release set."""
    version = schema_version(data, (1, 2, 3), "lockfileVersion")
    if not isinstance(data.get("requires", True), bool):
        raise ValueError("requires must be a boolean")
    fields = {"name", "version", "lockfileVersion", "requires"}
    if version != 1:
        fields.add("packages")
    if version != 3:
        fields.add("dependencies")
    check_fields(data, fields, "package-lock.json")
    if version == 1:
        return legacy_npm_pins(data["dependencies"], {}, workspaces)
    pins, links = npm_packages(data["packages"], workspaces)
    if version == 2 and set(pins) != set(legacy_npm_pins(data["dependencies"], links, workspaces)):
        raise ValueError("packages and dependencies disagree")
    return pins


def nuget_pins(data: dict) -> list[Pin]:
    """Match even the empty version Scalibr emits for a local Project reference."""
    schema_version(data, (1, 2))
    check_fields(data, {"version", "dependencies"}, "packages.lock.json")
    pins = []
    for group in data["dependencies"].values():
        for name, entry in group.items():
            check_fields(
                entry, {"type", "requested", "resolved", "contentHash", "dependencies"}, name
            )
            local = entry.get("type") == "Project" and entry.keys() <= {"type", "dependencies"}
            version = "" if local else release(entry, name, "resolved")
            pins.append((text_field(name), version))
    return pins


def check_requirements_encoding(raw: bytes, path: Path) -> None:
    """Inspect bytes before decoding so even a non-UTF-8 body gets a line diagnostic."""
    if raw.startswith(
        (codecs.BOM_UTF32_BE, codecs.BOM_UTF32_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF16_LE)
    ):
        raise ScanError(f"{path}:1: unsupported UTF-16/32 BOM")
    # pip 26.2.2, pip/_internal/req/req_file.py:98,596-606. Also check after a UTF-8 BOM.
    for number, line in enumerate(raw.removeprefix(codecs.BOM_UTF8).split(b"\n", 2)[:2], 1):
        if line.startswith(b"#") and re.search(rb"coding[:=]\s*([-\w.]+)", line):
            raise ScanError(f"{path}:{number}: unsupported coding declaration")


def declared_pins(path: Path, kind: str, *, workspaces: set[Pin] | None = None) -> list[Pin]:
    """Reject non-LF breaks before any parser can normalize or discard them."""
    try:
        raw = read_bounded(path, MAX_LOCK_BYTES)
        if kind == "requirements.txt":
            check_requirements_encoding(raw, path)
        content = raw.decode("utf-8-sig")
        if match := NON_LF_BREAK.search(content):
            number = content.count("\n", 0, match.start()) + 1
            raise ScanError(f"{path}:{number}: only LF line breaks are supported")
        if kind == "requirements.txt":
            return requirement_pins(content, path)
        if kind == "Cargo.lock":
            return cargo_pins(tomllib.loads(content))
        if kind == "uv.lock":
            return uv_pins(tomllib.loads(content))
        data = json.loads(content, object_pairs_hook=unique_fields, parse_constant=invalid_constant)
        if kind == "package-lock.json":
            return npm_pins(data, workspaces if workspaces is not None else set())
        if kind == "packages.lock.json":
            return nuget_pins(data)
        raise ValueError(f"no parser for {kind!r}")
    except ScanError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ScanError(f"{path}: unreadable {kind}: {exc}") from exc


def package_key(name: str, kind: str) -> str:
    """Use PEP 503 normalization only for Python distributions."""
    if SUPPORTED_LOCKS[kind] == "PyPI":
        return re.sub(r"[-_.]+", "-", name).lower()
    if kind == "packages.lock.json":
        return name.lower()
    return name


def pin_counts(pins: Iterable[Pin], kind: str) -> Counter[Pin]:
    """Count repeated requirements but compare structured releases as sets."""
    normalized = ((package_key(name, kind), version) for name, version in pins)
    return Counter(normalized if kind == "requirements.txt" else set(normalized))


def supported_format(lock: Lockfile) -> str:
    """Require an independent parser for the effective format, including overrides."""
    kind = lock_format(lock)
    if lock.parser:
        if lock.parser != "requirements.txt" or (kind in KNOWN_LOCKS and kind != lock.parser):
            raise ScanError(f"{lock.path}: unsupported parser {lock.parser!r} for {kind!r}")
        return lock.parser
    if kind not in SUPPORTED_LOCKS:
        raise ScanError(f"{lock.path}: unsupported lock format {kind!r}")
    return kind


@dataclass(frozen=True)
class Releases:
    """Keep local projects in the inventory even when they have no advisory lookup."""

    counts: Counter[Pin]
    required: set[Pin]


def expected_pins(locks: list[Lockfile]) -> dict[Lockfile, Releases]:
    """Validate every listed format and its declarations before running the scanner."""
    expected = {}
    for lock in locks:
        kind = supported_format(lock)
        local: set[Pin] = set()
        pins = declared_pins(lock.path, kind, workspaces=local)
        counts = pin_counts(pins, kind)
        # Scalibr c80efcc25cd9 packageslockjson.go:149 uses info.Resolved.
        # Only a validated Project reference can declare the empty version.
        if kind == "packages.lock.json":
            local.update(pin for pin in counts if pin[1] == "")
        expected[lock] = Releases(counts, counts.keys() - local)
    return expected


def ecosystem_failures(path: Path, packages: list[Package], expected: str) -> Iterator[str]:
    """Report each mismatched or absent ecosystem alongside its source and package."""
    for package in packages:
        if package.ecosystem != expected:
            yield (
                f"{path}: {package.name}: ecosystem {package.ecosystem or 'missing'!r}, "
                f"expected {expected}"
            )


def coverage_failures(
    lock: Lockfile, packages: list[Package], expected: dict[Lockfile, Releases]
) -> list[str]:
    """Compare release sets per file and reject repeated requirements."""
    failures = []
    if not packages:
        failures.append(f"no packages in scanner output for {lock.path}")
    kind = supported_format(lock)
    declared = expected[lock].counts
    failures.extend(ecosystem_failures(lock.path, packages, SUPPORTED_LOCKS[kind]))
    reported = pin_counts(((pkg.name, pkg.version) for pkg in packages), kind)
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
    expected: dict[Lockfile, Releases] | None = None,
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
    """Drop only trailing release zeros, preserving epochs and pre/post/dev suffixes."""
    # pip 26.2.2 packaging/version.py:1198-1207. Scalibr c80efcc25cd9
    # osvlocal/internal/vulns/vulnerability.go:137-148 compares strings except for v.
    match = PUBLIC_VERSION.fullmatch(version)
    if not match:
        return version
    parts = match["release"].split(".")
    for _ in range(len(parts) - 1):
        if parts[-1] != "0":
            break
        parts.pop()
    return (match["epoch"] or "") + ".".join(parts) + match["suffix"]


def listed_versions(cache: Path, names: set[str]) -> Iterator[tuple[str, str, str]]:
    """Stream explicit PyPI versions for pinned distributions, retaining the source ID."""
    for advisory in checked_advisories(cache / "osv-scalibr" / "PyPI" / "all.zip"):
        for record in advisory.get("affected", []):
            package = record.get("package", {})
            if package.get("ecosystem") != "PyPI":
                continue
            name = package_key(package.get("name", ""), "requirements.txt")
            if name in names:
                for listed in record.get("versions", []):
                    yield name, listed, advisory["id"]


def check_listed_versions(cache: Path, expected: dict[Lockfile, Releases]) -> None:
    """Compare handwritten pins to the cached PyPI versions in a single bounded pass."""
    pins: dict[Pin, list[tuple[Path, str]]] = {}
    for lock, releases in expected.items():
        if supported_format(lock) != "requirements.txt":
            continue
        for name, version in releases.required:
            key = version_key(version)
            pins.setdefault((name, key), []).append((lock.path, version))
    if not pins:
        return
    for name, listed, ident in listed_versions(cache, {name for name, _ in pins}):
        for path, version in pins.get((name, version_key(listed)), []):
            if version != listed:
                raise ScanError(
                    f"{path}: {name}=={version} differs from {ident} listed version {listed}"
                )


def synthetic_database(root: Path, expected: dict[Lockfile, Releases]) -> dict[str, dict[Pin, str]]:
    """Write one versions-only advisory per distinct ecosystem, name and version."""
    # Empty archives let the scanner report unexpected ecosystems (including GIT)
    # so require_coverage can identify the offending file and package.
    ids: dict[str, dict[Pin, str]] = {eco: {} for eco in {"GIT", *SUPPORTED_LOCKS.values()}}
    releases = {
        (SUPPORTED_LOCKS[supported_format(lock)], pin)
        for lock, declared in expected.items()
        for pin in declared.required
    }
    for index, (ecosystem, pin) in enumerate(sorted(releases)):
        ids[ecosystem][pin] = f"SYNTHETIC-{index}"
    for ecosystem, entries in ids.items():
        directory = root / "osv-scalibr" / ecosystem
        directory.mkdir(parents=True)
        with zipfile.ZipFile(directory / "all.zip", "w") as archive:
            for (name, version), ident in entries.items():
                package = {"ecosystem": ecosystem, "name": name}
                advisory = {
                    "id": ident,
                    "modified": "2026-01-01T00:00:00Z",
                    "affected": [{"package": package, "versions": [version]}],
                }
                archive.writestr(f"{ident}.json", json.dumps(advisory))
    return ids


def require_matches(
    scanner: Path, locks: list[Lockfile], expected: dict[Lockfile, Releases]
) -> None:
    """Prove per-file advisory matching in one isolated scan before trusting real results."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        ids = synthetic_database(root, expected)
        config = root / "empty.toml"
        config.write_bytes(b"")
        rc, results = run_scanner(scanner, root, config, locks, root / "proof.json")
    require_coverage(locks, results, expected)
    failures = []
    for lock in locks:
        kind = supported_format(lock)
        entries = ids[SUPPORTED_LOCKS[kind]]
        matched = set()
        for package in results[lock.path]:
            pin = (package_key(package.name, kind), package.version)
            if pin in entries and entries[pin] in package.ids:
                matched.add(pin)
        for name, version in sorted(expected[lock].required - matched):
            failures.append(f"{lock.path}: scanner does not match {name} {version}")
    if failures:
        raise ScanError("; ".join(failures))
    if (rc == 1) != any(ids.values()):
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
    """Check checkout coverage and exceptions before scanning the listed lock files."""
    if len(lockfiles) > MAX_LOCKFILES:
        raise ScanError(f"expected 1 to {MAX_LOCKFILES} lock files")
    locks = [Lockfile.parse(item) for item in lockfiles]
    require_listed_locks(locks)
    if not locks:
        raise ScanError(f"expected 1 to {MAX_LOCKFILES} lock files")
    checked_config = check_config(config, today)
    expected = expected_pins(locks)
    check_listed_versions(cache, expected)
    require_matches(scanner, locks, expected)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        explicit = root / "scanner.toml"
        explicit.write_bytes(checked_config)
        rc, results = run_scanner(scanner, cache, explicit, locks, root / "report.json")
    found = report_findings(results)
    require_coverage(locks, results, expected)
    if found != (rc == 1):
        raise ScanError(f"scanner exit {rc} disagrees with the vulnerability report")
    if rc == 0:
        sys.stdout.write(f"OSV scanned {len(locks)} listed lock files.\n")
    return rc


def planted_exception(day: datetime.date, *, dated: bool) -> bytes:
    expiry = f"ignoreUntil = {day}\n" if dated else ""
    return (
        '[[IgnoredVulns]]\nid = "PYSEC-2026-4320"\n' + expiry + 'reason = "category B: planted"\n'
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
    scanner: Path, cache: Path, root: Path, label: str, version: str, config: bytes
) -> tuple[int, Package]:
    lock = Lockfile(root / f"{label}.txt", "requirements.txt")
    lock.path.write_text(f"certifi=={version}\n", encoding="utf-8")
    explicit = root / f"{label}.toml"
    explicit.write_bytes(config)
    try:
        rc, results = run_scanner(scanner, cache, explicit, [lock], root / f"{label}.json")
        require_coverage([lock], results)
        packages = results[lock.path]
        if len(packages) != 1 or (packages[0].name, packages[0].version) != ("certifi", version):
            raise ScanError(f"expected certifi {version} in scanner output")
    except ScanError as exc:
        raise ScanError(f"planted {label}: {exc}") from exc
    return rc, packages[0]


def self_test(scanner: Path, cache: Path, today: datetime.date) -> None:
    day = today + datetime.timedelta(days=1)
    dated = planted_exception(day, dated=True)
    validate_config(dated, today)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        rc, red = planted_scan(scanner, cache, root, "red", RED_VERSION, b"")
        if rc != 1 or not PLANTED_IDS.intersection(red.ids):
            raise ScanError("planted red scan must exit 1 with the known certifi advisory")
        rc, green = planted_scan(scanner, cache, root, "green", GREEN_VERSION, b"")
        if rc != 0 or green.ids:
            raise ScanError("planted green scan must exit 0 without certifi advisories")
        rc, ignored = planted_scan(scanner, cache, root, "dated", RED_VERSION, dated)
        if rc != 0 or ignored.ids:
            raise ScanError("planted dated exception must clear the certifi advisory")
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
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    download = commands.add_parser("fetch")
    download.add_argument("--database-url", required=True)
    download.add_argument("--ecosystems", type=string_list, default=["PyPI"])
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
        command.add_argument("--cache", type=Path, required=True)
    run.add_argument("--lockfiles", type=string_list, required=True)
    return parser.parse_args()


def main() -> int:
    """Bound each CLI operation, including both scanner runs for caller files."""
    args = arguments()
    try:
        if args.command == "fetch":
            fetch(args.database_url, args.ecosystems, args.cache)
        elif args.command == "check-config":
            with io_deadline(LOCAL_IO_SECONDS, "configuration check"):
                check_config(args.config, args.today)
        elif args.command == "self-test":
            with io_deadline(3 * SCAN_SECONDS + LOCAL_IO_SECONDS, "self-test"):
                self_test(args.scanner, args.cache, args.today)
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
