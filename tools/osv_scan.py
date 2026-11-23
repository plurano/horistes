# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Gate explicit lock files on known vulnerabilities using a pinned offline OSV scanner.

Fetch whole ecosystem databases, validate the dated exception file, and verify
the scanner on planted requirements before checking the caller's lock files.
"""

from __future__ import annotations

import argparse
import datetime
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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mel import category_problem

ECOSYSTEMS = frozenset(
    {"PyPI", "npm", "Go", "crates.io", "Maven", "NuGet", "Packagist", "RubyGems"}
)
MAX_DATABASE_BYTES = 268435456
DOWNLOAD_SECONDS = 300
CHUNK_BYTES = 65536
MAX_CONFIG_BYTES = 1024 * 1024
MAX_REPORT_BYTES = 64 * 1024 * 1024
SCAN_SECONDS = 300
LOCAL_IO_SECONDS = 30
MAX_LOCKFILES = 1024
EXCEPTION_KEYS = frozenset({"id", "ignoreUntil", "reason"})
CATEGORY_REASON = re.compile(r"category ([ABCD]): (\S.*)")
PLANTED_IDS = frozenset({"PYSEC-2026-4320", "GHSA-6q48-6c7w-9gw2"})
RED_VERSION = "2026.7.22"
GREEN_VERSION = "2026.10.19"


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


def copy_database(response, target, deadline: float) -> None:
    remaining = MAX_DATABASE_BYTES
    # read1 may return a short chunk before EOF. A byte per iteration is the lower bound.
    for _ in range(MAX_DATABASE_BYTES + 1):
        if time.monotonic() >= deadline:
            raise TimeoutError("database download deadline exceeded")
        chunk = response.read1(min(CHUNK_BYTES, remaining + 1))
        if len(chunk) > remaining:
            raise ScanError(f"database exceeds {MAX_DATABASE_BYTES} bytes")
        if not chunk:
            return
        target.write(chunk)
        remaining -= len(chunk)
    raise ScanError("database did not reach EOF within the download bound")


def fetch_database(base: str, ecosystem: str, cache: Path, opener: Callable) -> None:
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
                    if not archive.infolist():
                        raise ScanError("ZIP archive has no members")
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
    if not isinstance(entry, dict):
        raise ScanError(f"entry {index} (id unavailable): expected a table")
    ident = entry.get("id")
    label = f"entry {index} (id {ident!r})"
    if set(entry) != EXCEPTION_KEYS:
        fields = ", ".join(sorted(set(entry) ^ EXCEPTION_KEYS))
        raise ScanError(f"{label}: missing or unsupported keys: {fields}")
    if not isinstance(ident, str) or not ident.strip():
        raise ScanError(f"{label}: id must be a non-empty string")
    day = entry["ignoreUntil"]
    if type(day) is not datetime.date:
        raise ScanError(f"{label}: ignoreUntil must be a TOML local date")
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
        if self.parser:
            return f"{self.parser}:{self.path}"
        return str(self.path)


def packages_in(source: dict) -> Iterator[Package]:
    for entry in json_array(source["packages"]):
        package = entry["package"]
        ids = tuple(text_field(vuln["id"]) for vuln in json_array(entry.get("vulnerabilities", [])))
        yield Package(text_field(package["name"]), text_field(package["version"]), ids)


def json_array(value: object) -> list:
    if not isinstance(value, list):
        raise ValueError("expected array")
    return value


def text_field(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("expected non-empty string")
    return value


def read_report(path: Path) -> dict[Path, list[Package]]:
    try:
        report = json.loads(read_bounded(path, MAX_REPORT_BYTES))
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


def require_coverage(locks: list[Lockfile], results: dict[Path, list[Package]]) -> None:
    missing = [str(lock.path) for lock in locks if not results.get(lock.path)]
    if missing:
        raise ScanError(f"listed lock files with no packages in scanner output: {missing!r}")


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
    if not 1 <= len(lockfiles) <= MAX_LOCKFILES:
        raise ScanError(f"expected 1 to {MAX_LOCKFILES} lock files")
    locks = [Lockfile.parse(item) for item in lockfiles]
    checked_config = check_config(config, today)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        explicit = root / "scanner.toml"
        explicit.write_bytes(checked_config)
        rc, results = run_scanner(scanner, cache, explicit, locks, root / "report.json")
    found = report_findings(results)
    require_coverage(locks, results)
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
