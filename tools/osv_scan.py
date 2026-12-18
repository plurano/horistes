# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check pinned Python requirements offline against a prepared PyPI database."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mel import category_problem, reason_problem
from osv_db import (
    DATABASE,
    checked_advisories,
    fetch,
    io_deadline,
    prepare_database,
    synthetic_advisories,
)
from osv_locks import (
    LOCAL_IO_SECONDS,
    Lockfile,
    Package,
    Pin,
    ScanError,
    expected_pins,
    package_key,
    read_bounded,
    require_coverage,
    require_listed_locks,
    unique_fields,
    version_key,
)

MAX_CONFIG_BYTES = 1024 * 1024
MAX_REPORT_BYTES = 64 * 1024 * 1024
SCAN_SECONDS = 300


MAX_LOCKFILES = 1024


EXCEPTION_KEYS = frozenset({"id", "ignoreUntil", "reason"})
ADVISORY_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+")
CATEGORY_REASON = re.compile(r"category ([ABCD]): (\S.*)")
# The planted cases read this record only, so no change in the feed can fail or hide them.
PLANTED_ID = "HORISTES-PLANTED-1"


RED_VERSION = "2026.7.22"
GREEN_VERSION = "2026.10.19"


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
    if not isinstance(day, datetime.date) or isinstance(day, datetime.datetime):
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
    arguments = [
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
        arguments.extend(("-L", lock.argument()))
    env = {**os.environ, "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": str(cache.absolute())}
    try:
        # argv[0] is a fixed name; executable= runs the pinned scanner binary.
        run = subprocess.run(
            ["osv-scanner", *arguments],
            executable=scanner.absolute(),
            env=env,
            capture_output=True,
            check=False,
            timeout=SCAN_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScanError(f"cannot run scanner: {exc}") from exc
    if run.returncode not in (0, 1):
        detail = run.stderr[:4096].decode("utf-8", errors="replace").strip()
        raise ScanError(f"scanner exit {run.returncode}: {detail!r}")
    return run.returncode, read_report(output)


def proof_ids(pins: set[Pin]) -> tuple[dict[Pin, tuple[str, str]], dict[Pin, tuple[str, str]]]:
    """Give equal releases of one name one ID pair, and pick one pin to build its advisories.

    Preparation adds every equal spelling to a listed advisory, so one pair per spelling
    would grow with the square of the spellings of one release.
    """
    groups: dict[tuple[str, str], tuple[str, str]] = {}
    representatives = {}
    for pin in sorted(pins):
        key = (package_key(pin[0]), version_key(pin[1]))
        if key not in groups:
            groups[key] = (f"SYNTHETIC-LIST-{len(groups)}", f"SYNTHETIC-RANGE-{len(groups)}")
            representatives[pin] = groups[key]
    ids = {pin: groups[(package_key(pin[0]), version_key(pin[1]))] for pin in pins}
    return ids, representatives


def require_matches(
    scanner: Path, locks: list[Lockfile], expected: dict[Lockfile, Counter[Pin]], pins: set[Pin]
) -> None:
    """Require both synthetic IDs on each pin in each file, without caller exceptions."""
    ids, representatives = proof_ids(pins)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        prepare_database(root, synthetic_advisories(representatives), pins, label="Match proof")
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
