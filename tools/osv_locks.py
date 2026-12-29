# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Read lockfiles and pinned requirements for the offline OSV scan."""

from __future__ import annotations

import codecs
import os
import re
import stat
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

LOCAL_IO_SECONDS = 30
MAX_TRACKED_FILES = 20_000
MAX_TRACKED_BYTES = 16 * 1024 * 1024


MAX_LOCK_BYTES = 64 * 1024 * 1024


# OSV-Scanner v2.8.1 pkg/osvscanner/internal/scanners/lockfile.go:47-79.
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
PIN = r"==[ \t]*(?P<version>[A-Za-z0-9][A-Za-z0-9._!+-]*)"
HASH = r"--hash=[A-Za-z0-9]+:[A-Fa-f0-9]+"
HASH_LINE = re.compile(rf"(?:[ \t]+{HASH})+")
# The extras list is read loosely here and checked item by item in requirement_extras:
# one pattern holding the list grammar is a ReDoS shape to the Opengrep regex_dos rule.
EXTRAS = r"\[(?P<extras>[A-Za-z0-9._, \t-]*)\]"
EXTRA_NAME = re.compile(PACKAGE_NAME)
REQUIREMENT = re.compile(
    rf"(?P<name>{PACKAGE_NAME})(?:{EXTRAS})?[ \t]*{PIN}"
    r"(?:[ \t]*;[ \t]*(?:sys_platform|python_version|python_full_version|os_name|platform_system)"
    r"""[ \t]*(?:==|!=|<=|>=|<|>)[ \t]*(?:'[^'$\r]+'|"[^"$\r]+"))?"""
    rf"(?:[ \t]+{HASH})*"
)
Pin = tuple[str, str]
# PyPA version specifiers, Normalization and the permissive appendix grammar.
# https://packaging.python.org/en/latest/specifications/version-specifiers/#normalization
# Local labels cannot equal an accepted public pin. The offline job uses only stdlib.
# Two patterns, read by public_version: release + suffix in one is a ReDoS shape to the
# Opengrep regex_dos rule. Every suffix starts with a letter, "-" or a separator before a
# letter, so the greedy release never takes characters a suffix needs.
PUBLIC_RELEASE = re.compile(
    r"v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)", re.ASCII | re.IGNORECASE
)
PUBLIC_SUFFIX = re.compile(
    r"(?:[._-]?(?P<pre>alpha|a|beta|b|preview|pre|c|rc)[._-]?(?P<pre_n>[0-9]*))?"
    r"(?:-(?P<implicit>[0-9]+)|[._-]?(?:post|rev|r)[._-]?(?P<post>[0-9]*))?"
    r"(?:[._-]?dev[._-]?(?P<dev>[0-9]*))?",
    re.ASCII | re.IGNORECASE,
)


class ScanError(ValueError):
    """The setup, exception list, or scan cannot be trusted."""


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate fields, which make the scanner's protobuf decoder skip an advisory."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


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


def public_version(version: str) -> dict[str, str | None] | None:
    """Return the PEP 440 fields of a public version, or None when it is not one."""
    release = PUBLIC_RELEASE.match(version)
    if not release:
        return None
    suffix = PUBLIC_SUFFIX.fullmatch(version, release.end())
    if not suffix:
        return None
    return release.groupdict() | suffix.groupdict()


def requirement_extras(extras: str | None) -> bool:
    """Accept no extras, or names split by commas with blanks only after a comma."""
    if extras is None:
        return True
    first, *rest = extras.split(",")
    names = [first, *(item.lstrip(" \t") for item in rest)]
    return all(EXTRA_NAME.fullmatch(name) for name in names)


def check_pin_spelling(path: Path, line: int, name: str, version: str) -> None:
    """Refuse invalid versions and downstream builds outside public release matching."""
    if public_version(version) is not None:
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
            if not match or not requirement_extras(match["extras"]):
                raise ScanError(f"{path}:{number}: unsupported requirement syntax")
            check_pin_spelling(path, number, match["name"], match["version"])
            pins.append((match["name"], match["version"]))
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
    match = public_version(version.strip())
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
