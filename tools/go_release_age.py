# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Read verified Go module publication dates from sum.golang.org and index.golang.org.

The Time field of proxy.golang.org .info metadata is the commit timestamp set by the
commit author, so a backdated commit carries an old Time and proves nothing about when
the release became public. Publication proof comes from Timestamp in index.golang.org,
which records when the Go module proxy first observed the version.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path

from cargo_release_age import (
    CLI_ERRORS,
    check_base64_bytes,
    read_bounded,
    registry_bytes,
    report_releases,
    strict_json,
    utc_timestamp,
)

MAX_MOD_BYTES = 4 * 1024 * 1024
MAX_SUMDB_BYTES = 64 * 1024
MAX_INFO_BYTES = 64 * 1024
MAX_INDEX_BYTES = 2 * 1024 * 1024
MAX_LINES = 200_000
MAX_TARGETS = 64
MAX_INDEX_PAGES = 4
INDEX_PAGE_LINES = 2000
MAX_PATH_CHARS = 512
MAX_VERSION_CHARS = 128

_PATH_PART = r"(?!\.\.?(?:/|\Z))[A-Za-z0-9._~-]+"
MODULE_PATH = re.compile(rf"{_PATH_PART}(?:/{_PATH_PART})*")
_SEMVER_CORE = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
VERSION = re.compile(rf"v{_SEMVER_CORE}(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+incompatible)?")
RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
RECORD_ID = re.compile(r"[0-9]+")

_TOP_DIRECTIVES = frozenset(
    {"module", "go", "toolchain", "godebug", "replace", "exclude", "retract", "tool", "ignore"}
)
_OTHER_BLOCK_OPEN = re.compile(
    r"[ \t]*(?:exclude|retract|tool|godebug|ignore)[ \t]*\([ \t]*(?://.*)?"
)
_REQUIRE_EMPTY = re.compile(r"require[ \t]*\([ \t]*\)[ \t]*")
_REQUIRE_OPEN = re.compile(r"require[ \t]*\([ \t]*")
_REQUIRE_SINGLE = re.compile(r"require[ \t]+(\S+)[ \t]+(\S+)(?:[ \t]+// indirect)?[ \t]*")
_REQUIRE_ITEM = re.compile(r"[ \t]*(\S+)[ \t]+(\S+)(?:[ \t]+// indirect)?[ \t]*")
_REPLACE_EMPTY = re.compile(r"[ \t]*replace[ \t]*\([ \t]*\)[ \t]*(?://.*)?")
_REPLACE_OPEN = re.compile(r"[ \t]*replace[ \t]*\([ \t]*(?://.*)?")
_BLOCK_CLOSE = re.compile(r"[ \t]*\)[ \t]*(?://.*)?")
_REQUIRE_CLOSE = re.compile(r"[ \t]*\)[ \t]*")


def _check_path(path: object) -> str:
    """Validate a Go module path before building any proxy or sumdb URL."""
    if not isinstance(path, str) or len(path) > MAX_PATH_CHARS or not MODULE_PATH.fullmatch(path):
        raise ValueError("invalid Go module path")
    return path


def _check_version(version: object) -> str:
    """Validate a canonical Go module version, pseudo-version or +incompatible tag."""
    if (
        not isinstance(version, str)
        or len(version) > MAX_VERSION_CHARS
        or not VERSION.fullmatch(version)
    ):
        raise ValueError("invalid Go module version")
    return version


def _check_h1(digest: object) -> str:
    """Validate a Go h1:<32-byte canonical base64>= digest token."""
    if not isinstance(digest, str) or not digest.startswith("h1:") or not digest.endswith("="):
        raise ValueError("expected an h1 module digest")
    check_base64_bytes(digest[3:], 32)
    return digest


def _escape_proxy(text: str) -> str:
    """Encode uppercase ASCII letters as '!' + lowercase per the GOPROXY protocol."""
    return "".join(f"!{ch.lower()}" if "A" <= ch <= "Z" else ch for ch in text)


def _decode_lines(raw: bytes, label: str) -> list[str]:
    """Decode bounded UTF-8 bytes into lines that end at a line feed, as Go reads them."""
    if not isinstance(raw, bytes) or len(raw) > MAX_MOD_BYTES:
        raise ValueError(f"{label} exceeds byte limit or is not bytes")
    text = raw.decode("utf-8")
    if "\r" in text:
        raise ValueError(f"unsupported carriage return in {label}")
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    if len(lines) > MAX_LINES:
        raise ValueError(f"{label} exceeds line limit")
    return lines


def _add_require(requires: dict[str, str], path: str, version: str) -> None:
    """Validate and record one unique required module version."""
    _check_path(path)
    _check_version(version)
    if path in requires:
        raise ValueError(f"duplicate require for {path}")
    requires[path] = version


def _parse_replace_spec(spec: str) -> str:
    """Extract and validate the replaced module path on the left side of '=>'."""
    clean = spec.split("//", 1)[0].strip()
    left, sep, right = clean.partition("=>")
    if not sep or not right.strip():
        raise ValueError("malformed replace directive")
    tokens = left.split()
    if len(tokens) not in (1, 2):
        raise ValueError("malformed replace target")
    _check_path(tokens[0])
    if len(tokens) == 2:
        _check_version(tokens[1])
    return tokens[0]


def _handle_directive(
    keyword: str,
    line: str,
    stripped: str,
    replaced: set[str],
) -> tuple[str | None, int]:
    """Validate one non-require top-level go.mod directive and update block state."""
    if keyword == "module":
        parts = stripped.split("//", 1)[0].split()
        if len(parts) != 2:
            raise ValueError("malformed module directive")
        _check_path(parts[1])
        return None, 1
    if keyword == "replace":
        if _REPLACE_EMPTY.fullmatch(line):
            return None, 0
        if _REPLACE_OPEN.fullmatch(line):
            return "replace", 0
        replaced.add(_parse_replace_spec(stripped.removeprefix("replace")))
        return None, 0
    if _OTHER_BLOCK_OPEN.fullmatch(line):
        return "other", 0
    return None, 0


def _handle_top_line(
    line: str,
    other: list[str],
    requires: dict[str, str],
    replaced: set[str],
) -> tuple[str | None, int]:
    """Process one top-level non-blank go.mod line; return (new_block, module_count)."""
    stripped = line.lstrip(" \t")
    if stripped.startswith("//"):
        other.append(line)
        return None, 0
    if _REQUIRE_EMPTY.fullmatch(line):
        return None, 0
    if _REQUIRE_OPEN.fullmatch(line):
        return "require", 0
    if match := _REQUIRE_SINGLE.fullmatch(line):
        _add_require(requires, match.group(1), match.group(2))
        return None, 0
    keyword = stripped.split(None, 1)[0].partition("(")[0]
    if keyword == "require" or keyword not in _TOP_DIRECTIVES:
        raise ValueError("unsupported go.mod directive")
    other.append(line)
    return _handle_directive(keyword, line, stripped, replaced)


def _step_require_block(line: str, requires: dict[str, str]) -> str | None:
    """Process one line inside a require (...) block and return updated block state."""
    if _REQUIRE_CLOSE.fullmatch(line):
        return None
    if line.strip():
        match = _REQUIRE_ITEM.fullmatch(line)
        if match is None:
            raise ValueError("unsupported line in require block")
        _add_require(requires, match.group(1), match.group(2))
    return "require"


def _step_non_require_block(
    block: str,
    line: str,
    other: list[str],
    replaced: set[str],
) -> str | None:
    """Process one non-blank line inside a replace or other parenthesized block."""
    other.append(line)
    if _BLOCK_CLOSE.fullmatch(line):
        return None
    if block == "replace" and not line.lstrip(" \t").startswith("//"):
        replaced.add(_parse_replace_spec(line))
    return block


def _parse_gomod(raw: bytes) -> tuple[list[str], dict[str, str], set[str]]:
    """Parse go.mod into non-require lines, required path->version map and replaced paths."""
    other: list[str] = []
    requires: dict[str, str] = {}
    replaced: set[str] = set()
    block: str | None = None
    modules = 0
    for line in _decode_lines(raw, "go.mod"):
        if block == "require":
            block = _step_require_block(line, requires)
        elif not line.strip():
            continue
        elif block is not None:
            block = _step_non_require_block(block, line, other, replaced)
        else:
            block, added_mod = _handle_top_line(line, other, requires, replaced)
            modules += added_mod
    if block is not None or modules != 1:
        raise ValueError("incomplete or invalid go.mod structure")
    return other, requires, replaced


def _parse_sum_line(line: str) -> tuple[str, str, str, str]:
    """Parse one strict go.sum line into (path, version, kind, digest)."""
    parts = line.split(" ")
    if len(parts) != 3:
        raise ValueError("malformed go.sum line")
    path = _check_path(parts[0])
    ver_token = parts[1]
    if ver_token.endswith("/go.mod"):
        version = _check_version(ver_token[:-7])
        kind = "mod"
    else:
        version = _check_version(ver_token)
        kind = "zip"
    digest = _check_h1(parts[2])
    return path, version, kind, digest


def _parse_gosum(raw: bytes) -> dict[tuple[str, str], dict[str, str]]:
    """Parse go.sum into (path, version) -> {'zip'|'mod': digest}, refusing conflicts."""
    table: dict[tuple[str, str], dict[str, str]] = {}
    for line in _decode_lines(raw, "go.sum"):
        path, version, kind, digest = _parse_sum_line(line)
        slot = table.setdefault((path, version), {})
        if kind in slot and slot[kind] != digest:
            raise ValueError("conflicting duplicate digest in go.sum")
        slot[kind] = digest
    return table


def _added_sum_keys(
    old_sum: dict[tuple[str, str], dict[str, str]],
    new_sum: dict[tuple[str, str], dict[str, str]],
) -> set[tuple[str, str]]:
    """Verify unchanged digests against old_sum and return every added (path, version)."""
    keys: set[tuple[str, str]] = set()
    for key, kinds in new_sum.items():
        prior = old_sum.get(key, {})
        for kind, digest in kinds.items():
            if kind in prior and prior[kind] != digest:
                raise ValueError("existing go.sum digest changed")
            if kind not in prior:
                keys.add(key)
    return keys


def _changed_require_keys(
    old_reqs: dict[str, str],
    new_reqs: dict[str, str],
    new_sum: dict[tuple[str, str], dict[str, str]],
) -> set[tuple[str, str]]:
    """Require both go.sum lines for every added or changed require entry."""
    keys: set[tuple[str, str]] = set()
    for path, version in new_reqs.items():
        if old_reqs.get(path) == version:
            continue
        kinds = new_sum.get((path, version), {})
        if "zip" not in kinds or "mod" not in kinds:
            raise ValueError(f"missing go.sum digests for required {path}@{version}")
        keys.add((path, version))
    return keys


def changed_modules(
    before_mod: bytes,
    after_mod: bytes,
    before_sum: bytes,
    after_sum: bytes,
) -> list[tuple[str, str, str | None, str]]:
    """Return sorted (path, version, h1, h1mod) targets for verified Go updates."""
    old_other, old_reqs, old_replaced = _parse_gomod(before_mod)
    new_other, new_reqs, new_replaced = _parse_gomod(after_mod)
    if old_other != new_other or old_replaced != new_replaced:
        raise ValueError("non-require go.mod directives changed")
    for replaced_path in new_replaced:
        if old_reqs.get(replaced_path) != new_reqs.get(replaced_path):
            raise ValueError(f"replaced module version changed: {replaced_path}")
    old_sum, new_sum = _parse_gosum(before_sum), _parse_gosum(after_sum)
    target_keys = _added_sum_keys(old_sum, new_sum) | _changed_require_keys(
        old_reqs, new_reqs, new_sum
    )
    targets: list[tuple[str, str, str | None, str]] = []
    for path, version in sorted(target_keys):
        kinds = new_sum[(path, version)]
        h1mod = kinds.get("mod")
        if h1mod is None:
            raise ValueError(f"missing /go.mod digest in go.sum for {path}@{version}")
        targets.append((path, version, kinds.get("zip"), h1mod))
    if not 1 <= len(targets) <= MAX_TARGETS:
        raise ValueError("unsupported number of changed Go modules")
    return targets


def _verify_sumdb(
    raw: bytes,
    path: str,
    version: str,
    h1: str | None,
    h1mod: str,
) -> None:
    """Check sum.golang.org/lookup record lines against expected module digests."""
    lines = raw.decode("utf-8").splitlines()
    end = lines.index("") if "" in lines else len(lines)
    record = lines[:end]
    if len(record) < 2 or not RECORD_ID.fullmatch(record[0]):
        raise ValueError("invalid sum.golang.org lookup record")
    found: dict[str, str] = {}
    for line in record[1:]:
        rec_path, rec_ver, kind, digest = _parse_sum_line(line)
        if (rec_path, rec_ver) != (path, version) or kind in found:
            raise ValueError("unexpected line in sum.golang.org record")
        found[kind] = digest
    if found.get("mod") != h1mod:
        raise ValueError("sum.golang.org go.mod digest mismatch")
    if h1 is not None and found.get("zip") != h1:
        raise ValueError("sum.golang.org module archive digest mismatch")


def _scan_page(
    lines: list[str],
    path: str,
    version: str,
    commit_time: datetime,
) -> tuple[datetime | None, str, datetime]:
    """Scan one module index page; return matching timestamp or the last row cursor."""
    last_text = ""
    last_stamp = commit_time
    for line in lines:
        row = strict_json(line)
        if not isinstance(row, dict):
            raise ValueError("module index row must be a JSON object")
        row_path, row_ver, stamp_text = row.get("Path"), row.get("Version"), row.get("Timestamp")
        if (
            not isinstance(row_path, str)
            or not isinstance(row_ver, str)
            or not isinstance(stamp_text, str)
        ):
            raise ValueError("missing module index row fields")
        stamp = utc_timestamp(stamp_text)
        if not RFC3339.fullmatch(stamp_text) or stamp < commit_time:
            raise ValueError("invalid or pre-commit module index timestamp")
        if (row_path, row_ver) == (path, version):
            return stamp, stamp_text, stamp
        last_text, last_stamp = stamp_text, stamp
    return None, last_text, last_stamp


def _scan_index(
    path: str,
    version: str,
    start_text: str,
    commit_time: datetime,
    fetch,
) -> datetime:
    """Scan at most four module index pages from commit_time for path and version."""
    since_text = start_text
    since_stamp = commit_time
    for _ in range(MAX_INDEX_PAGES):
        encoded_since = urllib.parse.quote(since_text, safe=":")
        url = f"https://index.golang.org/index?since={encoded_since}&limit={INDEX_PAGE_LINES}"
        lines = fetch(url, MAX_INDEX_BYTES).decode("utf-8").splitlines()
        if len(lines) > INDEX_PAGE_LINES:
            raise ValueError("module index page exceeds line limit")
        if not lines:
            break
        found, last_text, last_stamp = _scan_page(lines, path, version, commit_time)
        if found is not None:
            return found
        if last_stamp <= since_stamp:
            break
        since_text, since_stamp = last_text, last_stamp
    raise ValueError(f"module index did not show {path}@{version} within the bound")


def published(
    path: str,
    version: str,
    h1: str | None,
    h1mod: str,
    fetch=registry_bytes,
) -> datetime:
    """Verify module digests on sum.golang.org and return the index.golang.org Timestamp."""
    _check_path(path)
    _check_version(version)
    _check_h1(h1mod)
    if h1 is not None:
        _check_h1(h1)
    esc_path, esc_ver = _escape_proxy(path), _escape_proxy(version)
    sumdb_raw = fetch(f"https://sum.golang.org/lookup/{esc_path}@{esc_ver}", MAX_SUMDB_BYTES)
    _verify_sumdb(sumdb_raw, path, version, h1, h1mod)
    info_raw = fetch(f"https://proxy.golang.org/{esc_path}/@v/{esc_ver}.info", MAX_INFO_BYTES)
    info = strict_json(info_raw.decode("utf-8"))
    if not isinstance(info, dict) or info.get("Version") != version:
        raise ValueError("proxy .info Version mismatch")
    time_text = info.get("Time")
    commit_time = utc_timestamp(time_text)
    if not RFC3339.fullmatch(time_text):
        raise ValueError("invalid proxy .info Time format")
    return _scan_index(path, version, time_text, commit_time, fetch)


def main(argv: list[str] | None = None, fetch=registry_bytes) -> int:
    """Verify changed Go modules between BEFORE/AFTER go.mod and go.sum and print dates."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("before_mod", metavar="BEFORE_MOD", type=Path)
    parser.add_argument("after_mod", metavar="AFTER_MOD", type=Path)
    parser.add_argument("before_sum", metavar="BEFORE_SUM", type=Path)
    parser.add_argument("after_sum", metavar="AFTER_SUM", type=Path)
    args = parser.parse_args(argv)
    try:
        targets = changed_modules(
            read_bounded(args.before_mod, MAX_MOD_BYTES),
            read_bounded(args.after_mod, MAX_MOD_BYTES),
            read_bounded(args.before_sum, MAX_MOD_BYTES),
            read_bounded(args.after_sum, MAX_MOD_BYTES),
        )
        report_releases(targets, lambda item: published(*item, fetch=fetch))
    except CLI_ERRORS as err:
        sys.stderr.write(f"{err}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
