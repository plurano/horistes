# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Gate explicit lock files on known vulnerabilities using a pinned offline OSV scanner.

Fetch whole ecosystem databases, validate the dated exception file, and verify
the scanner on planted requirements. Compare pins and ecosystems for requirements,
package-lock.json, Cargo.lock, uv.lock and packages.lock.json. Tracked unsupported
locks block the scan whether listed or omitted.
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
# Discovery must still flag omitted files when a parser is unavailable.
TRACKED_LOCKS = SUPPORTED_LOCKS.keys() | {
    "Pipfile.lock",
    "poetry.lock",
    "pdm.lock",
    "pylock.toml",
    "composer.lock",
    "npm-shrinkwrap.json",
}
# OSV-Scanner v2.7.1 pkg/osvscanner/internal/scanners/lockfile.go:47-79.
KNOWN_LOCKS = TRACKED_LOCKS | {
    "apk-installed",
    "dpkg-status",
    "pubspec.lock",
    "package_config.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "pom.xml",
    "buildscript-gradle.lockfile",
    "gradle.lockfile",
    "verification-metadata.xml",
    "mix.lock",
    "renv.lock",
    "deps.json",
    "packages.config",
    "conan.lock",
    "go.mod",
    "bun.lock",
    "Gemfile.lock",
    "gems.locked",
    "cabal.project.freeze",
    "stack.yaml.lock",
}
CARGO_REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
# npm 12.2.3 @npmcli/arborist/lib/shrinkwrap.js:90-118,252-310,1043-1195.
NPM_REQUESTS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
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
    *NPM_REQUESTS,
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
PYPI_SOURCE = {"registry": "https://pypi.org/simple"}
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


def check_advisory(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> None:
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
    except (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, zlib.error) as exc:
        raise ScanError(f"unreadable ZIP member {member.filename!r}: {exc}") from exc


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
                with zipfile.ZipFile(staged) as archive:
                    members = archive.infolist()
                    if not 1 <= len(members) <= MAX_MEMBERS:
                        raise ScanError(f"ZIP archive must have 1 to {MAX_MEMBERS} members")
                    for member in members:
                        check_advisory(archive, member)
                staged.replace(target)
    except zipfile.BadZipFile as exc:
        raise ScanError(f"{ecosystem}: unreadable ZIP archive: {exc}") from exc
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
        yield Package(
            text_field(package["name"]),
            text_field(package["version"]),
            ids,
            package.get("ecosystem"),
        )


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
    return lock_format(Lockfile(path)) in TRACKED_LOCKS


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


def check_reference(index: dict[str, set[str]], name: str, version: str = "") -> None:
    """Require a matching release, or an unambiguous target for an unversioned edge."""
    versions = index.get(name, set())
    matches = version in versions if version else len(versions) == 1
    if not matches:
        raise ValueError(f"unresolved dependency {name} {version!r}")


def cargo_pins(data: dict) -> list[Pin]:
    """Count all package records, including source-less workspace members."""
    if "patch" in data:
        raise ValueError("unsupported patch table (patch.unused)")
    check_fields(data, {"version", "package"}, "Cargo.lock")
    if "version" in data:
        schema_version(data, (3, 4))
    pins = []
    index: dict[str, set[str]] = {}
    packages = json_array(data["package"])
    for entry in packages:
        name = text_field(entry["name"])
        check_fields(entry, {"name", "version", "source", "checksum", "dependencies"}, name)
        source = entry.get("source")
        if source not in (None, CARGO_REGISTRY):
            raise ValueError(f"{name}: unsupported source {source!r}")
        version = release(entry, name)
        index.setdefault(name, set()).add(version)
        pins.append((name, version))
    for entry in packages:
        for edge in json_array(entry.get("dependencies", [])):
            parts = text_field(edge).split(" ", 2)
            if len(parts) == 3 and parts[2] != f"({CARGO_REGISTRY})":
                raise ValueError(f"unsupported dependency source {edge!r}")
            check_reference(index, parts[0], parts[1] if len(parts) > 1 else "")
    return pins


def uv_edges(entry: dict, direct: str, groups: tuple[str, ...]) -> Iterator[dict]:
    """Read ordinary, optional and grouped dependency lists and their metadata aliases."""
    yield from json_array(entry.get(direct, []))
    for key in groups:
        for edges in entry.get(key, {}).values():
            yield from json_array(edges)


def check_uv_dependencies(entry: dict, index: dict[str, set[str]]) -> None:
    """Resolve lock edges and check exact metadata requirements against locked releases."""
    groups = ("optional-dependencies", "dev-dependencies", "dependency-groups")
    for edge in uv_edges(entry, "dependencies", groups):
        name = package_key(text_field(edge["name"]), "uv.lock")
        check_fields(edge, {"name", "version", "source", "extra", "marker"}, name)
        if "source" in edge and edge["source"] != PYPI_SOURCE:
            raise ValueError(f"{name}: unsupported source {edge['source']!r}")
        version = release(edge, name) if "version" in edge else ""
        check_reference(index, name, version)
    metadata = entry.get("metadata", {})
    check_fields(
        metadata,
        {"requires-dist", "provides-extras", "requires-dev", "dependency-groups"},
        "metadata",
    )
    for edge in uv_edges(metadata, "requires-dist", ("requires-dev", "dependency-groups")):
        name = package_key(text_field(edge["name"]), "uv.lock")
        check_fields(edge, {"name", "extras", "groups", "marker", "specifier", "conflict"}, name)
        for spec in edge.get("specifier", "").split(","):
            if spec.strip().startswith("=="):
                check_reference(index, name, spec.strip()[2:].strip())


def uv_pins(data: dict) -> list[Pin]:
    """Only the unversioned virtual project root represents no release to scan."""
    check_fields(
        data,
        {
            "version",
            "revision",
            "requires-python",
            "resolution-markers",
            "supported-markers",
            "required-markers",
            "options",
            "conflicts",
            "package",
        },
        "uv.lock",
    )
    schema_version(data, (1,))
    pins = []
    index: dict[str, set[str]] = {}
    packages = json_array(data["package"])
    for entry in packages:
        name = text_field(entry["name"])
        check_fields(
            entry,
            {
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
            },
            name,
        )
        source = entry.get("source")
        if source == {"virtual": "."} and "version" not in entry:
            continue
        if source != PYPI_SOURCE:
            raise ValueError(f"{name}: unsupported source {source!r}")
        version = release(entry, name)
        pins.append((name, version))
        index.setdefault(package_key(name, "uv.lock"), set()).add(version)
    for entry in packages:
        check_uv_dependencies(entry, index)
    return pins


def npm_pin(name: str, entry: dict, *, legacy: bool) -> Pin:
    """Resolve npm aliases and reject non-release versions and non-registry sources."""
    version = release(entry, name)
    if legacy and version.startswith("npm:"):
        name, _, version = version[4:].rpartition("@")
    if not name or not NPM_VERSION.fullmatch(version):
        raise ValueError(f"{name}: unsupported npm version {entry['version']!r}")
    if "resolved" in entry:
        resolved = text_field(entry["resolved"])
        filename = f"{name.rsplit('/', 1)[-1]}-{version}.tgz"
        if resolved != f"https://registry.npmjs.org/{name}/-/{filename}":
            raise ValueError(f"{name}: unsupported resolved source {resolved!r}")
    return name, version


def npm_references(entry: dict, keys: tuple[str, ...]) -> Iterator[Pin]:
    """Cross-check exact requests in dependency metadata, including root and alias requests."""
    for key in keys:
        for name, request in entry.get(key, {}).items():
            version = text_field(request).strip()
            if version.startswith("npm:"):
                name, _, version = version[4:].rpartition("@")
            if ":" in version or "/" in version:
                raise ValueError(f"{key}: unsupported source for {name} {version!r}")
            version = version.removeprefix("=").strip().removeprefix("v")
            # Bare major or major.minor requests are ranges, unlike resolved versions.
            if version.split("-", 1)[0].count(".") == 2 and NPM_VERSION.fullmatch(version):
                yield text_field(name), version


def npm_packages(packages: dict) -> list[Pin]:
    """Count all installed records and check the project's dependency requests too."""
    pins = []
    references = set()
    for location, entry in packages.items():
        check_fields(entry, NPM_PACKAGE, location or "packages root")
        references.update(npm_references(entry, NPM_REQUESTS))
        if location == "":
            continue
        path = Path(location)
        if "node_modules" not in path.parts[:-1]:
            raise ValueError(f"unsupported workspace path {location!r}")
        scope = path.parent.name
        inferred = f"{scope}/{path.name}" if scope.startswith("@") else path.name
        pins.append(npm_pin(text_field(entry.get("name", inferred)), entry, legacy=False))
    if missing := references - set(pins):
        raise ValueError(f"unresolved packages dependencies {sorted(missing)!r}")
    return pins


def legacy_npm_pins(dependencies: dict) -> list[Pin]:
    """Walk every nested dependencies map, bounded by the input size."""
    pins = []
    references = set()
    pending = [dependencies]
    for _ in range(MAX_LOCK_BYTES):
        if not pending:
            if missing := references - set(pins):
                raise ValueError(f"unresolved requires dependencies {sorted(missing)!r}")
            return pins
        for name, entry in pending.pop().items():
            check_fields(entry, NPM_LEGACY, name)
            pins.append(npm_pin(text_field(name), entry, legacy=True))
            references.update(npm_references(entry, ("requires",)))
            if "dependencies" in entry:
                pending.append(entry["dependencies"])
    raise ValueError("too many npm dependency maps")


def npm_pins(data: dict) -> list[Pin]:
    """In v2 both representations must independently declare the same releases."""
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
        return legacy_npm_pins(data["dependencies"])
    pins = npm_packages(data["packages"])
    if version == 2 and Counter(pins) != Counter(legacy_npm_pins(data["dependencies"])):
        raise ValueError("packages and dependencies disagree")
    return pins


def check_nuget_request(name: str, request: str, resolved: dict[str, str]) -> None:
    """A plain NuGet version is a minimum. Square brackets around one value pin it."""
    version = resolved.get(name.lower())
    if not version or (re.fullmatch(r"\[[^,\]]+\]", request) and version != request[1:-1]):
        raise ValueError(f"{name}: requested {request!r}, resolved {version!r}")


def nuget_pins(data: dict) -> list[Pin]:
    """Read each target and preserve the per-file prohibition on duplicate pins."""
    schema_version(data, (1, 2))
    check_fields(data, {"version", "dependencies"}, "packages.lock.json")
    pins = []
    seen = set()
    for target, group in data["dependencies"].items():
        resolved = {}
        for name, entry in group.items():
            check_fields(
                entry, {"type", "requested", "resolved", "contentHash", "dependencies"}, name
            )
            if entry.get("type", "").lower() == "project":
                raise ValueError(f"{target}: {name}: unsupported Project dependency")
            version = release(entry, name, "resolved")
            key = (text_field(name).lower(), version)
            if key in seen or name.lower() in resolved:
                raise ValueError(f"{target}: duplicate declared pin {name} {version}")
            seen.add(key)
            resolved[name.lower()] = version
            pins.append((name, version))
        for name, entry in group.items():
            if "requested" in entry:
                check_nuget_request(name, text_field(entry["requested"]), resolved)
            for dep, request in entry.get("dependencies", {}).items():
                check_nuget_request(dep, text_field(request), resolved)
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


def declared_pins(path: Path, kind: str) -> list[Pin]:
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
            return npm_pins(data)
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
    """Normalize names only, preserving exact versions and multiplicity."""
    return Counter((package_key(name, kind), version) for name, version in pins)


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


def expected_pins(locks: list[Lockfile]) -> dict[Lockfile, Counter[Pin]]:
    """Validate every listed format and its declarations before running the scanner."""
    expected = {}
    for lock in locks:
        kind = supported_format(lock)
        expected[lock] = pin_counts(declared_pins(lock.path, kind), kind)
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
    lock: Lockfile, packages: list[Package], expected: dict[Lockfile, Counter[Pin]]
) -> list[str]:
    """Compare one file's reported identities, exact versions and multiplicities."""
    failures = []
    if not packages:
        failures.append(f"no packages in scanner output for {lock.path}")
    kind = supported_format(lock)
    declared = expected[lock]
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
            with io_deadline(SCAN_SECONDS + LOCAL_IO_SECONDS, "scan"):
                return scan(args.scanner, args.cache, args.config, args.lockfiles, args.today)
    except (OSError, ValueError) as exc:
        message = str(exc).replace("\r", r"\r").replace("\n", r"\n")
        sys.stderr.write(f"OSV scan: {message}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
