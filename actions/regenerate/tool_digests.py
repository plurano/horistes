#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Correct archive SHA-256 digests paired with pinned tool versions in declared files."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

TOKEN_ENV = "TOOL_DIGESTS_TOKEN"
API_HOST = "api.github.com"
USER_AGENT = "horistes-tool-digests"
CHUNK_BYTES = 64 * 1024
MAX_CHECKSUM_BYTES = 1 * 1024 * 1024
MAX_API_BYTES = 4 * 1024 * 1024
MAX_ASSET_BYTES = 512 * 1024 * 1024
MAX_REDIRECTS = 5
REQUEST_TIMEOUT = 60.0
RUN_TIMEOUT = 900.0
MAX_FILE_LINES = 100_000
MAX_CHECKSUM_LINES = 10_000
MAX_RELEASE_ASSETS = 1_000

COMMENT_RE = re.compile(r"^[ \t]*#")
ASSIGN_RE = re.compile(r"^[ \t]*(?P<name>[A-Z][A-Z0-9_]*)[ \t]*[:=][ \t]*(?P<rest>.*)$")
VERSION_RHS_RE = re.compile(
    r'^(?:"(?P<dq>v?[0-9]+\.[0-9]+\.[0-9]+)"'
    r"|'(?P<sq>v?[0-9]+\.[0-9]+\.[0-9]+)'"
    r"|(?P<uq>v?[0-9]+\.[0-9]+\.[0-9]+))"
    r"(?:[ \t]+#.*)?[ \t]*$"
)
DIGEST_RHS_RE = re.compile(
    r'^(?:"(?P<dq>[0-9a-fA-F]{64})"'
    r"|'(?P<sq>[0-9a-fA-F]{64})'"
    r"|(?P<uq>[0-9a-fA-F]{64}))"
    r"(?:[ \t]+#.*)?[ \t]*$"
)
FORWARD_RHS_RE = re.compile(r"""^["']?\$""")
CHECKSUM_NAME_RE = re.compile(r"checksum|shasum|sha[-_]?[0-9]", re.IGNORECASE | re.ASCII)
HEX64_FULL_RE = re.compile(r"^[0-9a-fA-F]{64}$")
HEX64_MASK_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
FORGE_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")

OS_TOKENS = {"LINUX": "linux", "MACOS": "darwin", "DARWIN": "darwin", "WINDOWS": "windows"}
ARCH_TOKENS = {
    "X64": "x64",
    "X86_64": "x64",
    "AMD64": "x64",
    "ARM64": "arm64",
    "AARCH64": "arm64",
}
LIBC_TOKENS = {"GNU": "gnu", "MUSL": "musl", "MSVC": "msvc"}
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
TRANSIENT_ERRORS = (TimeoutError, ConnectionError, http.client.HTTPException, OSError)


class DigestError(Exception):
    """Pin syntax, verification, network or attestation failure."""


@contextmanager
def _located(where: str) -> Iterator[None]:
    """Put the location in front of any failure that does not carry it yet.

    Every exception type counts: a list of types let one failure after another escape bare.
    """
    try:
        yield
    except Exception as err:
        if str(err).startswith(f"{where}:"):
            raise
        raise DigestError(f"{where}: {_reason(err)}") from err


def _reason(err: Exception) -> str:
    """Text of a failure, with its type where the text alone says too little."""
    if isinstance(
        err, DigestError | OSError | ValueError | RuntimeError | subprocess.SubprocessError
    ):
        return str(err) or type(err).__name__
    return f"{type(err).__name__}: {err}"


class _TransientFetchError(Exception):
    """Retryable transport, timeout or HTTP 5xx failure."""


@dataclass(frozen=True)
class Platform:
    """Normalized operating system, CPU architecture, and optional C runtime."""

    os_name: str
    arch: str
    libc: str | None = None

    @property
    def label(self) -> str:
        """Human-readable platform identifier for diagnostic and summary output."""
        if self.libc:
            return f"{self.os_name}/{self.arch}/{self.libc}"
        return f"{self.os_name}/{self.arch}"


@dataclass(frozen=True)
class ToolSpec:
    """Release layout and verification contract of one covered publisher."""

    repository: str
    tag_template: str
    assets: dict[tuple[str, str, str | None], str]
    checksum_template: str | None = None
    per_asset_checksum: bool = False
    mark: str | None = None
    provenance: bool = False


@dataclass(frozen=True)
class PinEntry:
    """One parsed digest line paired with its preceding tool version line."""

    path: str
    line: int
    line_index: int
    hex_start: int
    hex_end: int
    tool: str
    version: str
    var_name: str
    platform: Platform
    asset_name: str
    old_digest: str


@dataclass
class _ActiveVersion:
    """State of an open <TOOL>_VERSION block while scanning a file."""

    tool: str
    version: str
    line: int
    used: bool = False
    reported_uncovered: bool = False


@dataclass
class _FetchContext:
    """Shared bounded HTTP client state and caches for one regeneration run."""

    opener: object
    token: str | None
    deadline: float
    request_timeout: float
    clock: Callable[[], float]
    work_dir: Path
    verifier: Callable[[Path, str, str, str | None, float], None]
    text_cache: dict[str, str] = field(default_factory=dict)
    release_cache: dict[str, dict[str, object]] = field(default_factory=dict)
    resolved_cache: dict[tuple[str, str, str], tuple[str, str]] = field(default_factory=dict)


TOOLS: dict[str, ToolSpec] = {
    "GITLEAKS": ToolSpec(
        repository="gitleaks/gitleaks",
        tag_template="v{version}",
        checksum_template="gitleaks_{version}_checksums.txt",
        assets={
            ("linux", "x64", None): "gitleaks_{version}_linux_x64.tar.gz",
            ("linux", "arm64", None): "gitleaks_{version}_linux_arm64.tar.gz",
            ("darwin", "x64", None): "gitleaks_{version}_darwin_x64.tar.gz",
            ("darwin", "arm64", None): "gitleaks_{version}_darwin_arm64.tar.gz",
            ("windows", "x64", None): "gitleaks_{version}_windows_x64.zip",
            ("windows", "arm64", None): "gitleaks_{version}_windows_arm64.zip",
        },
    ),
    "TRIVY": ToolSpec(
        repository="aquasecurity/trivy",
        tag_template="v{version}",
        checksum_template="trivy_{version}_checksums.txt",
        assets={
            ("linux", "x64", None): "trivy_{version}_Linux-64bit.tar.gz",
            ("linux", "arm64", None): "trivy_{version}_Linux-ARM64.tar.gz",
            ("darwin", "x64", None): "trivy_{version}_macOS-64bit.tar.gz",
            ("darwin", "arm64", None): "trivy_{version}_macOS-ARM64.tar.gz",
            ("windows", "x64", None): "trivy_{version}_windows-64bit.zip",
        },
    ),
    "CARGO_DENY": ToolSpec(
        repository="EmbarkStudios/cargo-deny",
        tag_template="{version}",
        checksum_template="{asset}.sha256",
        per_asset_checksum=True,
        assets={
            ("linux", "x64", "musl"): "cargo-deny-{version}-x86_64-unknown-linux-musl.tar.gz",
            ("linux", "arm64", "musl"): "cargo-deny-{version}-aarch64-unknown-linux-musl.tar.gz",
            ("darwin", "arm64", None): "cargo-deny-{version}-aarch64-apple-darwin.tar.gz",
            ("windows", "x64", "msvc"): "cargo-deny-{version}-x86_64-pc-windows-msvc.tar.gz",
        },
    ),
    "GOLANGCI_LINT": ToolSpec(
        repository="golangci/golangci-lint",
        tag_template="v{version}",
        checksum_template="golangci-lint-{version}-checksums.txt",
        assets={
            ("linux", "x64", None): "golangci-lint-{version}-linux-amd64.tar.gz",
            ("linux", "arm64", None): "golangci-lint-{version}-linux-arm64.tar.gz",
            ("darwin", "x64", None): "golangci-lint-{version}-darwin-amd64.tar.gz",
            ("darwin", "arm64", None): "golangci-lint-{version}-darwin-arm64.tar.gz",
            ("windows", "x64", None): "golangci-lint-{version}-windows-amd64.zip",
            ("windows", "arm64", None): "golangci-lint-{version}-windows-arm64.zip",
        },
    ),
    "OSV_SCANNER": ToolSpec(
        repository="google/osv-scanner",
        tag_template="v{version}",
        checksum_template="osv-scanner_SHA256SUMS",
        assets={
            ("linux", "x64", None): "osv-scanner_linux_amd64",
            ("linux", "arm64", None): "osv-scanner_linux_arm64",
            ("darwin", "x64", None): "osv-scanner_darwin_amd64",
            ("darwin", "arm64", None): "osv-scanner_darwin_arm64",
            ("windows", "x64", None): "osv-scanner_windows_amd64.exe",
            ("windows", "arm64", None): "osv-scanner_windows_arm64.exe",
        },
    ),
    "ACTIONLINT": ToolSpec(
        repository="rhysd/actionlint",
        tag_template="v{version}",
        checksum_template="actionlint_{version}_checksums.txt",
        assets={
            ("linux", "x64", None): "actionlint_{version}_linux_amd64.tar.gz",
            ("linux", "arm64", None): "actionlint_{version}_linux_arm64.tar.gz",
            ("darwin", "x64", None): "actionlint_{version}_darwin_amd64.tar.gz",
            ("darwin", "arm64", None): "actionlint_{version}_darwin_arm64.tar.gz",
            ("windows", "x64", None): "actionlint_{version}_windows_amd64.zip",
            ("windows", "arm64", None): "actionlint_{version}_windows_arm64.zip",
        },
    ),
    "LEFTHOOK": ToolSpec(
        repository="evilmartians/lefthook",
        tag_template="v{version}",
        checksum_template="lefthook_checksums.txt",
        assets={
            ("linux", "x64", None): "lefthook_{version}_Linux_x86_64",
            ("linux", "arm64", None): "lefthook_{version}_Linux_arm64",
            ("darwin", "x64", None): "lefthook_{version}_MacOS_x86_64",
            ("darwin", "arm64", None): "lefthook_{version}_MacOS_arm64",
            ("windows", "x64", None): "lefthook_{version}_Windows_x86_64.exe",
            ("windows", "arm64", None): "lefthook_{version}_Windows_arm64.exe",
        },
    ),
    "CARGO_MUTANTS": ToolSpec(
        repository="sourcefrog/cargo-mutants",
        tag_template="v{version}",
        mark="27.1.0",
        assets={
            ("linux", "x64", "gnu"): "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz",
            ("darwin", "x64", None): "cargo-mutants-x86_64-apple-darwin.tar.gz",
            ("windows", "x64", "msvc"): "cargo-mutants-x86_64-pc-windows-msvc.zip",
        },
    ),
    "CARGO_SEMVER_CHECKS": ToolSpec(
        repository="obi1kenobi/cargo-semver-checks",
        tag_template="v{version}",
        mark="0.52.0",
        assets={
            ("linux", "x64", "gnu"): "cargo-semver-checks-x86_64-unknown-linux-gnu.tar.gz",
            ("linux", "x64", "musl"): "cargo-semver-checks-x86_64-unknown-linux-musl.tar.gz",
            ("linux", "arm64", "gnu"): "cargo-semver-checks-aarch64-unknown-linux-gnu.tar.gz",
            ("linux", "arm64", "musl"): "cargo-semver-checks-aarch64-unknown-linux-musl.tar.gz",
            ("darwin", "x64", None): "cargo-semver-checks-x86_64-apple-darwin.tar.gz",
            ("darwin", "arm64", None): "cargo-semver-checks-aarch64-apple-darwin.tar.gz",
            ("windows", "x64", "msvc"): "cargo-semver-checks-x86_64-pc-windows-msvc.zip",
            ("windows", "arm64", "msvc"): "cargo-semver-checks-aarch64-pc-windows-msvc.zip",
        },
    ),
    "ZIZMOR": ToolSpec(
        repository="zizmorcore/zizmor",
        tag_template="v{version}",
        mark="1.33.1",
        provenance=True,
        assets={
            ("linux", "x64", "gnu"): "zizmor-x86_64-unknown-linux-gnu.tar.gz",
            ("linux", "arm64", "gnu"): "zizmor-aarch64-unknown-linux-gnu.tar.gz",
            ("darwin", "x64", None): "zizmor-x86_64-apple-darwin.tar.gz",
            ("darwin", "arm64", None): "zizmor-aarch64-apple-darwin.tar.gz",
            ("windows", "x64", "msvc"): "zizmor-x86_64-pc-windows-msvc.zip",
        },
    ),
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Stop urllib from following redirects automatically so policy runs on each hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Return None so urllib surfaces the 3xx response as an HTTPError."""
        return None


COVERED_NAMES = {tool.replace("_", ""): tool for tool in TOOLS}
COVERED_NAME_RE = re.compile(
    "|".join(t.replace("_", "[-_]?") for t in TOOLS), re.IGNORECASE | re.ASCII
)


def build_opener() -> urllib.request.OpenerDirector:
    """Create the default redirect-disabled HTTPS opener."""
    return urllib.request.build_opener(_NoRedirectHandler)


def _regenerate_module() -> ModuleType:
    """Load sibling regenerate.py by path so isolated mode (-I) shares declared_paths."""
    cached = sys.modules.get("horistes_regenerate")
    if isinstance(cached, ModuleType):
        return cached
    path = Path(__file__).resolve().with_name("regenerate.py")
    spec = importlib.util.spec_from_file_location("horistes_regenerate", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["horistes_regenerate"] = module
    spec.loader.exec_module(module)
    return module


def load_declared_paths(root: Path) -> set[str]:
    """Read .github/generated-files through regenerate.py's single implementation."""
    return _regenerate_module().declared_paths(root)


def _line_count(text: str) -> int:
    """Lines in a text; a last line without its line end counts too."""
    return text.count("\n") + (not text.endswith("\n") and text != "")


def split_lines(text: str) -> list[tuple[str, str]]:
    """Split text strictly on LF and CRLF without breaking on Unicode line separators."""
    if not text:
        return []
    if _line_count(text) > MAX_FILE_LINES:
        raise DigestError(f"file exceeds {MAX_FILE_LINES} lines")
    raw_parts = text.split("\n")
    lines = [
        (part[:-1], "\r\n") if part.endswith("\r") else (part, "\n") for part in raw_parts[:-1]
    ]
    if raw_parts[-1]:
        lines.append((raw_parts[-1], ""))
    return lines


def mask_hex64(text: str) -> str:
    """Replace standalone 64-hex substrings with zeros to verify non-digest bytes stay fixed."""
    return HEX64_MASK_RE.sub("0" * 64, text)


def _platform_tokens(raw_platform: str, where: str) -> list[str]:
    """Split a platform suffix into tokens while keeping X86_64 together."""
    parts = raw_platform.split("_")
    if "" in parts:
        raise DigestError(f"{where}: empty platform token in {raw_platform!r}")
    tokens: list[str] = []
    idx = 0
    for _ in range(len(parts)):
        if idx >= len(parts):
            break
        if parts[idx : idx + 2] == ["X86", "64"]:
            tokens.append("X86_64")
            idx += 2
        else:
            tokens.append(parts[idx])
            idx += 1
    return tokens


def _apply_platform_modifier(
    tok: str,
    arch: str | None,
    libc: str | None,
    where: str,
) -> tuple[str | None, str | None]:
    """Apply one architecture or C-runtime modifier token, rejecting duplicates or unknowns."""
    if tok in ARCH_TOKENS:
        if arch is not None:
            raise DigestError(f"{where}: duplicate architecture token {tok!r}")
        return ARCH_TOKENS[tok], libc
    if tok in LIBC_TOKENS:
        if libc is not None:
            raise DigestError(f"{where}: duplicate libc token {tok!r}")
        return arch, LIBC_TOKENS[tok]
    raise DigestError(f"{where}: unknown platform token {tok!r}")


def parse_platform(raw_platform: str, where: str) -> Platform:
    """Normalize a platform token string into (os, arch, libc) or fail on unknown tokens."""
    if not raw_platform:
        return Platform("linux", "x64", None)
    tokens = _platform_tokens(raw_platform, where)
    os_name = OS_TOKENS.get(tokens[0])
    if os_name is None:
        raise DigestError(f"{where}: unknown platform token {tokens[0]!r}")
    arch: str | None = None
    libc: str | None = None
    for tok in tokens[1:]:
        arch, libc = _apply_platform_modifier(tok, arch, libc, where)
    return Platform(os_name, arch or "x64", libc)


def _covered_digest_key(name: str) -> tuple[str, str, str] | None:
    """Match a variable name against covered <TOOL>_SHA256 forms."""
    for tool in TOOLS:
        if name == f"{tool}_SHA256":
            return tool, "plain", ""
        if name.startswith(f"{tool}_SHA256_"):
            return tool, "after", name.removeprefix(f"{tool}_SHA256_")
        if name.startswith(f"{tool}_") and name.endswith("_SHA256"):
            return tool, "before", name.removeprefix(f"{tool}_").removesuffix("_SHA256")
    return None


def _libc_candidates(tool: str, var_name: str, form: str, raw_platform: str) -> tuple[str, str]:
    """Build the two explicit GNU and MUSL variable names for an ambiguous pin."""
    if form == "plain":
        return f"{tool}_SHA256_LINUX_GNU", f"{tool}_SHA256_LINUX_MUSL"
    if form == "after":
        return f"{var_name}_GNU", f"{var_name}_MUSL"
    return f"{tool}_{raw_platform}_GNU_SHA256", f"{tool}_{raw_platform}_MUSL_SHA256"


def resolve_asset(
    tool: str,
    version: str,
    var_name: str,
    form: str,
    raw_platform: str,
    where: str,
) -> tuple[Platform, str]:
    """Select the exact publisher archive name for a covered digest variable."""
    spec = TOOLS[tool]
    if form != "plain" and not raw_platform:
        raise DigestError(f"{where}: empty platform token in {var_name}")
    platform = parse_platform(raw_platform, where)
    if platform.libc is not None:
        template = spec.assets.get((platform.os_name, platform.arch, platform.libc))
        if template is None:
            raise DigestError(f"{where}: no {tool} asset for platform {platform.label}")
        return platform, template.format(version=version)
    matches = [
        (libc_key, tmpl)
        for (os_key, arch_key, libc_key), tmpl in spec.assets.items()
        if os_key == platform.os_name and arch_key == platform.arch
    ]
    if not matches:
        raise DigestError(f"{where}: no {tool} asset for platform {platform.label}")
    if len(matches) > 1:
        gnu_var, musl_var = _libc_candidates(tool, var_name, form, raw_platform)
        raise DigestError(
            f"{where}: {tool} ships gnu and musl for {platform.label}; use {gnu_var} or {musl_var}"
        )
    only_libc, template = matches[0]
    return Platform(platform.os_name, platform.arch, only_libc), template.format(version=version)


def _matched_group(match: re.Match[str]) -> str:
    """Return whichever quoted or unquoted capture group matched."""
    for group in ("dq", "sq", "uq"):
        val = match.group(group)
        if val is not None:
            return val
    raise RuntimeError("capture group missing")


def _digest_span(assign_match: re.Match[str], rhs_match: re.Match[str]) -> tuple[int, int]:
    """Locate the exact 64-character slice of the hex digest within one line body."""
    base = assign_match.start("rest")
    for group in ("dq", "sq", "uq"):
        if rhs_match.group(group) is not None:
            return base + rhs_match.start(group), base + rhs_match.end(group)
    raise RuntimeError("digest group missing")


def _check_active_version(
    rel_path: str,
    line_no: int,
    tool: str,
    name: str,
    active: _ActiveVersion | None,
    seen_versions: dict[str, tuple[str, int]],
) -> _ActiveVersion:
    """Ensure a covered digest line follows its version line and agrees across the file."""
    if active is None or active.tool != tool:
        raise DigestError(
            f"{rel_path}:{line_no}: {tool}: {name} has no {tool}_VERSION line directly before it"
        )
    if not active.used:
        prior = seen_versions.get(tool)
        if prior is not None and prior[0] != active.version:
            raise DigestError(
                f"{rel_path}:{active.line}: {tool}: version {active.version} "
                f"conflicts with {prior[0]} at line {prior[1]}"
            )
        seen_versions.setdefault(tool, (active.version, active.line))
        active.used = True
    return active


def _record_covered_digest(
    rel_path: str,
    line_no: int,
    line_idx: int,
    body: str,
    assign_match: re.Match[str],
    covered: tuple[str, str, str],
    active: _ActiveVersion | None,
    seen_versions: dict[str, tuple[str, int]],
) -> PinEntry | None:
    """Validate and construct one covered PinEntry, or return None for a $-forward."""
    tool, form, raw_platform = covered
    name, rest = assign_match.group("name"), assign_match.group("rest")
    if FORWARD_RHS_RE.match(rest):
        return None
    where = f"{rel_path}:{line_no}: {tool}"
    rhs_match = DIGEST_RHS_RE.match(rest)
    if rhs_match is None:
        raise DigestError(f"{where}: invalid 64-hex digest in {name}")
    checked = _check_active_version(rel_path, line_no, tool, name, active, seen_versions)
    platform, asset_name = resolve_asset(tool, checked.version, name, form, raw_platform, where)
    start, end = _digest_span(assign_match, rhs_match)
    return PinEntry(
        path=rel_path,
        line=line_no,
        line_index=line_idx,
        hex_start=start,
        hex_end=end,
        tool=tool,
        version=checked.version,
        var_name=name,
        platform=platform,
        asset_name=asset_name,
        old_digest=body[start:end],
    )


def _parse_version_assignment(name: str, rest: str, line_no: int) -> _ActiveVersion | None:
    """Parse a <TOOL>_VERSION assignment into an _ActiveVersion when its value is v?X.Y.Z."""
    ver_match = VERSION_RHS_RE.match(rest)
    if ver_match is None:
        return None
    tool = name.removesuffix("_VERSION")
    version = _matched_group(ver_match).removeprefix("v")
    return _ActiveVersion(tool=tool, version=version, line=line_no)


def _names_longer_tool(active: _ActiveVersion | None, tool: str, name: str) -> bool:
    """Whether version line and digest both name another tool that only shares the prefix."""
    if active is None or not active.tool.startswith(f"{tool}_"):
        return False
    return name.startswith(f"{active.tool}_")


def _note_unread_digest(rel_path: str, line_no: int, body: str, notes: list[str]) -> None:
    """Report a line that holds a digest and names a covered tool but was not read as a pin."""
    named = COVERED_NAME_RE.search(body)
    if named is not None and HEX64_MASK_RE.search(body) is not None:
        where = f"{rel_path}:{line_no}: {COVERED_NAMES[re.sub('[-_]', '', named.group()).upper()]}"
        notes.append(f"{where}: digest form not read, left unchanged")


def _is_uncovered_digest(name: str, rest: str, active: _ActiveVersion | None) -> bool:
    """Whether an assignment is a 64-hex digest line belonging to an uncovered tool version."""
    if active is None or active.tool in TOOLS:
        return False
    return name.startswith(f"{active.tool}_") and DIGEST_RHS_RE.match(rest) is not None


def _is_read_digest(
    assign: re.Match[str] | None, active: _ActiveVersion | None, pins: list[PinEntry], idx: int
) -> bool:
    """Whether this line became a pin, or belongs to a pair already reported as not covered."""
    if pins and pins[-1].line_index == idx:
        return True
    return assign is not None and _is_uncovered_digest(
        assign.group("name"), assign.group("rest"), active
    )


def _scan_assignment(
    rel_path: str,
    line_no: int,
    body: str,
    assign: re.Match[str],
    active: _ActiveVersion | None,
    seen_versions: dict[str, tuple[str, int]],
    pins: list[PinEntry],
    uncovered_notes: list[str],
) -> _ActiveVersion | None:
    """Advance file-pin scanning across one key-value assignment line."""
    name, rest = assign.group("name"), assign.group("rest")
    if name.endswith("_VERSION") and len(name) > len("_VERSION"):
        return _parse_version_assignment(name, rest, line_no)
    covered = _covered_digest_key(name)
    if covered is not None and not _names_longer_tool(active, covered[0], name):
        pin = _record_covered_digest(
            rel_path, line_no, line_no - 1, body, assign, covered, active, seen_versions
        )
        if pin is None:
            return None
        pins.append(pin)
        return active
    if _is_uncovered_digest(name, rest, active) and active is not None:
        if not active.reported_uncovered:
            uncovered_notes.append(
                f"{rel_path}:{active.line}: {active.tool}: not covered, left unchanged"
            )
            active.reported_uncovered = True
        return active
    return None


def parse_file_pins(
    rel_path: str,
    lines: list[tuple[str, str]],
    uncovered_notes: list[str],
) -> list[PinEntry]:
    """Scan one file's lines for covered tool pins and report uncovered tool pairs."""
    pins: list[PinEntry] = []
    seen_versions: dict[str, tuple[str, int]] = {}
    active: _ActiveVersion | None = None
    for idx, (body, _) in enumerate(lines):
        if COMMENT_RE.match(body):
            _note_unread_digest(rel_path, idx + 1, body, uncovered_notes)
            continue
        assign = ASSIGN_RE.match(body)
        if assign is None:
            active = None
        else:
            active = _scan_assignment(
                rel_path, idx + 1, body, assign, active, seen_versions, pins, uncovered_notes
            )
        if not _is_read_digest(assign, active, pins, idx):
            _note_unread_digest(rel_path, idx + 1, body, uncovered_notes)
    return pins


def _remaining_timeout(ctx: _FetchContext, where: str) -> float:
    """Return the per-call timeout bounded by the overall run deadline."""
    remaining = ctx.deadline - ctx.clock()
    if remaining <= 0:
        raise DigestError(f"{where}: time limit exceeded")
    return min(ctx.request_timeout, remaining)


def _request_for_hop(
    ctx: _FetchContext,
    url: str,
    accept: str,
    hop: int,
    where: str,
) -> urllib.request.Request:
    """Build an HTTPS-only Request, attaching the token strictly to hop 0 on api.github.com."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise DigestError(f"{where}: refused non-https URL {url}")
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    if hop == 0 and ctx.token and parsed.hostname.lower() == API_HOST:
        headers["Authorization"] = f"Bearer {ctx.token}"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    return urllib.request.Request(url, headers=headers)


def _resolve_redirect(current: str, location: str | None, hop: int, where: str) -> str:
    """Validate one redirect Location header and enforce HTTPS and hop bounds."""
    if not location:
        raise DigestError(f"{where}: redirect from {current} missing Location header")
    target = urllib.parse.urljoin(current, location)
    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme != "https" or not parsed.hostname:
        raise DigestError(f"{where}: refused non-https redirect {target}")
    if hop >= MAX_REDIRECTS:
        raise DigestError(f"{where}: GET {current}: too many redirects")
    return target


def _handle_http_error(
    err: urllib.error.HTTPError,
    current: str,
    hop: int,
    where: str,
) -> str:
    """Extract a redirect target from a 3xx HTTPError or raise transient/permanent errors."""
    code = err.code
    location = err.headers.get("Location") if err.headers else None
    err.close()
    if code in REDIRECT_CODES:
        return _resolve_redirect(current, location, hop, where)
    if 500 <= code <= 599:
        raise _TransientFetchError(f"{where}: GET {current}: HTTP {code}") from err
    raise DigestError(f"{where}: GET {current}: HTTP {code}") from err


def _open_one_hop(
    ctx: _FetchContext,
    current: str,
    accept: str,
    hop: int,
    where: str,
) -> tuple[object | None, str]:
    """Execute one HTTP hop, returning (None, next_url) on redirect or (response, url)."""
    request = _request_for_hop(ctx, current, accept, hop, where)
    timeout = _remaining_timeout(ctx, where)
    open_fn = getattr(ctx.opener, "open", ctx.opener)
    try:
        response = open_fn(request, timeout=timeout)
    except urllib.error.HTTPError as err:
        return None, _handle_http_error(err, current, hop, where)
    except urllib.error.URLError as err:
        if isinstance(err.reason, TRANSIENT_ERRORS):
            raise _TransientFetchError(f"{where}: GET {current}: {err.reason}") from err
        raise DigestError(f"{where}: GET {current}: {err.reason}") from err
    except TRANSIENT_ERRORS as err:
        raise _TransientFetchError(f"{where}: GET {current}: {err}") from err
    code = getattr(response, "status", None) or response.getcode()
    if code in REDIRECT_CODES:
        location = response.headers.get("Location") if response.headers else None
        response.close()
        return None, _resolve_redirect(current, location, hop, where)
    return response, current


def _open_following_redirects(ctx: _FetchContext, url: str, accept: str, where: str):
    """Follow HTTPS redirects without forwarding credentials across any redirect hop."""
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        try:
            response, current = _open_one_hop(ctx, current, accept, hop, where)
        except ValueError as err:
            raise DigestError(f"{where}: GET {current}: malformed URL: {err}") from err
        if response is not None:
            return response, current
    raise DigestError(f"{where}: GET {url}: too many redirects")


def _read_chunk(response, url: str, where: str) -> bytes:
    """Read what is there, not a full block; one call can still take several receives."""
    try:
        return response.read1(CHUNK_BYTES)
    except TRANSIENT_ERRORS as err:
        raise _TransientFetchError(f"{where}: read {url}: {err}") from err


def _read_bounded_bytes(
    ctx: _FetchContext,
    response,
    max_bytes: int,
    url: str,
    where: str,
) -> bytes:
    """Read up to max_bytes into memory while enforcing size and run-deadline limits."""
    chunks: list[bytes] = []
    total = 0
    for _ in range(max_bytes + 2):
        _remaining_timeout(ctx, where)
        block = _read_chunk(response, url, where)
        if not block:
            return b"".join(chunks)
        total += len(block)
        if total > max_bytes:
            raise DigestError(f"{where}: GET {url} exceeds size limit of {max_bytes} bytes")
        chunks.append(block)
    raise DigestError(f"{where}: GET {url} exceeds size limit of {max_bytes} bytes")


def _stream_to_file_and_hash(
    ctx: _FetchContext,
    response,
    dest: Path,
    max_bytes: int,
    url: str,
    where: str,
) -> str:
    """Stream response bytes to dest while computing SHA-256 and enforcing bounds."""
    hasher = hashlib.sha256()
    total = 0
    with dest.open("wb") as out:
        for _ in range(max_bytes + 2):
            _remaining_timeout(ctx, where)
            block = _read_chunk(response, url, where)
            if not block:
                return hasher.hexdigest()
            total += len(block)
            if total > max_bytes:
                raise DigestError(f"{where}: GET {url} exceeds size limit of {max_bytes} bytes")
            hasher.update(block)
            out.write(block)
    raise DigestError(f"{where}: GET {url} exceeds size limit of {max_bytes} bytes")


def _fetch_bytes(
    ctx: _FetchContext,
    url: str,
    accept: str,
    max_bytes: int,
    where: str,
) -> bytes:
    """Fetch bounded response bytes with at most one retry on transient failures."""
    for attempt in range(2):
        try:
            response, final_url = _open_following_redirects(ctx, url, accept, where)
            with response:
                return _read_bounded_bytes(ctx, response, max_bytes, final_url, where)
        except _TransientFetchError as err:
            if attempt == 1 or ctx.clock() >= ctx.deadline:
                raise DigestError(str(err)) from err
    raise DigestError(f"{where}: GET {url} failed")


def _download_asset(ctx: _FetchContext, url: str, where: str) -> tuple[Path, str]:
    """Stream an archive to a temporary file with one retry on transient errors."""
    fd, raw_name = tempfile.mkstemp(dir=ctx.work_dir, prefix="asset-")
    os.close(fd)
    dest = Path(raw_name)
    succeeded = False
    try:
        for attempt in range(2):
            try:
                response, final_url = _open_following_redirects(ctx, url, "*/*", where)
                with response:
                    digest = _stream_to_file_and_hash(
                        ctx, response, dest, MAX_ASSET_BYTES, final_url, where
                    )
                succeeded = True
                return dest, digest
            except _TransientFetchError as err:
                if attempt == 1 or ctx.clock() >= ctx.deadline:
                    raise DigestError(str(err)) from err
        raise DigestError(f"{where}: GET {url} failed")
    finally:
        if not succeeded:
            dest.unlink(missing_ok=True)


def _parse_per_asset_checksum(
    lines: list[tuple[str, str]],
    asset_name: str,
    checksum_name: str,
    where: str,
) -> str:
    """Extract the single bare or named 64-hex digest from a per-asset .sha256 file."""
    entries = [body.strip() for body, _ in lines if body.strip()]
    if not entries:
        raise DigestError(f"{where}: missing entry in {checksum_name}")
    if len(entries) > 1:
        raise DigestError(f"{where}: duplicate entries in {checksum_name}")
    parts = entries[0].split(None, 1)
    if len(parts) == 2 and parts[1].strip().removeprefix("*") != asset_name:
        raise DigestError(f"{where}: missing entry for {asset_name} in {checksum_name}")
    if not HEX64_FULL_RE.fullmatch(parts[0]):
        raise DigestError(f"{where}: non-hex digest in {checksum_name}")
    return parts[0].lower()


def parse_checksum_text(
    text: str,
    asset_name: str,
    *,
    per_asset: bool,
    checksum_name: str,
    where: str,
) -> str:
    """Extract the single 64-hex SHA-256 entry for asset_name from a checksum file."""
    if _line_count(text) > MAX_CHECKSUM_LINES:
        raise DigestError(f"{where}: {checksum_name} exceeds {MAX_CHECKSUM_LINES} lines")
    lines = split_lines(text)
    if per_asset:
        return _parse_per_asset_checksum(lines, asset_name, checksum_name, where)
    matches: list[str] = []
    for body, _ in lines:
        parts = body.strip().split(None, 1)
        if len(parts) != 2 or parts[1].strip().removeprefix("*") != asset_name:
            continue
        if not HEX64_FULL_RE.fullmatch(parts[0]):
            raise DigestError(f"{where}: non-hex digest for {asset_name} in {checksum_name}")
        matches.append(parts[0].lower())
    if not matches:
        raise DigestError(f"{where}: missing entry for {asset_name} in {checksum_name}")
    if len(matches) > 1:
        raise DigestError(f"{where}: duplicate entry for {asset_name} in {checksum_name}")
    return matches[0]


def _is_checksum_asset_name(name: str) -> bool:
    """Detect whether a release asset name is a published checksum file."""
    return CHECKSUM_NAME_RE.search(name) is not None


def _fetch_release(ctx: _FetchContext, repository: str, tag: str, where: str) -> dict[str, object]:
    """Read and validate a GitHub release JSON record from api.github.com."""
    url = f"https://{API_HOST}/repos/{repository}/releases/tags/{tag}"
    cached = ctx.release_cache.get(url)
    if cached is not None:
        return cached
    raw = _fetch_bytes(ctx, url, "application/vnd.github+json", MAX_API_BYTES, where)
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise DigestError(f"{where}: invalid release JSON from {url}: {err}") from err
    if not isinstance(decoded, dict) or not isinstance(decoded.get("assets"), list):
        raise DigestError(f"{where}: release JSON from {url} lacks assets list")
    if len(decoded["assets"]) > MAX_RELEASE_ASSETS:
        raise DigestError(f"{where}: release JSON exceeds {MAX_RELEASE_ASSETS} assets")
    ctx.release_cache[url] = decoded
    return decoded


def _release_asset_record(
    release: dict[str, object],
    asset_name: str,
    mark: str | None,
    where: str,
) -> dict[str, object]:
    """Refuse releases that now publish a checksum file and return the target asset record."""
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise DigestError(f"{where}: malformed release assets list")
    found: list[dict[str, object]] = []
    for entry in assets:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise DigestError(f"{where}: malformed asset entry in release record")
        entry_name = entry["name"]
        if _is_checksum_asset_name(entry_name):
            raise DigestError(
                f"{where}: release lists checksum file {entry_name}; "
                f"mark at {mark} has lost its reason"
            )
        if entry_name == asset_name:
            found.append(entry)
    if len(found) != 1:
        raise DigestError(f"{where}: asset {asset_name} missing from release record")
    return found[0]


def verify_gh_attestation(
    asset_path: Path,
    repository: str,
    tag: str,
    token: str | None,
    timeout: float,
) -> None:
    """Verify SLSA provenance of asset_path bound to refs/tags/<tag> via gh CLI."""
    child_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {TOKEN_ENV, "GH_TOKEN", "GITHUB_TOKEN"}
    }
    if token:
        child_env["GH_TOKEN"] = token
    argv = [
        "gh",
        "attestation",
        "verify",
        str(asset_path),
        "--repo",
        repository,
        "--source-ref",
        f"refs/tags/{tag}",
    ]
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=child_env,
        )
    except FileNotFoundError as err:
        raise DigestError("gh CLI not found for attestation verification") from err
    except subprocess.TimeoutExpired as err:
        raise DigestError("gh attestation verify timed out") from err
    if done.returncode != 0:
        lines = split_lines((done.stderr or done.stdout).strip())
        summary = lines[0][0] if lines else f"exit {done.returncode}"
        raise DigestError(f"gh attestation verify failed: {summary}")


def _fetch_checksum_text(ctx: _FetchContext, url: str, name: str, where: str) -> str:
    """Download and cache a UTF-8 checksum file within MAX_CHECKSUM_BYTES."""
    cached = ctx.text_cache.get(url)
    if cached is not None:
        return cached
    raw = _fetch_bytes(ctx, url, "*/*", MAX_CHECKSUM_BYTES, where)
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise DigestError(f"{where}: {name} is not UTF-8") from err
    ctx.text_cache[url] = decoded
    return decoded


def _resolve_with_checksum(
    ctx: _FetchContext,
    spec: ToolSpec,
    version: str,
    tag: str,
    asset_name: str,
    where: str,
) -> tuple[str, str]:
    """Verify an unmarked tool's downloaded archive against its published checksum file."""
    if spec.checksum_template is None:
        raise RuntimeError("missing checksum template")
    checksum_name = spec.checksum_template.format(version=version, asset=asset_name)
    base = f"https://github.com/{spec.repository}/releases/download/{tag}"
    checksum_text = _fetch_checksum_text(ctx, f"{base}/{checksum_name}", checksum_name, where)
    expected = parse_checksum_text(
        checksum_text,
        asset_name,
        per_asset=spec.per_asset_checksum,
        checksum_name=checksum_name,
        where=where,
    )
    asset_path, actual = _download_asset(ctx, f"{base}/{asset_name}", where)
    asset_path.unlink(missing_ok=True)
    if actual != expected:
        raise DigestError(
            f"{where}: checksum mismatch for {asset_name}: "
            f"{checksum_name} has {expected[:12]}, asset has {actual[:12]}"
        )
    return actual, f"checksum file {checksum_name}"


def _resolve_provenance(
    ctx: _FetchContext,
    spec: ToolSpec,
    tag: str,
    asset_url: str,
    where: str,
) -> tuple[str, str]:
    """Verify a marked provenance tool via gh attestation verify without consulting forge digest."""
    asset_path, actual = _download_asset(ctx, asset_url, where)
    try:
        timeout = _remaining_timeout(ctx, where)
        ctx.verifier(asset_path, spec.repository, tag, ctx.token, timeout)
    except DigestError as err:
        raise DigestError(f"{where}: {err}") from err
    finally:
        asset_path.unlink(missing_ok=True)
    return actual, f"provenance attestation of {spec.repository}, marked at {spec.mark}"


def _resolve_marked(
    ctx: _FetchContext,
    spec: ToolSpec,
    tag: str,
    asset_name: str,
    where: str,
) -> tuple[str, str]:
    """Verify a marked tool via provenance attestation or the forge release asset digest."""
    release = _fetch_release(ctx, spec.repository, tag, where)
    record = _release_asset_record(release, asset_name, spec.mark, where)
    asset_url = f"https://github.com/{spec.repository}/releases/download/{tag}/{asset_name}"
    if spec.provenance:
        return _resolve_provenance(ctx, spec, tag, asset_url, where)
    raw_digest = record.get("digest")
    match = FORGE_DIGEST_RE.fullmatch(raw_digest) if isinstance(raw_digest, str) else None
    if match is None:
        raise DigestError(f"{where}: forge release asset {asset_name} lacks sha256 digest field")
    expected = match.group(1).lower()
    asset_path, actual = _download_asset(ctx, asset_url, where)
    asset_path.unlink(missing_ok=True)
    if actual != expected:
        raise DigestError(
            f"{where}: forge digest mismatch for {asset_name}: "
            f"forge has {expected[:12]}, asset has {actual[:12]}"
        )
    return actual, f"forge record of {spec.repository}, marked at {spec.mark}"


def resolve_pin(ctx: _FetchContext, pin: PinEntry) -> tuple[str, str]:
    """Resolve and verify the SHA-256 digest and source string of one PinEntry."""
    cache_key = (pin.tool, pin.version, pin.asset_name)
    cached = ctx.resolved_cache.get(cache_key)
    if cached is not None:
        return cached
    spec = TOOLS[pin.tool]
    tag = spec.tag_template.format(version=pin.version)
    where = f"{pin.path}:{pin.line}: {pin.tool}"
    with _located(where):
        if spec.checksum_template is not None:
            result = _resolve_with_checksum(ctx, spec, pin.version, tag, pin.asset_name, where)
        else:
            result = _resolve_marked(ctx, spec, tag, pin.asset_name, where)
    ctx.resolved_cache[cache_key] = result
    return result


def atomic_write(path: Path, data: bytes) -> None:
    """Write data to a sibling temporary file, preserve mode, and replace path atomically."""
    mode = stat.S_IMODE(path.stat().st_mode)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _apply_updates(
    old_text: str,
    lines: list[tuple[str, str]],
    updates: list[tuple[PinEntry, str]],
    rel_path: str,
) -> str:
    """Replace only the 64-hex digest slices and verify the masked file invariant."""
    mutable = list(lines)
    for pin, new_digest in updates:
        if not HEX64_FULL_RE.fullmatch(new_digest) or new_digest != new_digest.lower():
            raise RuntimeError(f"invalid resolved digest {new_digest!r}")
        body, ending = mutable[pin.line_index]
        updated_body = body[: pin.hex_start] + new_digest + body[pin.hex_end :]
        mutable[pin.line_index] = (updated_body, ending)
    new_text = "".join(body + ending for body, ending in mutable)
    if mask_hex64(old_text) != mask_hex64(new_text):
        raise DigestError(f"{rel_path}: non-digest bytes changed during replacement")
    return new_text


def _collect_files(
    root: Path,
) -> tuple[dict[str, tuple[str, list[tuple[str, str]]]], list[PinEntry], list[str]]:
    """Read and parse all existing declared files in deterministic order."""
    declared = sorted(load_declared_paths(root))
    parsed_files: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    all_pins: list[PinEntry] = []
    uncovered_notes: list[str] = []
    for rel_path in declared:
        target = root / rel_path
        with _located(rel_path):
            if not target.exists():
                uncovered_notes.append(f"{rel_path}: declared file does not exist")
                continue
            try:
                text = target.read_bytes().decode("utf-8")
            except UnicodeDecodeError as err:
                raise DigestError("file is not valid UTF-8") from err
            lines = split_lines(text)
            pins = parse_file_pins(rel_path, lines, uncovered_notes)
        parsed_files[rel_path] = (text, lines)
        all_pins.extend(pins)
    return parsed_files, all_pins, uncovered_notes


def _stage_writes(
    root: Path,
    parsed_files: dict[str, tuple[str, list[tuple[str, str]]]],
    updates_by_file: dict[str, list[tuple[PinEntry, str]]],
) -> list[tuple[Path, bytes]]:
    """Prepare validated full-file payloads before touching any file on disk."""
    staged: list[tuple[Path, bytes]] = []
    for rel_path, file_updates in updates_by_file.items():
        old_text, lines = parsed_files[rel_path]
        with _located(rel_path):
            new_text = _apply_updates(old_text, lines, file_updates, rel_path)
        if new_text != old_text:
            staged.append((root / rel_path, new_text.encode("utf-8")))
    return staged


def run(
    root: Path,
    *,
    opener: object | None = None,
    token: str | None = None,
    request_timeout: float = REQUEST_TIMEOUT,
    run_timeout: float = RUN_TIMEOUT,
    clock: Callable[[], float] = time.monotonic,
    verifier: Callable[[Path, str, str, str | None, float], None] = verify_gh_attestation,
) -> list[str]:
    """Resolve all covered pins in declared files and atomically update changed files."""
    parsed_files, all_pins, uncovered_notes = _collect_files(root)
    for note in uncovered_notes:
        sys.stderr.write(note + "\n")
    if not all_pins:
        raise DigestError("no covered tool pins found in declared files")
    effective_token = os.environ.get(TOKEN_ENV) if token is None else token
    updates_by_file: dict[str, list[tuple[PinEntry, str]]] = {}
    summaries: list[str] = []
    with tempfile.TemporaryDirectory(prefix="tool-digests-") as work_raw:
        ctx = _FetchContext(
            opener=build_opener() if opener is None else opener,
            token=effective_token or None,
            deadline=clock() + run_timeout,
            request_timeout=request_timeout,
            clock=clock,
            work_dir=Path(work_raw),
            verifier=verifier,
        )
        for pin in all_pins:
            new_digest, source = resolve_pin(ctx, pin)
            updates_by_file.setdefault(pin.path, []).append((pin, new_digest))
            summaries.append(
                f"{pin.path}:{pin.line}: {pin.tool} {pin.version} {pin.platform.label} "
                f"{pin.old_digest[:12]} -> {new_digest[:12]}; source: {source}"
            )
    for path, payload in _stage_writes(root, parsed_files, updates_by_file):
        with _located(path.relative_to(root).as_posix()):
            atomic_write(path, payload)
    for line in summaries:
        sys.stdout.write(line + "\n")
    return summaries


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the built-in tool-digests generator."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        run(args.root.resolve())
        return 0
    except Exception as err:
        sys.stderr.write(f"tool-digests: {_reason(err)}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
