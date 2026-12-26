# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Offline tests for actions/regenerate/tool_digests.py across pin forms and failure barriers."""

from __future__ import annotations

import email.message
import hashlib
import http.client
import importlib.util
import io
import json
import os
import secrets
import socket
import stat
import subprocess
import sys
import types
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import ROOT

SCRIPT = ROOT / "actions/regenerate/tool_digests.py"
DECLARED = ".github/generated-files"
ZEROS = "0" * 64


def load_module():
    """Load tool_digests.py by path without relying on sys.path."""
    spec = importlib.util.spec_from_file_location("tool_digests_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tool_digests_under_test"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tool_digests():
    """Provide a fresh tool_digests module instance per test."""
    return load_module()


def sha256_hex(payload: bytes) -> str:
    """Return the lowercase 64-hex SHA-256 digest of payload."""
    return hashlib.sha256(payload).hexdigest()


@dataclass
class RecordedRequest:
    """Captured outgoing HTTP request metadata from FakeOpener."""

    url: str
    headers: dict[str, str]
    timeout: float


class FakeResponse:
    """In-memory HTTP response supporting chunked reads, status codes, headers, and context exit."""

    def __init__(
        self,
        body: bytes = b"",
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        read_error: Exception | None = None,
    ) -> None:
        """Initialize response stream and optional mid-stream read failure."""
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}
        self._read_error = read_error
        self.closed = False

    def getcode(self) -> int:
        """Return HTTP status code."""
        return self.status

    def read1(self, size: int = -1) -> bytes:
        """Read up to size bytes or raise a planted mid-stream transport error."""
        if self._read_error is not None:
            raise self._read_error
        return self._stream.read(size)

    def close(self) -> None:
        """Mark response stream closed."""
        self.closed = True
        self._stream.close()

    def __enter__(self) -> FakeResponse:
        """Enter context manager."""
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        """Close response on context exit."""
        self.close()


class FakeOpener:
    """Offline URL table opener recording all requests and timeouts."""

    def __init__(self, table: dict[str, object] | None = None) -> None:
        """Initialize URL response table and empty request log."""
        self.table: dict[str, object] = dict(table or {})
        self.requests: list[RecordedRequest] = []

    def open(self, request: urllib.request.Request, timeout: float = 0.0) -> FakeResponse:
        """Record request and return or raise the configured response for request.full_url."""
        headers = {key.lower(): val for key, val in request.header_items()}
        self.requests.append(RecordedRequest(request.full_url, headers, timeout))
        entry = self.table.get(request.full_url)
        if isinstance(entry, list):
            if not entry:
                raise AssertionError(f"exhausted response queue for {request.full_url}")
            entry = entry.pop(0)
        if entry is None:
            raise http_error(request.full_url, 404)
        if isinstance(entry, Exception):
            raise entry
        if isinstance(entry, bytes):
            return FakeResponse(entry)
        if isinstance(entry, FakeResponse):
            return entry
        raise TypeError(f"unsupported table entry {entry!r}")


def http_error(
    url: str,
    code: int,
    headers: dict[str, str] | None = None,
) -> urllib.error.HTTPError:
    """Build an urllib HTTPError with proper email.message.Message headers."""
    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError(url, code, f"HTTP {code}", msg, io.BytesIO(b""))


def write_repo(root: Path, declared: list[str], files: dict[str, bytes | str]) -> Path:
    """Write .github/generated-files and fixture target files under root."""
    (root / ".github").mkdir(parents=True, exist_ok=True)
    (root / DECLARED).write_text("\n".join(declared) + "\n", encoding="utf-8")
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return root


def add_checksum_fixture(
    table: dict[str, object],
    repo: str,
    tag: str,
    csum_file: str,
    asset: str,
    body: bytes,
) -> str:
    """Populate FakeOpener table entries for one checksum-verified release asset."""
    digest = sha256_hex(body)
    base = f"https://github.com/{repo}/releases/download/{tag}"
    prev = table.get(f"{base}/{csum_file}", b"")
    assert isinstance(prev, bytes)
    if csum_file.endswith(".sha256"):
        line = f"{digest}\n".encode()
    else:
        line = f"{digest}  {asset}\n".encode()
    table[f"{base}/{csum_file}"] = prev + line
    table[f"{base}/{asset}"] = body
    return digest


def add_marked_fixture(
    table: dict[str, object],
    repo: str,
    tag: str,
    asset: str,
    body: bytes,
    *,
    include_digest: bool = True,
) -> str:
    """Populate FakeOpener table entries for one marked release asset and API JSON."""
    digest = sha256_hex(body)
    record: dict[str, object] = {"name": asset}
    if include_digest:
        record["digest"] = f"sha256:{digest}"
    table[f"https://api.github.com/repos/{repo}/releases/tags/{tag}"] = json.dumps(
        {"assets": [record]}
    ).encode()
    table[f"https://github.com/{repo}/releases/download/{tag}/{asset}"] = body
    return digest


def test_correct_digest_stays_and_old_digest_is_corrected(tmp_path, tool_digests):
    """Leave up-to-date bytes untouched and update stale digests while keeping file mode."""
    table: dict[str, object] = {}
    digest = add_checksum_fixture(
        table,
        "gitleaks/gitleaks",
        "v8.30.1",
        "gitleaks_8.30.1_checksums.txt",
        "gitleaks_8.30.1_linux_x64.tar.gz",
        b"gitleaks-linux-x64-archive",
    )
    opener = FakeOpener(table)
    stale = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": stale})
    env_file = tmp_path / "tool-versions.env"
    if os.name == "posix":
        env_file.chmod(0o755)
    summaries = tool_digests.run(tmp_path, opener=opener)
    expected_bytes = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={digest}\n".encode()
    assert env_file.read_bytes() == expected_bytes
    if os.name == "posix":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o755
    assert f"GITLEAKS 8.30.1 linux/x64 {ZEROS[:12]} -> {digest[:12]}" in summaries[0]
    assert "source: checksum file gitleaks_8.30.1_checksums.txt" in summaries[0]

    before_ino = env_file.stat().st_ino
    summaries_again = tool_digests.run(tmp_path, opener=opener)
    assert env_file.read_bytes() == expected_bytes
    assert env_file.stat().st_ino == before_ino
    assert f"{digest[:12]} -> {digest[:12]}" in summaries_again[0]


def test_monkeypatched_opener_crlf_v_prefix_quotes_comments_and_workflow(
    tmp_path, tool_digests, monkeypatch
):
    """Preserve CRLF, quotes, v-prefix, comments, Unicode U+2028 comments, and step $-forwards."""
    table: dict[str, object] = {}
    d_gl_linux = add_checksum_fixture(
        table,
        "gitleaks/gitleaks",
        "v8.30.1",
        "gitleaks_8.30.1_checksums.txt",
        "gitleaks_8.30.1_linux_x64.tar.gz",
        b"gl-linux",
    )
    d_gl_mac = add_checksum_fixture(
        table,
        "gitleaks/gitleaks",
        "v8.30.1",
        "gitleaks_8.30.1_checksums.txt",
        "gitleaks_8.30.1_darwin_arm64.tar.gz",
        b"gl-mac-arm",
    )
    d_cd_win = add_checksum_fixture(
        table,
        "EmbarkStudios/cargo-deny",
        "0.22.3",
        "cargo-deny-0.22.3-x86_64-pc-windows-msvc.tar.gz.sha256",
        "cargo-deny-0.22.3-x86_64-pc-windows-msvc.tar.gz",
        b"cd-win",
    )
    monkeypatch.setattr(tool_digests, "build_opener", lambda: FakeOpener(table))
    workflow = (
        "name: Gate\r\nenv:\r\n"
        '  GITLEAKS_VERSION: "v8.30.1" # keep tag\u2028here\r\n'
        "  # comment between version and first digest\r\n"
        f"  GITLEAKS_SHA256: '{ZEROS}' # linux default\r\n"
        "  # comment between two digests\r\n"
        f'  GITLEAKS_MACOS_AARCH64_SHA256: "{ZEROS}"\r\n'
        "jobs:\r\n  check:\r\n    steps:\r\n      - env:\r\n"
        "          GITLEAKS_SHA256: ${{ env.GITLEAKS_SHA256 }}\r\n"
    ).encode()
    env_raw = (
        "CARGO_DENY_VERSION = 'v0.22.3'\r\n"
        f"CARGO_DENY_SHA256_WINDOWS_AMD64_MSVC = {ZEROS} # bare\r\n"
    ).encode()
    write_repo(
        tmp_path,
        [".github/workflows/ci.yml", "tool-versions.env"],
        {".github/workflows/ci.yml": workflow, "tool-versions.env": env_raw},
    )
    assert tool_digests.main(["--root", str(tmp_path)]) == 0
    expected_wf = (
        workflow.decode("utf-8")
        .replace(f"'{ZEROS}'", f"'{d_gl_linux}'", 1)
        .replace(f'"{ZEROS}"', f'"{d_gl_mac}"', 1)
        .encode()
    )
    assert (tmp_path / ".github/workflows/ci.yml").read_bytes() == expected_wf
    assert (tmp_path / "tool-versions.env").read_bytes() == (
        env_raw.decode("utf-8").replace(ZEROS, d_cd_win, 1).encode()
    )


def test_remaining_checksum_publishers_and_platforms(tmp_path, tool_digests):
    """Resolve TRIVY, GOLANGCI_LINT, OSV_SCANNER, ACTIONLINT, and LEFTHOOK across platforms."""
    table: dict[str, object] = {}
    expected = [
        add_checksum_fixture(
            table,
            "aquasecurity/trivy",
            "v0.77.0",
            "trivy_0.77.0_checksums.txt",
            "trivy_0.77.0_macOS-ARM64.tar.gz",
            b"trivy",
        ),
        add_checksum_fixture(
            table,
            "golangci/golangci-lint",
            "v2.16.0",
            "golangci-lint-2.16.0-checksums.txt",
            "golangci-lint-2.16.0-windows-arm64.zip",
            b"glint",
        ),
        add_checksum_fixture(
            table,
            "google/osv-scanner",
            "v2.8.1",
            "osv-scanner_SHA256SUMS",
            "osv-scanner_windows_amd64.exe",
            b"osv",
        ),
        add_checksum_fixture(
            table,
            "rhysd/actionlint",
            "v1.7.12",
            "actionlint_1.7.12_checksums.txt",
            "actionlint_1.7.12_linux_arm64.tar.gz",
            b"alint",
        ),
        add_checksum_fixture(
            table,
            "evilmartians/lefthook",
            "v2.3.3",
            "lefthook_checksums.txt",
            "lefthook_2.3.3_MacOS_x86_64",
            b"lh",
        ),
    ]
    env_text = (
        f"TRIVY_VERSION=0.77.0\nTRIVY_DARWIN_ARM64_SHA256={ZEROS}\n"
        f"GOLANGCI_LINT_VERSION=2.16.0\nGOLANGCI_LINT_SHA256_WINDOWS_AARCH64={ZEROS}\n"
        f"OSV_SCANNER_VERSION=2.8.1\nOSV_SCANNER_WINDOWS_SHA256={ZEROS}\n"
        f"ACTIONLINT_VERSION=1.7.12\nACTIONLINT_LINUX_ARM64_SHA256={ZEROS}\n"
        f"LEFTHOOK_VERSION=2.3.3\nLEFTHOOK_SHA256_MACOS_X86_64={ZEROS}\n"
    )
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": env_text})
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    updated = (tmp_path / "tool-versions.env").read_text(encoding="utf-8")
    for digest in expected:
        assert digest in updated


def test_marked_publishers_and_same_version_repeat_in_file(tmp_path, tool_digests):
    """Resolve CARGO_MUTANTS, CARGO_SEMVER_CHECKS, ZIZMOR, and repeated same-version pins."""
    table: dict[str, object] = {}
    d_mut = add_marked_fixture(
        table,
        "sourcefrog/cargo-mutants",
        "v27.1.0",
        "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz",
        b"mutants",
    )
    d_sem = add_marked_fixture(
        table,
        "obi1kenobi/cargo-semver-checks",
        "v0.52.0",
        "cargo-semver-checks-x86_64-unknown-linux-musl.tar.gz",
        b"semver-musl",
    )
    d_ziz = add_marked_fixture(
        table,
        "zizmorcore/zizmor",
        "v1.33.1",
        "zizmor-aarch64-apple-darwin.tar.gz",
        b"zizmor-arm",
        include_digest=False,
    )
    env_text = (
        f"CARGO_MUTANTS_VERSION=27.1.0\nCARGO_MUTANTS_SHA256={ZEROS}\n"
        f"CARGO_MUTANTS_VERSION=v27.1.0\nCARGO_MUTANTS_LINUX_GNU_SHA256={ZEROS}\n"
        f"CARGO_SEMVER_CHECKS_VERSION=0.52.0\n"
        f"CARGO_SEMVER_CHECKS_LINUX_X86_64_MUSL_SHA256={ZEROS}\n"
        f"ZIZMOR_VERSION=1.33.1\nZIZMOR_DARWIN_ARM64_SHA256={ZEROS}\n"
    )
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": env_text})
    verified: list[tuple[str, str]] = []

    def fake_verifier(path: Path, repo: str, tag: str, token: str | None, timeout: float) -> None:
        """Record provenance verification arguments on the downloaded archive."""
        assert path.read_bytes() == b"zizmor-arm" and timeout > 0
        verified.append((repo, tag))

    summaries = tool_digests.run(tmp_path, opener=FakeOpener(table), verifier=fake_verifier)
    updated = (tmp_path / "tool-versions.env").read_text(encoding="utf-8")
    assert updated.count(d_mut) == 2 and d_sem in updated and d_ziz in updated
    assert verified == [("zizmorcore/zizmor", "v1.33.1")]
    assert "source: forge record of sourcefrog/cargo-mutants, marked at 27.1.0" in summaries[0]
    assert (
        "source: forge record of obi1kenobi/cargo-semver-checks, marked at 0.52.0" in summaries[2]
    )


def test_uncovered_tool_reported_and_no_covered_pins_fails(tmp_path, tool_digests, capsys):
    """Report uncovered tools on stderr untouched, and fail when no covered pin exists."""
    only_uncovered = f"CUSTOM_TOOL_VERSION=1.2.3\nCUSTOM_TOOL_SHA256={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": only_uncovered})
    with pytest.raises(tool_digests.DigestError, match="no covered tool pins"):
        tool_digests.run(tmp_path, opener=FakeOpener())
    err = capsys.readouterr().err
    assert "tool-versions.env:1: CUSTOM_TOOL: not covered, left unchanged" in err
    assert (tmp_path / "tool-versions.env").read_text(encoding="utf-8") == only_uncovered

    table: dict[str, object] = {}
    digest = add_checksum_fixture(
        table,
        "gitleaks/gitleaks",
        "v8.30.1",
        "gitleaks_8.30.1_checksums.txt",
        "gitleaks_8.30.1_linux_x64.tar.gz",
        b"gitleaks",
    )
    both = only_uncovered + f"\nGITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    (tmp_path / "tool-versions.env").write_text(both, encoding="utf-8")
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    result = (tmp_path / "tool-versions.env").read_text(encoding="utf-8")
    assert result.startswith(only_uncovered) and f"GITLEAKS_SHA256={digest}" in result


def gitleaks_repo(root: Path, text: str) -> tuple[dict[str, object], str]:
    """Write one declared file and return the table and digest of its gitleaks archive."""
    table: dict[str, object] = {}
    digest = add_checksum_fixture(
        table,
        "gitleaks/gitleaks",
        "v8.30.1",
        "gitleaks_8.30.1_checksums.txt",
        "gitleaks_8.30.1_linux_x64.tar.gz",
        b"gitleaks",
    )
    write_repo(root, ["tool-versions.env"], {"tool-versions.env": text})
    return table, digest


def failure_line(tool_digests, monkeypatch, capsys, root: Path, table: dict[str, object]) -> str:
    """Run the command line on one repository and return its only message."""
    monkeypatch.setattr(tool_digests, "build_opener", lambda: FakeOpener(table))
    assert tool_digests.main(["--root", str(root)]) == 2
    return capsys.readouterr().err.strip()


def test_a_declared_file_with_too_many_lines_is_named(tmp_path, tool_digests, monkeypatch, capsys):
    """Name the file whose length stops the run, not only the limit."""
    text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    write_repo(tmp_path, ["big.env", "tool-versions.env"], {"big.env": "\n" * 100_001})
    message = failure_line(tool_digests, monkeypatch, capsys, tmp_path, table)
    assert message == "tool-digests: big.env: file exceeds 100000 lines"
    assert (tmp_path / "tool-versions.env").read_text() == text


@pytest.mark.parametrize("last", ["\n", ""], ids=["ended", "open"])
def test_a_text_of_exactly_the_line_limit_is_read(tool_digests, monkeypatch, last):
    """A text at the limit passes and one line more fails, with or without the last line end."""
    monkeypatch.setattr(tool_digests, "MAX_FILE_LINES", 3)
    monkeypatch.setattr(tool_digests, "MAX_CHECKSUM_LINES", 3)
    entry = f"{ZEROS}  a.tar.gz"

    def checksum(text: str) -> str:
        return tool_digests.parse_checksum_text(
            text, "a.tar.gz", per_asset=False, checksum_name="sums", where="w"
        )

    assert len(tool_digests.split_lines("x\nx\nx" + last)) == 3
    assert checksum(f"x\nx\n{entry}" + last) == ZEROS
    monkeypatch.setattr(tool_digests, "MAX_FILE_LINES", 2)
    with pytest.raises(tool_digests.DigestError, match="file exceeds 2 lines"):
        tool_digests.split_lines("x\nx\nx" + last)
    monkeypatch.setattr(tool_digests, "MAX_FILE_LINES", 9)
    monkeypatch.setattr(tool_digests, "MAX_CHECKSUM_LINES", 2)
    with pytest.raises(tool_digests.DigestError, match="sums exceeds 2 lines"):
        checksum(f"x\nx\n{entry}" + last)


def test_a_declared_file_that_cannot_be_looked_up_is_named(tmp_path, tool_digests, monkeypatch):
    """A failure while looking for a declared file carries the name of that file."""
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": "A=1\n"})

    def refuse(self, **_kwargs):
        raise PermissionError("no access")

    monkeypatch.setattr(tool_digests, "load_declared_paths", lambda _root: {"tool-versions.env"})
    monkeypatch.setattr(tool_digests.Path, "exists", refuse)
    with pytest.raises(tool_digests.DigestError, match=r"^tool-versions\.env: no access"):
        tool_digests.run(tmp_path)


def test_a_checksum_file_with_too_many_lines_names_the_pin(
    tmp_path, tool_digests, monkeypatch, capsys
):
    """Name the pin and the checksum file when that file is all line ends."""
    table, _ = gitleaks_repo(tmp_path, f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n")
    url = next(entry for entry in table if entry.endswith("_checksums.txt"))
    table[url] = b"\n" * 200_000
    message = failure_line(tool_digests, monkeypatch, capsys, tmp_path, table)
    assert message == (
        "tool-digests: tool-versions.env:2: GITLEAKS: "
        "gitleaks_8.30.1_checksums.txt exceeds 10000 lines"
    )


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(13, "Permission denied", "gh"),
        OSError(8, "Exec format error", "gh"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        subprocess.SubprocessError("lost child"),
    ],
    ids=["not-executable", "bad-format", "not-utf-8", "subprocess"],
)
def test_a_verifier_that_cannot_run_names_the_pin(
    tmp_path, tool_digests, monkeypatch, capsys, error
):
    """Name the pin when gh cannot start or answers with bytes that are no text."""

    def broken_run(argv, **kwargs):
        """Fail the way the platform does."""
        raise error

    monkeypatch.setattr(tool_digests.subprocess, "run", broken_run)
    text = f"ZIZMOR_VERSION=1.33.1\nZIZMOR_SHA256={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": text})
    message = failure_line(
        tool_digests, monkeypatch, capsys, tmp_path, _zizmor_table(b"zizmor-archive")
    )
    assert message == f"tool-digests: tool-versions.env:2: ZIZMOR: {error}"


def test_a_release_record_nested_too_deep_names_the_pin(
    tmp_path, tool_digests, monkeypatch, capsys
):
    """Name the pin when the decoder runs out of depth on the forge answer."""

    def too_deep(raw):
        """Fail as the decoder does on deep nesting, whatever its limit is."""
        raise RecursionError("nested too deep")

    monkeypatch.setattr(tool_digests.json, "loads", too_deep)
    text = f"ZIZMOR_VERSION=1.33.1\nZIZMOR_SHA256={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": text})
    message = failure_line(
        tool_digests, monkeypatch, capsys, tmp_path, _zizmor_table(b"zizmor-archive")
    )
    assert message == "tool-digests: tool-versions.env:2: ZIZMOR: nested too deep"


def test_a_file_that_cannot_be_written_is_named(tmp_path, tool_digests, monkeypatch, capsys):
    """Name the declared file when the write fails."""

    def full_disk(path, data):
        """Fail without naming any path."""
        raise OSError("no space left")

    text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    monkeypatch.setattr(tool_digests, "atomic_write", full_disk)
    message = failure_line(tool_digests, monkeypatch, capsys, tmp_path, table)
    assert message == "tool-digests: tool-versions.env: no space left"


@pytest.mark.parametrize("name", ["GITLEAKS_SHA256_", "GITLEAKS__SHA256"])
def test_a_name_with_an_empty_platform_is_refused(tmp_path, tool_digests, name):
    """Refuse the two names that look like a platform form and hold no platform."""
    text = f"GITLEAKS_VERSION=8.30.1\n{name}={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    with pytest.raises(tool_digests.DigestError, match=rf"env:2: GITLEAKS: empty .* {name}$"):
        tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert (tmp_path / "tool-versions.env").read_text() == text


@pytest.mark.parametrize("quote", ["", '"', "'"])
def test_a_dollar_sign_in_a_comment_does_not_hide_a_pin(tmp_path, tool_digests, quote):
    """Correct a pin whose comment holds a dollar sign: only the value can be a forward."""
    text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={quote}{ZEROS}{quote} # from $URL\n"
    table, digest = gitleaks_repo(tmp_path, text)
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert (tmp_path / "tool-versions.env").read_text() == text.replace(ZEROS, digest)


def test_a_tool_that_shares_a_covered_prefix_is_reported(tmp_path, tool_digests, capsys):
    """Leave TRIVY_ACTION alone and say so: it is another tool than TRIVY."""
    other = f"TRIVY_ACTION_VERSION=1.2.3\nTRIVY_ACTION_SHA256={ZEROS}\n"
    text = f"{other}GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, digest = gitleaks_repo(tmp_path, text)
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    result = (tmp_path / "tool-versions.env").read_text()
    assert result == f"{other}GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={digest}\n"
    err = capsys.readouterr().err
    assert "tool-versions.env:1: TRIVY_ACTION: not covered" in err
    assert "digest form not read" not in err


@pytest.mark.parametrize(
    "line",
    [
        "TRIVY_CHECKSUM={}",
        "export TRIVY_SHA256={}",
        "TRIVY: {}",
        "trivy-sha256: {}",
        "INPUT_TRIVY_SHA256: {}",
        "SHA256_TRIVY: {}",
        "- [TRIVY, 0.77.0, {}]",
        "# TRIVY_SHA256: {}",
        "TRIVY_VERSION=0.77.0 # {}",
        "trivySha256: {}",
        "TRIVYSHA256={}",
        "mytrivy: {}",
    ],
)
def test_a_digest_in_an_unread_form_is_reported(tmp_path, tool_digests, capsys, line):
    """Name the line of a covered tool whose digest this generator cannot correct."""
    unread = f"TRIVY_VERSION=0.77.0\n{line.format(ZEROS)}\n"
    text = f"{unread}GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert (tmp_path / "tool-versions.env").read_text().startswith(unread)
    err = capsys.readouterr().err
    assert err.count("tool-versions.env:2: TRIVY: digest form not read, left unchanged") == 1
    assert "GITLEAKS: digest form" not in err


@pytest.mark.parametrize("name", ["GITLEA\u212aS", "TR\u0130VY"])
def test_a_look_alike_letter_is_no_covered_name(tmp_path, tool_digests, capsys, name):
    """Compare names in ASCII only: folding other letters matched names the table lacks."""
    text = f"# {name} {ZEROS}\nGITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, digest = gitleaks_repo(tmp_path, text)
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert (tmp_path / "tool-versions.env").read_text() == text.replace(
        f"SHA256={ZEROS}", f"SHA256={digest}"
    )
    assert "digest form not read" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "error", [KeyError("X"), TypeError("X"), AssertionError("X"), EOFError("X")]
)
def test_any_failure_type_names_its_place(tool_digests, error):
    """Give each exception type the location; no list of types decides."""
    named = rf"^a:1: T: {type(error).__name__}: "
    with pytest.raises(tool_digests.DigestError, match=named), tool_digests._located("a:1: T"):
        raise error


def test_main_reports_any_failure_type(monkeypatch, tool_digests, capsys, tmp_path):
    """End with exit code 2 and one line, not with a traceback."""

    def fail(root):
        raise KeyError("X")

    monkeypatch.setattr(tool_digests, "run", fail)
    assert tool_digests.main(["--root", str(tmp_path)]) == 2
    assert capsys.readouterr().err == "tool-digests: KeyError: 'X'\n"


@pytest.mark.parametrize("name", ["cargo-deny", "cargoDenySha256", "CARGODENY", "x_cargo_deny"])
def test_a_longer_covered_name_is_reported_in_table_form(tmp_path, tool_digests, capsys, name):
    """Name a tool with an underscore as the table does, however a line joins its words."""
    text = f"{name}: {ZEROS}\nGITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert "tool-versions.env:1: CARGO_DENY: digest form not read" in capsys.readouterr().err


def test_a_body_read_returns_after_one_receive(tool_digests):
    """Do not wait for a full chunk, so the deadline is checked while a server trickles bytes."""
    left, right = socket.socketpair()
    with left, right:
        right.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\nx")
        left.settimeout(5)
        response = http.client.HTTPResponse(left)
        response.begin()
        assert tool_digests._read_chunk(response, "https://example.invalid", "a:1: T") == b"x"
        response.close()


@pytest.mark.parametrize(
    "name",
    [
        "checksum.txt",
        "tool.sha256.sum",
        "SHA256SUMS",
        "a.tar.gz.sha256",
        "x.sha256.txt",
        "x.sha256.asc",
        "SHA-512.txt",
        "SHASUMS",
    ],
)
def test_other_checksum_asset_names_end_a_mark(tool_digests, name):
    """Recognise the usual names of a checksum file, and not an archive."""
    assert tool_digests._is_checksum_asset_name(name)
    assert not tool_digests._is_checksum_asset_name("cargo-mutants-x86_64-unknown-linux-gnu.tar.gz")


@pytest.mark.parametrize(
    ("digest_name", "reason"),
    [
        ("TRIVY_SHA256", "has no TRIVY_VERSION line directly before it"),
        ("TRIVY_SHA256_SOLARIS", "TRIVY_SHA256_SOLARIS has no TRIVY_VERSION line"),
    ],
)
def test_a_covered_digest_after_a_longer_tool_name_still_fails(
    tmp_path, tool_digests, digest_name, reason
):
    """Refuse an orphan TRIVY digest behind TRIVY_ACTION, and write nothing."""
    text = (
        f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
        f"TRIVY_VERSION=0.77.0\nTRIVY_ACTION_VERSION=1.2.3\n{digest_name}={ZEROS}\n"
    )
    table, _ = gitleaks_repo(tmp_path, text)
    with pytest.raises(tool_digests.DigestError, match=reason):
        tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert (tmp_path / "tool-versions.env").read_text() == text


@pytest.mark.parametrize("location", ["https://[bad", "https://example.invalid:port/x"])
def test_a_malformed_redirect_names_the_pin(tmp_path, tool_digests, location):
    """Keep file, line and tool in the message when a server sends a broken address."""
    text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    url = next(key for key in table if key.endswith("checksums.txt"))
    table[url] = http_error(url, 302, {"Location": location})
    broken = "https://example.invalid:port/x"
    table[broken] = ValueError("nonnumeric port")
    with pytest.raises(
        tool_digests.DigestError, match=r"tool-versions\.env:2: GITLEAKS: .*malformed URL"
    ):
        tool_digests.run(tmp_path, opener=FakeOpener(table))


def test_a_declared_file_that_does_not_exist_is_reported(tmp_path, tool_digests, capsys):
    """Say which declared file is missing, and still correct the others."""
    text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    table, _ = gitleaks_repo(tmp_path, text)
    (tmp_path / DECLARED).write_text("gone.env\ntool-versions.env\n", encoding="utf-8")
    tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert "gone.env: declared file does not exist" in capsys.readouterr().err


def test_case_a_missing_checksum_file_never_queries_api(tmp_path, tool_digests):
    """Fail when an unmarked tool's checksum file is missing and send zero API requests."""
    api_url = "https://api.github.com/repos/gitleaks/gitleaks/releases/tags/v8.30.1"
    opener = FakeOpener(
        {
            api_url: json.dumps(
                {
                    "assets": [
                        {
                            "name": "gitleaks_8.30.1_linux_x64.tar.gz",
                            "digest": f"sha256:{'a' * 64}",
                        }
                    ]
                }
            ).encode()
        }
    )
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"},
    )
    with pytest.raises(
        tool_digests.DigestError, match=r"tool-versions\.env:2: GITLEAKS:.*HTTP 404"
    ):
        tool_digests.run(tmp_path, opener=opener)
    assert len(opener.requests) == 1
    assert all("api.github.com" not in req.url for req in opener.requests)


@pytest.mark.parametrize(
    ("checksum_body", "expected_reason"),
    [
        (f"{'a' * 64}  other_asset.tar.gz\n", "missing entry"),
        (
            (
                f"{'a' * 64}  gitleaks_8.30.1_linux_x64.tar.gz\n"
                f"{'a' * 64}  gitleaks_8.30.1_linux_x64.tar.gz\n"
            ),
            "duplicate entry",
        ),
        (f"{'z' * 64}  gitleaks_8.30.1_linux_x64.tar.gz\n", "non-hex digest"),
        (f"{'b' * 64}  gitleaks_8.30.1_linux_x64.tar.gz\n", "checksum mismatch"),
    ],
    ids=["missing-entry", "duplicate-entry", "non-hex", "checksum-mismatch"],
)
def test_case_a_checksum_file_failures(tmp_path, tool_digests, checksum_body, expected_reason):
    """Reject missing, duplicate, non-hex and mismatched checksum entries with file/line/tool."""
    base = "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1"
    opener = FakeOpener(
        {
            f"{base}/gitleaks_8.30.1_checksums.txt": checksum_body.encode(),
            f"{base}/gitleaks_8.30.1_linux_x64.tar.gz": b"actual-bytes",
        }
    )
    content = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": content})
    with pytest.raises(tool_digests.DigestError) as exc_info:
        tool_digests.run(tmp_path, opener=opener)
    msg = str(exc_info.value)
    assert "tool-versions.env:2: GITLEAKS:" in msg and expected_reason in msg
    assert (tmp_path / "tool-versions.env").read_text(encoding="utf-8") == content


@pytest.mark.parametrize(
    ("sha_body", "expected_reason"),
    [
        ("\n", "missing entry"),
        (f"{'a' * 64}\n{'a' * 64}\n", "duplicate entries"),
        ("not-hex\n", "non-hex digest"),
    ],
    ids=["per-asset-empty", "per-asset-duplicate", "per-asset-non-hex"],
)
def test_case_a_per_asset_checksum_failures(tmp_path, tool_digests, sha_body, expected_reason):
    """Reject empty, duplicate, and non-hex per-asset .sha256 files."""
    base = "https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.3"
    asset = "cargo-deny-0.22.3-x86_64-unknown-linux-musl.tar.gz"
    opener = FakeOpener({f"{base}/{asset}.sha256": sha_body.encode(), f"{base}/{asset}": b"data"})
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"CARGO_DENY_VERSION=0.22.3\nCARGO_DENY_SHA256={ZEROS}\n"},
    )
    with pytest.raises(tool_digests.DigestError, match=expected_reason):
        tool_digests.run(tmp_path, opener=opener)


@pytest.mark.parametrize(
    ("asset_record", "expected_reason"),
    [
        ({"name": "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz"}, "lacks sha256 digest field"),
        (
            {"name": "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz", "digest": None},
            "lacks sha256 digest field",
        ),
        (
            {
                "name": "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz",
                "digest": f"sha256:{'f' * 64}",
            },
            "forge digest mismatch",
        ),
    ],
    ids=["absent-digest", "null-digest", "wrong-forge-record"],
)
def test_case_b_marked_forge_record_failures(tmp_path, tool_digests, asset_record, expected_reason):
    """Refuse marked tools when the forge digest field is absent or disagrees with the archive."""
    api = "https://api.github.com/repos/sourcefrog/cargo-mutants/releases/tags/v27.1.0"
    dl = (
        "https://github.com/sourcefrog/cargo-mutants/releases/download/v27.1.0/"
        "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz"
    )
    opener = FakeOpener({api: json.dumps({"assets": [asset_record]}).encode(), dl: b"archive"})
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"CARGO_MUTANTS_VERSION=27.1.0\nCARGO_MUTANTS_SHA256={ZEROS}\n"},
    )
    with pytest.raises(tool_digests.DigestError) as exc_info:
        tool_digests.run(tmp_path, opener=opener)
    assert "tool-versions.env:2: CARGO_MUTANTS:" in str(exc_info.value)
    assert expected_reason in str(exc_info.value)


@pytest.mark.parametrize(
    ("tool_line", "api_url", "extra_asset"),
    [
        (
            f"CARGO_MUTANTS_VERSION=27.1.0\nCARGO_MUTANTS_SHA256={ZEROS}\n",
            "https://api.github.com/repos/sourcefrog/cargo-mutants/releases/tags/v27.1.0",
            "cargo-mutants.tar.gz.sha256",
        ),
        (
            f"CARGO_SEMVER_CHECKS_VERSION=0.52.0\nCARGO_SEMVER_CHECKS_SHA256_LINUX_MUSL={ZEROS}\n",
            "https://api.github.com/repos/obi1kenobi/cargo-semver-checks/releases/tags/v0.52.0",
            "CHECKSUMS.txt",
        ),
        (
            f"ZIZMOR_VERSION=1.33.1\nZIZMOR_SHA256={ZEROS}\n",
            "https://api.github.com/repos/zizmorcore/zizmor/releases/tags/v1.33.1",
            "zizmor_SHA256SUMS",
        ),
        (
            f"ZIZMOR_VERSION=1.33.1\nZIZMOR_SHA256={ZEROS}\n",
            "https://api.github.com/repos/zizmorcore/zizmor/releases/tags/v1.33.1",
            "zizmor.sha256sum",
        ),
    ],
    ids=["sha256-ext", "checksums-word", "zizmor-sha256sums", "zizmor-sha256sum-ext"],
)
def test_case_c_marked_tool_now_ships_checksum_file(
    tmp_path, tool_digests, tool_line, api_url, extra_asset
):
    """Fail when a marked tool's release now publishes a checksum file, including ZIZMOR."""
    assets = [
        {"name": "cargo-mutants-x86_64-unknown-linux-gnu.tar.gz", "digest": f"sha256:{'a' * 64}"},
        {
            "name": "cargo-semver-checks-x86_64-unknown-linux-musl.tar.gz",
            "digest": f"sha256:{'a' * 64}",
        },
        {"name": "zizmor-x86_64-unknown-linux-gnu.tar.gz", "digest": f"sha256:{'a' * 64}"},
        {"name": extra_asset},
    ]
    opener = FakeOpener({api_url: json.dumps({"assets": assets}).encode()})
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": tool_line})
    with pytest.raises(tool_digests.DigestError, match="lost its reason"):
        tool_digests.run(tmp_path, opener=opener)


def _zizmor_table(archive: bytes) -> dict[str, object]:
    """Build ZIZMOR release table with a bogus forge digest to prove provenance is required."""
    api = "https://api.github.com/repos/zizmorcore/zizmor/releases/tags/v1.33.1"
    dl = (
        "https://github.com/zizmorcore/zizmor/releases/download/v1.33.1/"
        "zizmor-x86_64-unknown-linux-gnu.tar.gz"
    )
    asset_entry = {"name": "zizmor-x86_64-unknown-linux-gnu.tar.gz", "digest": f"sha256:{'f' * 64}"}
    return {api: json.dumps({"assets": [asset_entry]}).encode(), dl: archive}


def test_case_d_zizmor_subprocess_attestation_passes(tmp_path, tool_digests, monkeypatch):
    """Verify ZIZMOR invokes gh bound to refs/tags/<tag> with GH_TOKEN only in child env."""
    archive = b"zizmor-linux-archive"
    actual_digest = sha256_hex(archive)
    token_val = secrets.token_hex(8)
    monkeypatch.setenv("TOOL_DIGESTS_TOKEN", token_val)
    recorded_calls: list[tuple[list[str], dict[str, str], float]] = []

    def ok_run(argv, **kwargs):
        """Capture subprocess arguments for gh attestation verify."""
        assert Path(argv[3]).read_bytes() == archive
        recorded_calls.append((list(argv), dict(kwargs["env"]), kwargs["timeout"]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(tool_digests.subprocess, "run", ok_run)
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"ZIZMOR_VERSION=1.33.1\nZIZMOR_SHA256={ZEROS}\n"},
    )
    tool_digests.run(tmp_path, opener=FakeOpener(_zizmor_table(archive)))
    assert len(recorded_calls) == 1
    argv, child_env, timeout = recorded_calls[0]
    assert argv[:3] == ["gh", "attestation", "verify"]
    assert argv[4:] == ["--repo", "zizmorcore/zizmor", "--source-ref", "refs/tags/v1.33.1"]
    assert child_env.get("GH_TOKEN") == token_val and "TOOL_DIGESTS_TOKEN" not in child_env
    assert timeout > 0
    assert f"ZIZMOR_SHA256={actual_digest}" in (tmp_path / "tool-versions.env").read_text()


@pytest.mark.parametrize(
    ("effect", "expected_reason"),
    [
        ("failed", "verification failed"),
        ("missing", "gh CLI not found"),
        ("timeout", "timed out"),
    ],
)
def test_case_d_zizmor_attestation_failures(
    tmp_path, tool_digests, monkeypatch, effect, expected_reason
):
    """Refuse ZIZMOR when gh attestation verify fails, is missing, or exceeds its deadline."""

    def fake_run(argv, **kwargs):
        """Simulate missing gh, timed-out gh, or non-zero verification exit."""
        if effect == "missing":
            raise FileNotFoundError("gh")
        if effect == "timeout":
            raise subprocess.TimeoutExpired(argv, 5.0)
        return subprocess.CompletedProcess(argv, 1, "", "verification failed\n")

    monkeypatch.setattr(tool_digests.subprocess, "run", fake_run)
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"ZIZMOR_VERSION=1.33.1\nZIZMOR_SHA256={ZEROS}\n"},
    )
    with pytest.raises(tool_digests.DigestError, match=expected_reason):
        tool_digests.run(tmp_path, opener=FakeOpener(_zizmor_table(b"zizmor-archive")))


@pytest.mark.parametrize(
    ("pin_text", "match_pattern"),
    [
        (f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256_SOLARIS={ZEROS}\n", "unknown platform token"),
        (f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_FREEBSD_SHA256={ZEROS}\n", "unknown platform token"),
        (f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256_X64={ZEROS}\n", "unknown platform token"),
        (
            f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_LINUX_386_SHA256={ZEROS}\n",
            "unknown platform token",
        ),
        (
            f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_LINUX__X64_SHA256={ZEROS}\n",
            "empty platform token",
        ),
        (
            f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_LINUX_X64_ARM64_SHA256={ZEROS}\n",
            "duplicate architecture",
        ),
        (
            f"CARGO_DENY_VERSION=0.22.3\nCARGO_DENY_LINUX_GNU_MUSL_SHA256={ZEROS}\n",
            "duplicate libc",
        ),
        (
            f"TRIVY_VERSION=0.77.0\nTRIVY_WINDOWS_ARM64_SHA256={ZEROS}\n",
            "no TRIVY asset for platform windows/arm64",
        ),
        (
            f"CARGO_DENY_VERSION=0.22.3\nCARGO_DENY_LINUX_GNU_SHA256={ZEROS}\n",
            "no CARGO_DENY asset for platform linux/x64/gnu",
        ),
        (f"GITLEAKS_SHA256={ZEROS}\n", "no GITLEAKS_VERSION line directly before it"),
        (
            f"GITLEAKS_VERSION=8.30.1\n\nGITLEAKS_SHA256={ZEROS}\n",
            "no GITLEAKS_VERSION line directly before it",
        ),
        (
            f"TRIVY_VERSION=0.77.0\nGITLEAKS_SHA256={ZEROS}\n",
            "no GITLEAKS_VERSION line directly before it",
        ),
        (
            (
                f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
                f"GITLEAKS_VERSION=8.30.0\nGITLEAKS_DARWIN_SHA256={ZEROS}\n"
            ),
            "conflicts with 8.30.1",
        ),
        ("GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256=short\n", "invalid 64-hex digest"),
    ],
    ids=[
        "unknown-os-after",
        "unknown-os-before",
        "missing-os-prefix",
        "unknown-arch",
        "empty-token",
        "duplicate-arch",
        "duplicate-libc",
        "unavailable-trivy-win-arm64",
        "unavailable-cargo-deny-gnu",
        "orphan-digest",
        "blank-line-breaks-pin",
        "mismatched-tool-version",
        "conflicting-versions-in-file",
        "malformed-digest-length",
    ],
)
def test_pin_grammar_and_platform_failures(tmp_path, tool_digests, pin_text, match_pattern):
    """Reject malformed pin blocks, unknown platform tokens, and conflicting versions in a file."""
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": pin_text})
    with pytest.raises(tool_digests.DigestError, match=match_pattern):
        tool_digests.run(tmp_path, opener=FakeOpener())


@pytest.mark.parametrize(
    ("var_name", "expected_gnu", "expected_musl"),
    [
        (
            "CARGO_SEMVER_CHECKS_SHA256",
            "CARGO_SEMVER_CHECKS_SHA256_LINUX_GNU",
            "CARGO_SEMVER_CHECKS_SHA256_LINUX_MUSL",
        ),
        (
            "CARGO_SEMVER_CHECKS_SHA256_LINUX_ARM64",
            "CARGO_SEMVER_CHECKS_SHA256_LINUX_ARM64_GNU",
            "CARGO_SEMVER_CHECKS_SHA256_LINUX_ARM64_MUSL",
        ),
        (
            "CARGO_SEMVER_CHECKS_LINUX_X86_64_SHA256",
            "CARGO_SEMVER_CHECKS_LINUX_X86_64_GNU_SHA256",
            "CARGO_SEMVER_CHECKS_LINUX_X86_64_MUSL_SHA256",
        ),
    ],
)
def test_missing_libc_names_both_possible_names(
    tmp_path, tool_digests, var_name, expected_gnu, expected_musl
):
    """Refuse ambiguous gnu/musl pins and name both explicit digest variable names."""
    content = f"CARGO_SEMVER_CHECKS_VERSION=0.52.0\n{var_name}={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": content})
    with pytest.raises(tool_digests.DigestError) as exc_info:
        tool_digests.run(tmp_path, opener=FakeOpener())
    msg = str(exc_info.value)
    assert expected_gnu in msg and expected_musl in msg


def test_redirects_https_enforcement_and_token_scoping(tmp_path, tool_digests):
    """Send token only to api.github.com on hop 0, follow https redirects, refuse http redirects."""
    payload = b"semver-archive"
    digest = sha256_hex(payload)
    api = "https://api.github.com/repos/obi1kenobi/cargo-semver-checks/releases/tags/v0.52.0"
    api_moved = "https://api.github.com/releases/12345"
    dl = (
        "https://github.com/obi1kenobi/cargo-semver-checks/releases/download/v0.52.0/"
        "cargo-semver-checks-x86_64-unknown-linux-musl.tar.gz"
    )
    cdn = "https://objects.githubusercontent.com/github-production-release-asset/semver.tar.gz"
    release_json = json.dumps(
        {
            "assets": [
                {
                    "name": "cargo-semver-checks-x86_64-unknown-linux-musl.tar.gz",
                    "digest": f"sha256:{digest}",
                }
            ]
        }
    ).encode()
    opener = FakeOpener(
        {
            api: http_error(api, 302, {"Location": api_moved}),
            api_moved: release_json,
            dl: FakeResponse(b"", status=302, headers={"Location": cdn}),
            cdn: payload,
        }
    )
    pin_text = (
        f"CARGO_SEMVER_CHECKS_VERSION=0.52.0\nCARGO_SEMVER_CHECKS_SHA256_LINUX_MUSL={ZEROS}\n"
    )
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": pin_text})
    token_val = secrets.token_hex(8)
    tool_digests.run(tmp_path, opener=opener, token=token_val)

    by_url = {req.url: req.headers for req in opener.requests}
    assert by_url[api].get("authorization") == f"Bearer {token_val}"
    assert "authorization" not in by_url[api_moved]
    assert "authorization" not in by_url[dl]
    assert "authorization" not in by_url[cdn]

    bad_opener = FakeOpener(
        {
            api: release_json,
            dl: http_error(dl, 302, {"Location": "http://objects.githubusercontent.com/plain"}),
        }
    )
    (tmp_path / "tool-versions.env").write_text(pin_text, encoding="utf-8")
    with pytest.raises(tool_digests.DigestError, match="non-https redirect"):
        tool_digests.run(tmp_path, opener=bad_opener, token=token_val)
    assert all(req.url.startswith("https://") for req in bad_opener.requests)


@pytest.mark.parametrize("url", ["http://api.github.com/repos/x/y", "file:///etc/passwd"])
def test_a_first_url_without_https_is_refused(tool_digests, url):
    """The first request follows the same rule as a redirect: no token leaves without TLS."""
    ctx = types.SimpleNamespace(token=secrets.token_hex(8))
    with pytest.raises(tool_digests.DigestError, match="refused non-https URL"):
        tool_digests._request_for_hop(ctx, url, "*/*", 0, "tool-versions.env:1: TRIVY")


def test_oversize_limits_checked_while_reading(tmp_path, tool_digests, monkeypatch):
    """Enforce checksum, API, and streamed archive byte caps while reading."""
    monkeypatch.setattr(tool_digests, "MAX_CHECKSUM_BYTES", 32)
    monkeypatch.setattr(tool_digests, "MAX_API_BYTES", 32)
    monkeypatch.setattr(tool_digests, "MAX_ASSET_BYTES", 32)

    gl_base = "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1"
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"},
    )
    csum_opener = FakeOpener({f"{gl_base}/gitleaks_8.30.1_checksums.txt": b"x" * 33})
    with pytest.raises(tool_digests.DigestError, match="exceeds size limit of 32 bytes"):
        tool_digests.run(tmp_path, opener=csum_opener)
    assert len(csum_opener.requests) == 1

    monkeypatch.setattr(tool_digests, "MAX_CHECKSUM_BYTES", 1024)
    big_asset = b"x" * 33
    asset_opener = FakeOpener(
        {
            f"{gl_base}/gitleaks_8.30.1_checksums.txt": (
                f"{sha256_hex(big_asset)}  gitleaks_8.30.1_linux_x64.tar.gz\n".encode()
            ),
            f"{gl_base}/gitleaks_8.30.1_linux_x64.tar.gz": big_asset,
        }
    )
    with pytest.raises(tool_digests.DigestError, match="exceeds size limit of 32 bytes"):
        tool_digests.run(tmp_path, opener=asset_opener)

    api = "https://api.github.com/repos/sourcefrog/cargo-mutants/releases/tags/v27.1.0"
    write_repo(
        tmp_path,
        ["tool-versions.env"],
        {"tool-versions.env": f"CARGO_MUTANTS_VERSION=27.1.0\nCARGO_MUTANTS_SHA256={ZEROS}\n"},
    )
    api_opener = FakeOpener({api: b"{" + b" " * 40 + b"}"})
    with pytest.raises(tool_digests.DigestError, match="exceeds size limit of 32 bytes"):
        tool_digests.run(tmp_path, opener=api_opener)


def test_retries_once_on_transient_errors_and_enforces_time_limit(tmp_path, tool_digests):
    """Retry once on 5xx, timeout or connection error, never on 4xx, and stop at run deadline."""
    payload = b"gitleaks-data"
    digest = sha256_hex(payload)
    base = "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1"
    csum_url = f"{base}/gitleaks_8.30.1_checksums.txt"
    asset_url = f"{base}/gitleaks_8.30.1_linux_x64.tar.gz"
    csum_bytes = f"{digest}  gitleaks_8.30.1_linux_x64.tar.gz\n".encode()

    opener = FakeOpener(
        {
            csum_url: [http_error(csum_url, 503), csum_bytes],
            asset_url: [
                FakeResponse(b"part", read_error=ConnectionResetError("reset")),
                payload,
            ],
        }
    )
    pin_text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    write_repo(tmp_path, ["tool-versions.env"], {"tool-versions.env": pin_text})
    tool_digests.run(tmp_path, opener=opener)
    assert len(opener.requests) == 4
    assert f"GITLEAKS_SHA256={digest}" in (tmp_path / "tool-versions.env").read_text()

    (tmp_path / "tool-versions.env").write_text(pin_text, encoding="utf-8")
    timeout_opener = FakeOpener({csum_url: [TimeoutError("slow"), TimeoutError("slow")]})
    with pytest.raises(tool_digests.DigestError, match="slow"):
        tool_digests.run(tmp_path, opener=timeout_opener)
    assert len(timeout_opener.requests) == 2

    ticks = iter([0.0, 5.0, 20.0])
    deadline_opener = FakeOpener({csum_url: csum_bytes, asset_url: payload})
    with pytest.raises(tool_digests.DigestError, match="time limit exceeded"):
        tool_digests.run(
            tmp_path,
            opener=deadline_opener,
            run_timeout=10.0,
            request_timeout=30.0,
            clock=lambda: next(ticks, 20.0),
        )
    assert deadline_opener.requests[0].timeout == 5.0


def test_nothing_written_when_second_pin_fails(tmp_path, tool_digests):
    """Leave all declared files unmodified on disk when a later pin fails verification."""
    table: dict[str, object] = {}
    add_checksum_fixture(
        table,
        "gitleaks/gitleaks",
        "v8.30.1",
        "gitleaks_8.30.1_checksums.txt",
        "gitleaks_8.30.1_linux_x64.tar.gz",
        b"gitleaks-ok",
    )
    first_content = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    second_content = f"TRIVY_VERSION=0.77.0\nTRIVY_SHA256={ZEROS}\n"
    write_repo(
        tmp_path,
        ["a.env", "b.env"],
        {"a.env": first_content, "b.env": second_content},
    )
    with pytest.raises(tool_digests.DigestError, match=r"b\.env:2: TRIVY:"):
        tool_digests.run(tmp_path, opener=FakeOpener(table))
    assert (tmp_path / "a.env").read_text(encoding="utf-8") == first_content
    assert (tmp_path / "b.env").read_text(encoding="utf-8") == second_content


def test_mask_guard_refuses_non_hex_mutation(tool_digests):
    """Refuse _apply_updates if a bad span ever touches characters outside a 64-hex token."""
    old_text = f"GITLEAKS_VERSION=8.30.1\nGITLEAKS_SHA256={ZEROS}\n"
    lines = tool_digests.split_lines(old_text)
    bad_pin = tool_digests.PinEntry(
        path="tool-versions.env",
        line=2,
        line_index=1,
        hex_start=0,
        hex_end=64,
        tool="GITLEAKS",
        version="8.30.1",
        var_name="GITLEAKS_SHA256",
        platform=tool_digests.Platform("linux", "x64"),
        asset_name="gitleaks_8.30.1_linux_x64.tar.gz",
        old_digest=ZEROS,
    )
    with pytest.raises(tool_digests.DigestError, match="non-digest bytes changed"):
        tool_digests._apply_updates(old_text, lines, [(bad_pin, "a" * 64)], "tool-versions.env")
