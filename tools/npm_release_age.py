# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Read verified npm package publication dates from package-lock.json v3 updates."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from cargo_release_age import (
    CLI_ERRORS,
    check_base64_bytes,
    read_bounded,
    registry_json,
    report_releases,
    strict_json,
    utc_timestamp,
)

MAX_LOCK_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 64 * 1024 * 1024
MAX_PACKAGES = 10_000
MAX_TARGETS = 64
MAX_NAME_CHARS = 214
MAX_SPEC_CHARS = 128

DEP_TABLES = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
FLAGS = frozenset({"dev", "optional", "peer", "devOptional"})
ENTRY_KEYS = FLAGS | frozenset(
    {
        "name",
        "version",
        "resolved",
        "integrity",
        "dependencies",
        "optionalDependencies",
        "peerDependencies",
        "peerDependenciesMeta",
        "engines",
        "os",
        "cpu",
        "libc",
        "bin",
        "funding",
        "license",
        "hasInstallScript",
        "deprecated",
    }
)

_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
PACKAGE_NAME = re.compile(rf"(?:@{_SEGMENT}/)?{_SEGMENT}")
_SEMVER_CORE = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
_PRERELEASE = r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)"
_BUILD_META = r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)"
VERSION = re.compile(rf"{_SEMVER_CORE}{_PRERELEASE}?{_BUILD_META}?")
PLAIN_RANGE = re.compile(rf"[~^]?{_SEMVER_CORE}{_PRERELEASE}?")


def _json_equal(left: object, right: object) -> bool:
    """Compare JSON structures without conflating booleans, integers and floats."""
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _check_name(name: object) -> str:
    """Validate an npm package name before building any registry or tarball URL."""
    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS or not PACKAGE_NAME.fullmatch(name):
        raise ValueError("invalid npm package name")
    return name


def _check_version(version: object) -> str:
    """Validate a locked SemVer package version string."""
    if (
        not isinstance(version, str)
        or len(version) > MAX_SPEC_CHARS
        or not VERSION.fullmatch(version)
    ):
        raise ValueError("invalid npm package version")
    return version


def _check_integrity(integrity: object) -> str:
    """Require a single canonical sha512 Subresource Integrity digest."""
    if not isinstance(integrity, str) or not integrity.startswith("sha512-"):
        raise ValueError("expected a single sha512 integrity digest")
    check_base64_bytes(integrity[7:], 64)
    return integrity


def _expected_tarball(name: str, version: str) -> str:
    """Build the canonical registry.npmjs.org tarball address for name and version."""
    short = name.rsplit("/", 1)[-1]
    return f"https://registry.npmjs.org/{name}/-/{short}-{version}.tgz"


def read_lock(raw: bytes) -> dict:
    """Load and validate a bounded UTF-8 npm lockfileVersion 3 document."""
    if not isinstance(raw, bytes) or len(raw) > MAX_LOCK_BYTES:
        raise ValueError("package-lock.json exceeds byte limit or is not bytes")
    data = strict_json(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("package-lock.json must be a JSON object")
    lock_version = data.get("lockfileVersion")
    if type(lock_version) is not int or lock_version != 3:
        raise ValueError("expected lockfileVersion 3")
    packages = data.get("packages")
    if not isinstance(packages, dict) or len(packages) > MAX_PACKAGES:
        raise ValueError("unsupported packages table")
    return data


def _entry_package_name(path: str) -> str | None:
    """Return None for root or workspace entries, or the validated package name."""
    if path == "":
        return None
    parts = path.split("/")
    if "\\" in path or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"invalid package path: {path}")
    if "node_modules/" not in path:
        if "node_modules" in parts:
            raise ValueError(f"invalid package path: {path}")
        return None
    if "node_modules" not in parts:
        raise ValueError(f"invalid package path: {path}")
    last_idx = len(parts) - 1 - parts[::-1].index("node_modules")
    return _check_name("/".join(parts[last_idx + 1 :]))


def _check_dep_table(old_deps: object, new_deps: object) -> None:
    """Require identical dependency names and plain ranges on any changed version text."""
    if not isinstance(old_deps, dict) or not isinstance(new_deps, dict):
        raise ValueError("dependency table must be an object")
    if old_deps.keys() != new_deps.keys():
        raise ValueError("workspace dependency names changed")
    for dep_name, new_spec in new_deps.items():
        old_spec = old_deps[dep_name]
        if not isinstance(old_spec, str) or not isinstance(new_spec, str):
            raise ValueError("dependency range must be a string")
        if new_spec == old_spec:
            continue
        _check_name(dep_name)
        if len(new_spec) > MAX_SPEC_CHARS or not PLAIN_RANGE.fullmatch(new_spec):
            raise ValueError(f"unsupported dependency range: {new_spec}")


def _check_workspace(old_entry: object, new_entry: object) -> None:
    """Verify root or workspace entry changes stay within existing dependency ranges."""
    if not isinstance(old_entry, dict) or not isinstance(new_entry, dict):
        raise ValueError("workspace entry must be an object")
    old_rest = {k: v for k, v in old_entry.items() if k not in DEP_TABLES}
    new_rest = {k: v for k, v in new_entry.items() if k not in DEP_TABLES}
    if not _json_equal(old_rest, new_rest):
        raise ValueError("workspace non-dependency metadata changed")
    for table in DEP_TABLES:
        if table not in old_entry and table not in new_entry:
            continue
        if (table in old_entry) != (table in new_entry):
            raise ValueError("workspace dependency table added or removed")
        _check_dep_table(old_entry[table], new_entry[table])


def _validate_module_entry(name: str, entry: object) -> tuple[str, str, str]:
    """Validate an added or changed node_modules package record."""
    if not isinstance(entry, dict) or not set(entry).issubset(ENTRY_KEYS):
        raise ValueError("unsupported package entry keys")
    if any(not isinstance(entry[k], bool) for k in FLAGS & entry.keys()):
        raise ValueError("package flags must be booleans")
    if "name" in entry and entry["name"] != name:
        raise ValueError("aliased package entry is not supported")
    version = _check_version(entry.get("version"))
    tarball = entry.get("resolved")
    if tarball != _expected_tarball(name, version):
        raise ValueError("unexpected package tarball address")
    integrity = _check_integrity(entry.get("integrity"))
    return version, integrity, tarball


def _prior_releases(
    old_pkgs: dict[str, object], new_pkgs: dict[str, object]
) -> dict[tuple[str, str], tuple[object, object]]:
    """Index prior package digests and ensure no workspace entry disappeared."""
    known: dict[tuple[str, str], tuple[object, object]] = {}
    for path, entry in old_pkgs.items():
        if not isinstance(entry, dict):
            raise ValueError("package entry must be an object")
        derived = _entry_package_name(path)
        if derived is None:
            if path not in new_pkgs:
                raise ValueError("workspace entry removed")
            continue
        if entry.get("inBundle") is True:
            # A copy inside another package's archive has no registry release of its own.
            continue
        raw_name = entry.get("name")
        pkg_name = raw_name if isinstance(raw_name, str) else derived
        ver = entry.get("version")
        if isinstance(ver, str):
            pair = (entry.get("integrity"), entry.get("resolved"))
            prev = known.setdefault((pkg_name, ver), pair)
            if prev != pair:
                raise ValueError("conflicting release metadata in base lock")
    return known


def _inspect_change(
    name: str,
    old_entry: object,
    new_entry: object,
    known: dict[tuple[str, str], tuple[object, object]],
) -> tuple[str, str, str, str] | None:
    """Validate one added or changed node_modules entry and return a target if updated."""
    version, integrity, tarball = _validate_module_entry(name, new_entry)
    pair = (integrity, tarball)
    prev = known.get((name, version))
    if prev is not None and prev != pair:
        raise ValueError("same version with another integrity or address")
    known[(name, version)] = pair
    if old_entry is not None:
        if not isinstance(old_entry, dict):
            raise ValueError("package entry must be an object")
        if old_entry.get("version") == version:
            old_core = {k: v for k, v in old_entry.items() if k not in FLAGS}
            new_core = {k: v for k, v in new_entry.items() if k not in FLAGS}
            if not _json_equal(old_core, new_core):
                raise ValueError("unchanged package version modified non-flag fields")
            return None
    return (name, version, integrity, tarball)


def _non_packages(lock: dict) -> dict:
    """Return top-level lockfile metadata excluding the packages table."""
    return {k: v for k, v in lock.items() if k != "packages"}


def changed_packages(before: bytes, after: bytes) -> list[tuple[str, str, str, str]]:
    """Return deduplicated (name, version, integrity, tarball) targets for lock updates."""
    old_lock, new_lock = read_lock(before), read_lock(after)
    if not _json_equal(_non_packages(old_lock), _non_packages(new_lock)):
        raise ValueError("top-level package-lock.json metadata changed")
    old_pkgs, new_pkgs = old_lock["packages"], new_lock["packages"]
    known = _prior_releases(old_pkgs, new_pkgs)
    seen: dict[tuple[str, str, str, str], None] = {}
    for path, new_entry in new_pkgs.items():
        name = _entry_package_name(path)
        if name is None:
            if path not in old_pkgs:
                raise ValueError("workspace entry added")
            _check_workspace(old_pkgs[path], new_entry)
            continue
        old_entry = old_pkgs.get(path)
        if old_entry is not None and _json_equal(old_entry, new_entry):
            continue
        target = _inspect_change(name, old_entry, new_entry, known)
        if target is not None:
            seen[target] = None
    targets = list(seen)
    if not 1 <= len(targets) <= MAX_TARGETS:
        raise ValueError("unsupported number of changed npm packages")
    return targets


def _registry_dist(record: object, name: str, version: str) -> tuple[dict, object]:
    """Extract verified (dist, raw_timestamp) for name and version from a registry document."""
    if not isinstance(record, dict) or record.get("name") != name:
        raise ValueError("registry package name mismatch")
    versions, times = record.get("versions"), record.get("time")
    if not isinstance(versions, dict) or not isinstance(times, dict):
        raise ValueError("missing registry versions or time map")
    if version not in versions or version not in times:
        raise ValueError("version absent from registry versions or time")
    entry = versions[version]
    if not isinstance(entry, dict) or entry.get("version") != version:
        raise ValueError("registry version record mismatch")
    dist = entry.get("dist")
    if not isinstance(dist, dict):
        raise ValueError("missing registry dist record")
    return dist, times[version]


def published(
    name: str,
    version: str,
    integrity: str,
    tarball: str,
    fetch=registry_json,
) -> datetime:
    """Verify package identity, integrity and tarball against registry.npmjs.org."""
    _check_name(name)
    _check_version(version)
    _check_integrity(integrity)
    if tarball != _expected_tarball(name, version):
        raise ValueError("unexpected package tarball address")
    encoded = name.replace("/", "%2f")
    record = fetch(f"https://registry.npmjs.org/{encoded}", MAX_METADATA_BYTES)
    dist, raw_time = _registry_dist(record, name, version)
    if dist.get("integrity") != integrity or dist.get("tarball") != tarball:
        raise ValueError("registry dist integrity or tarball mismatch")
    return utc_timestamp(raw_time)


def main(argv: list[str] | None = None, fetch=registry_json) -> int:
    """Verify changed npm packages between BEFORE_LOCK and AFTER_LOCK and print dates."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before_lock", metavar="BEFORE_LOCK", type=Path)
    parser.add_argument("after_lock", metavar="AFTER_LOCK", type=Path)
    args = parser.parse_args(argv)
    try:
        before = read_bounded(args.before_lock, MAX_LOCK_BYTES)
        after = read_bounded(args.after_lock, MAX_LOCK_BYTES)
        targets = changed_packages(before, after)
        report_releases(targets, lambda item: published(*item, fetch=fetch))
    except CLI_ERRORS as err:
        sys.stderr.write(f"{err}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
