# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for tools/hub_presets.py: offline unit, boundary and planted-defect coverage."""

from __future__ import annotations

import copy
import email.message
import http.client
import io
import json
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path

import pytest
from conftest import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import hub_presets
from test_update_bot import disabled_package_rules

DEFAULT_JSON_TEXT = (ROOT / "default.json").read_text(encoding="utf-8")
ROOT_MOD = "github.com/golusoris/golusoris"
CORE_MOD = "github.com/golusoris/golusoris/core"

SAMPLE_MODULES_TOML = """\
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2

[[modules]]
name = "golusoris"
module = "github.com/golusoris/golusoris"
version = "v0.23.1"
includes = ["golusoris-core"]

[[modules]]
name = "golusoris-core"
module = "github.com/golusoris/golusoris/core"
version = "v0.14.1"
includes = []
"""


def _sum_record(module: str, version: str, mod_text: str) -> bytes:
    """Build a realistic multi-line sum.golang.org lookup record for mod_text."""
    mod_bytes = mod_text.encode("utf-8")
    digest = hub_presets.gomod_hash(mod_bytes)
    zip_digest = "h1:" + ("A" * 43) + "="
    body = (
        f"19283746\n"
        f"{module} {version} {zip_digest}\n"
        f"{module} {version}/go.mod {digest}\n\n"
        f"— sum.golang.org Az3gr...\n"
    )
    return body.encode("utf-8")


def _make_fetcher(records: dict[tuple[str, str], str]):
    """Build an in-memory fetch_url replacement serving go.mod and sumdb responses."""
    urls: dict[str, bytes] = {}
    for (module, version), mod_text in records.items():
        esc_mod = hub_presets.escape_go_path(module)
        esc_ver = hub_presets.escape_go_path(version)
        mod_url = f"https://proxy.golang.org/{esc_mod}/@v/{esc_ver}.mod"
        sum_url = f"https://sum.golang.org/lookup/{esc_mod}@{esc_ver}"
        urls[mod_url] = mod_text.encode("utf-8")
        urls[sum_url] = _sum_record(module, version, mod_text)

    def fake_fetch(url: str) -> bytes:
        """Return canned bytes for url or raise ReadError on unexpected URL."""
        if url not in urls:
            raise hub_presets.ReadError(f"unexpected URL {url}")
        return urls[url]

    return fake_fetch, urls


def _stage_repo(tmp_path: Path, modules_toml: str = SAMPLE_MODULES_TOML) -> Path:
    """Write default.json and hub/modules.toml into tmp_path."""
    (tmp_path / "default.json").write_text(DEFAULT_JSON_TEXT, encoding="utf-8")
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir(parents=True, exist_ok=True)
    (hub_dir / "modules.toml").write_text(modules_toml, encoding="utf-8")
    return tmp_path


def test_committed_hub_presets_pass_offline_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Committed hub/modules.toml and hub/*.json pass check --offline with no network."""

    def forbid_network(url: str) -> bytes:
        """Fail immediately if offline check attempts any network request."""
        raise AssertionError(f"unexpected network call: {url}")

    monkeypatch.setattr(hub_presets, "fetch_url", forbid_network)
    rc = hub_presets.main(["check", "--offline", "--root", str(ROOT)])
    assert rc == 0
    assert "PASS: 2 preset(s) in hub/ pass offline verification." in capsys.readouterr().out


FULL_GOMOD_SAMPLE = """\
// Leading file comment
module "github.com/golusoris/example"

go 1.24.2
toolchain go1.24.3
godebug randautoseed=0
tool golang.org/x/tools/cmd/stringer
ignore "./experimental//nested"
exclude example.com/bad v1.0.0
retract v0.1.0 // broken tag
retract [v0.2.0, v0.2.5] // range
replace example.com/replaced => example.com/fork v1.9.0
replace example.com/local v1.0.0 => ./local
require "example.com/single" v1.2.3 // kept: not indirect
require example.com/ind-single v0.3.0 // indirect

godebug (
    tlsrsakex=1
)
tool (
    example.com/tools/cmd/gen
)
ignore (
    vendor_tmp
    "quoted\\x2fpath"
)
exclude (
    example.com/bad-two v2.0.0+incompatible
)
retract (
    ["v0.3.0", "v0.3.1"]
    v0.4.0-rc.1
)
replace (
    example.com/up => ../sibling
    example.com/abs => /opt/mod
    example.com/ver v1.0.0 => example.com/ver-fork v1.0.1
)
require (
    // comment inside require block
    example.com/alpha v1.0.0
    example.com/replaced v1.1.0
    example.com/single v1.2.3
    example.com/ind-block v1.4.0 //\tindirect; transitive
)
"""


def test_parse_gomod_positive_all_directives_single_and_block() -> None:
    """All ten directives in line and block form leave the direct requirements unchanged."""
    reqs = hub_presets.parse_gomod(FULL_GOMOD_SAMPLE)
    assert reqs.direct == {
        "example.com/alpha": "v1.0.0",
        "example.com/replaced": "v1.1.0",
        "example.com/single": "v1.2.3",
    }


@pytest.mark.parametrize(
    ("comment", "indirect"),
    [
        ("// indirect", True),
        ("//indirect", True),
        ("// indirect; why", True),
        ("// indirect;", False),
        ("// indirect why", False),
        ("// not indirect", False),
        ("", False),
    ],
)
def test_indirect_marker_follows_the_rule_of_go(comment: str, indirect: bool) -> None:
    """A requirement counts as indirect only for the two comment forms Go accepts."""
    line = f"require example.com/a v1.0.0 {comment}"
    reqs = hub_presets.parse_gomod(f"module example.com/m\n{line}\n")
    assert reqs.every == {"example.com/a": "v1.0.0"}
    assert reqs.direct == ({} if indirect else {"example.com/a": "v1.0.0"})


def test_parse_gomod_boundary_empty_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero requirements pass; the cap on requirements passes, one more is refused."""
    minimal = "module example.com/empty\ngo 1.24\nrequire (\n)\n"
    assert hub_presets.parse_gomod(minimal) == hub_presets.Requirements({}, {})
    monkeypatch.setattr(hub_presets, "MAX_PACKAGES", 2)
    lines = [f"require example.com/m{index} v1.0.0" for index in range(3)]
    assert len(hub_presets.parse_gomod("\n".join(["module a.com/x", *lines[:2]])).every) == 2
    with pytest.raises(hub_presets.ReadError, match="at most 2"):
        hub_presets.parse_gomod("\n".join(["module a.com/x", *lines]))


@pytest.mark.parametrize(
    ("bad_gomod", "expected"),
    [
        ("go 1.24\n", "names no module"),
        ("", "names no module"),
        ("module a.com/x\nmodule a.com/y\n", "Go refuses this file"),
        ("module a.com/x\nunknown_dir foo\n", "unknown directive"),
        ("module a.com/x\nrequire (\n  b.com/y v1.0.0\n", "Go refuses this file"),
        ("module a.com/x\nrequire ( b.com/y v1.0.0 )\n", "Go refuses this file"),
        ("module a.com/x\nrequire b.com/y\n", "Go refuses this file"),
        ("module a.com/x\nrequire go v1.24.0\n", "invalid requirement"),
        ("module a.com/x\nrequire b.com/y v\u0661.0.0\n", "Go refuses this file"),
        (
            "module a.com/x\nrequire b.com/y v1.0.0\nrequire b.com/y v1.1.0\n",
            "conflicting requirements for b.com/y",
        ),
        ('module "a.com/unclosed\n', "Go refuses this file"),
        ('module "a.com/bad\\x-1"\n', "Go refuses this file"),
        ('module "a.com/bad\\u-001"\n', "Go refuses this file"),
    ],
)
def test_parse_gomod_negative_refuses_what_go_refuses(bad_gomod: str, expected: str) -> None:
    """A file Go refuses, or one without a clear answer, is a ReadError (exit 3)."""
    with pytest.raises(hub_presets.ReadError, match=expected):
        hub_presets.parse_gomod(bad_gomod)


def test_a_missing_or_hanging_go_is_not_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without Go, or when Go does not end in time, nothing was read."""

    def hang(argv: list[str], **options: object) -> None:
        """End like a command that ran into its time limit."""
        assert options["timeout"] == hub_presets.GO_TIMEOUT_SECONDS
        raise subprocess.TimeoutExpired(argv, 60)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", hang)
        with pytest.raises(hub_presets.ReadError, match="timed out"):
            hub_presets.parse_gomod("module a.com/x\n")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(hub_presets.ReadError, match="cannot run `go mod edit -json`"):
        hub_presets.parse_gomod("module a.com/x\n")


def _include_graph(edges: dict[str, dict[str, str]]) -> dict[str, hub_presets.ModulePin]:
    """Build pins named after the graph nodes, each at version v1.0.0."""
    return {
        name: hub_presets.ModulePin(name, f"ex.org/{name}", "v1.0.0", tuple(children))
        for name, children in edges.items()
    }


def _packages_of_a(
    edges: dict[str, dict[str, str]],
    direct: dict[str, str] | None = None,
    indirect: dict[str, str] | None = None,
) -> list[str]:
    """Resolve pin `a` of a graph whose modules each require one package of their own.

    An edge is an include and a direct requirement. `direct` and `indirect` add
    requirements of `a` that its pin does not include.
    """
    pins = _include_graph(edges)

    def get_mod(module: str, version: str) -> tuple[hub_presets.Requirements, str]:
        """Serve the requirements of one graph node; the package name holds the version."""
        name = module.removeprefix("ex.org/")
        reqs = {f"ex.org/{child}": wanted for child, wanted in edges[name].items()}
        reqs[f"ex.org/only-{name}-{version}"] = "v1.0.0"
        more = [direct or {}, indirect or {}] if name == "a" else [{}, {}]
        reqs.update({f"ex.org/{child}": wanted for child, wanted in more[0].items()})
        late = {f"ex.org/{child}": wanted for child, wanted in more[1].items()}
        return hub_presets.Requirements(reqs, {**reqs, **late}), "h1:x"

    _, packages = hub_presets._resolve_pin_packages(pins["a"], pins, frozenset(), get_mod)
    return [package for package in packages if "only-" in package]


def test_shared_includes_are_all_read() -> None:
    """A module reached on several ways does not push another one out of the preset."""
    one = "v1.0.0"
    edges = {
        "a": {"b": one, "c": one, "d": one},
        "b": {"c": one, "d": one},
        "c": {"d": one},
        "d": {"e": one},
        "e": {},
    }
    assert _packages_of_a(edges) == [f"ex.org/only-{name}-v1.0.0" for name in "abcde"]


def test_the_pinned_module_decides_the_version_of_an_include() -> None:
    """What the pinned go.mod names wins; if it names none, two versions are refused."""
    edges = {"a": {"b": "v1.0.0", "c": "v1.2.0"}, "b": {"c": "v1.1.0"}, "c": {}}
    assert "ex.org/only-c-v1.2.0" in _packages_of_a(edges)
    assert "ex.org/only-c-v1.1.0" not in _packages_of_a(edges)
    split = {
        "a": {"b": "v1.0.0", "c": "v1.0.0"},
        "b": {"d": "v1.0.0"},
        "c": {"d": "v1.1.0"},
        "d": {},
    }
    with pytest.raises(hub_presets.ReadError, match=r"required at v1\.0\.0 and at v1\.1\.0"):
        _packages_of_a(split)
    for listed in ({"direct": {"d": "v1.2.0"}}, {"indirect": {"d": "v1.2.0"}}):
        assert _packages_of_a(split, **listed) == [
            "ex.org/only-a-v1.0.0",
            "ex.org/only-b-v1.0.0",
            "ex.org/only-c-v1.0.0",
            "ex.org/only-d-v1.2.0",
        ]


def test_write_generates_expected_presets_and_excludes_own_orgs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Own-org modules are excluded; root includes core at the version root requires."""
    repo = _stage_repo(tmp_path)
    root_gomod = (
        f"module {ROOT_MOD}\n\n"
        "go 1.24.0\n"
        "toolchain go1.24.2\n"
        "replace golang.org/x/net => example.com/ignored-fork v0.9.0\n"
        "require (\n"
        f"\t{CORE_MOD} v0.13.0\n"
        "\tgithub.com/plurano/own-lib v0.2.0\n"
        "\tgithub.com/Lusoris/mixed-case v0.1.0\n"
        "\tgithub.com/golusoris-external/kept v1.0.0\n"
        "\tgolang.org/x/net v0.35.0\n"
        "\texample.com/indirect-dep v0.5.0 // indirect\n"
        ")\n"
    )
    core_013_gomod = (
        f"module {CORE_MOD}\n\ngo 1.24.0\n"
        "require (\n"
        "\texample.com/from-core-013 v1.0.0\n"
        "\tgithub.com/tekmora/own-core-dep v0.1.0\n"
        ")\n"
    )
    core_014_gomod = f"module {CORE_MOD}\n\ngo 1.24.0\nrequire example.com/from-core-014 v1.0.0\n"
    fetcher, _ = _make_fetcher(
        {
            (ROOT_MOD, "v0.23.1"): root_gomod,
            (CORE_MOD, "v0.13.0"): core_013_gomod,
            (CORE_MOD, "v0.14.1"): core_014_gomod,
        }
    )
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)

    assert hub_presets.main(["write", "--root", str(repo)]) == 0
    assert "PASS: wrote 2 preset(s)" in capsys.readouterr().out

    root_doc = json.loads((repo / "hub/golusoris.json").read_text(encoding="utf-8"))
    core_doc = json.loads((repo / "hub/golusoris-core.json").read_text(encoding="utf-8"))
    assert root_doc["vulnerabilityAlerts"] == {"enabled": True}
    assert root_doc["packageRules"][0]["matchManagers"] == ["gomod"]
    assert root_doc["packageRules"][0]["matchDatasources"] == ["go"]
    assert root_doc["packageRules"][0]["enabled"] is False
    assert root_doc["packageRules"][0]["matchPackageNames"] == [
        "example.com/from-core-013",
        "github.com/golusoris-external/kept",
        "golang.org/x/net",
    ]
    assert core_doc["packageRules"][0]["matchPackageNames"] == ["example.com/from-core-014"]
    assert hub_presets.main(["check", "--root", str(repo)]) == 0
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 0


def test_generated_rule_leaves_go_and_toolchain_untouched() -> None:
    """Generated preset disables carried Go modules without matching go or toolchain."""
    pin = hub_presets.ModulePin("golusoris-core", CORE_MOD, "v0.14.1", ())
    digest = hub_presets.gomod_hash(b"module example.com/x\n")
    preset = json.loads(
        hub_presets.render_preset(pin, digest, ["golang.org/x/net"]).decode("utf-8")
    )
    assert (
        len(disabled_package_rules(preset, "gomod", "go", "minor", "golang.org/x/net", "require"))
        == 1
    )
    assert disabled_package_rules(preset, "gomod", "golang-version", "minor", "go", "golang") == []
    assert (
        disabled_package_rules(preset, "gomod", "golang-version", "patch", "go", "toolchain") == []
    )


def test_uppercase_module_path_uses_go_proxy_bang_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uppercase ASCII letters in module paths are !-encoded in proxy and sumdb URLs."""
    toml = (
        '[[modules]]\nname = "burnt"\nmodule = "github.com/BurntSushi/toml"\n'
        'version = "v1.4.0"\nincludes = []\n'
    )
    repo = _stage_repo(tmp_path, toml)
    mod_text = "module github.com/BurntSushi/toml\n\ngo 1.22\nrequire golang.org/x/sys v0.20.0\n"
    fetcher, urls = _make_fetcher({("github.com/BurntSushi/toml", "v1.4.0"): mod_text})
    assert "https://proxy.golang.org/github.com/!burnt!sushi/toml/@v/v1.4.0.mod" in urls
    assert "https://sum.golang.org/lookup/github.com/!burnt!sushi/toml@v1.4.0" in urls
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)
    assert hub_presets.main(["write", "--root", str(repo)]) == 0


def test_hash_mismatch_and_missing_sum_line_exit_3_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Hash mismatch or missing go.mod sum line exits 3 and writes no preset file."""
    repo = _stage_repo(tmp_path)
    root_mod = f"module {ROOT_MOD}\nrequire {CORE_MOD} v0.14.1\n"
    core_mod = f"module {CORE_MOD}\nrequire golang.org/x/net v0.35.0\n"
    _, base_urls = _make_fetcher({(ROOT_MOD, "v0.23.1"): root_mod, (CORE_MOD, "v0.14.1"): core_mod})

    tampered = dict(base_urls)
    tampered[f"https://proxy.golang.org/{CORE_MOD}/@v/v0.14.1.mod"] = (core_mod + "\n").encode()
    monkeypatch.setattr(hub_presets, "fetch_url", lambda url: tampered[url])
    assert hub_presets.main(["write", "--root", str(repo)]) == 3
    assert "hash mismatch" in capsys.readouterr().err
    assert not (repo / "hub/golusoris.json").exists()
    assert not (repo / "hub/golusoris-core.json").exists()

    no_mod_sum = dict(base_urls)
    no_mod_sum[f"https://sum.golang.org/lookup/{CORE_MOD}@v0.14.1"] = (
        f"100\n{CORE_MOD} v0.14.1 h1:{'A' * 43}=\n".encode()
    )
    monkeypatch.setattr(hub_presets, "fetch_url", lambda url: no_mod_sum[url])
    assert hub_presets.main(["write", "--root", str(repo)]) == 3
    assert "missing sum line" in capsys.readouterr().err
    assert not (repo / "hub/golusoris.json").exists()


@pytest.mark.parametrize(
    "command,step",
    [
        (["write"], "generate_all"),
        (["check"], "generate_all"),
        (["check", "--offline"], "read_pins"),
    ],
    ids=["write", "check", "offline"],
)
def test_an_unexpected_exception_is_not_a_finding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    step: str,
) -> None:
    """Every command ends with exit 3 and names the exception, never with a traceback."""

    def broken(*_args: object, **_kwargs: object) -> None:
        """Fail in a way no part of the tool expects."""
        raise LookupError("planted")

    repo = _stage_repo(tmp_path)
    monkeypatch.setattr(hub_presets, step, broken)
    assert hub_presets.main([*command, "--root", str(repo)]) == 3
    assert "ERROR: LookupError: planted" in capsys.readouterr().err


def test_nothing_overwritten_when_second_module_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Existing preset bytes remain untouched when a later module fails during write."""
    repo = _stage_repo(tmp_path)
    sentinel = b'{"sentinel": true}\n'
    (repo / "hub/golusoris.json").write_bytes(sentinel)
    root_mod = f"module {ROOT_MOD}\nrequire {CORE_MOD} v0.14.1\n"
    core_mod = f"module {CORE_MOD}\nunknown_directive bad\n"
    fetcher, _ = _make_fetcher({(ROOT_MOD, "v0.23.1"): root_mod, (CORE_MOD, "v0.14.1"): core_mod})
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)

    assert hub_presets.main(["write", "--root", str(repo)]) == 3
    assert (repo / "hub/golusoris.json").read_bytes() == sentinel
    assert not (repo / "hub/golusoris-core.json").exists()


class _FakeHTTPResponse:
    """Context-managed stand-in for an HTTPResponse returned by OpenerDirector.open."""

    def __init__(self, body: bytes, status: int = 200) -> None:
        """Store canned body bytes and HTTP status."""
        self._stream = io.BytesIO(body)
        self.status = status
        self.length = 0

    def read1(self, size: int = -1) -> bytes:
        """Read up to size bytes from the response body."""
        return self._stream.read1(size)

    def __enter__(self) -> _FakeHTTPResponse:
        """Enter context manager."""
        return self

    def __exit__(self, *_args: object) -> None:
        """Close underlying BytesIO stream on exit."""
        self._stream.close()


def test_conflicting_sum_lines_are_refused() -> None:
    """Two digests for one go.mod are refused; the same line twice is one digest."""
    first, second = (hub_presets.gomod_hash(text) for text in (b"module a\n", b"module b\n"))
    line = f"{CORE_MOD} v0.14.1/go.mod "
    same = f"{line}{first}\n{line}{first}\n".encode()
    assert hub_presets.extract_sum_hash(same, CORE_MOD, "v0.14.1") == first
    with pytest.raises(hub_presets.ReadError, match="conflicting sum lines"):
        hub_presets.extract_sum_hash(
            f"{line}{first}\n{line}{second}\n".encode(), CORE_MOD, "v0.14.1"
        )


def test_fetch_url_deadline_and_size_limit() -> None:
    """fetch_url enforces a 15 s timeout and accepts 1 MiB while refusing 1 MiB + 1 byte."""
    seen_timeouts: list[float] = []
    exact_limit = b"x" * hub_presets.MAX_URL_BYTES

    class GoodOpener:
        """Opener returning exact 1 MiB payload and recording timeout."""

        def open(self, req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
            """Record timeout and return exact_limit bytes."""
            seen_timeouts.append(timeout)
            return _FakeHTTPResponse(exact_limit)

    body = hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=GoodOpener)
    assert len(body) == hub_presets.MAX_URL_BYTES
    assert seen_timeouts == [15]

    class OversizedOpener:
        """Opener returning 1 MiB + 1 byte."""

        def open(self, req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
            """Return one byte over MAX_URL_BYTES."""
            return _FakeHTTPResponse(exact_limit + b"y")

    with pytest.raises(hub_presets.ReadError, match="exceeds 1048576 bytes"):
        hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=OversizedOpener)


class _WireSocket:
    """A socket whose answer is fixed bytes, for the real http.client reader."""

    def __init__(self, answer: bytes) -> None:
        """Store the raw answer."""
        self._answer = answer

    def makefile(self, _mode: str) -> io.BytesIO:
        """Return the answer as a stream."""
        return io.BytesIO(self._answer)


def _wire_opener(answer: bytes, calls: list[str]) -> type:
    """An opener class that lets http.client parse the raw answer."""

    class WireOpener:
        """Opener with one canned answer."""

        def open(self, req: urllib.request.Request, timeout: float) -> http.client.HTTPResponse:
            """Parse the answer as the real opener does."""
            calls.append(req.full_url)
            response = http.client.HTTPResponse(_WireSocket(answer))
            response.begin()
            return response

    return WireOpener


@pytest.mark.parametrize(
    ("answer", "passes"),
    [
        (b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", True),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\n\r\n", True),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nok", False),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\nok", False),
        (b"no status line\r\n\r\n", False),
    ],
    ids=["length", "chunked", "short-length", "short-chunk", "bad-status-line"],
)
def test_a_broken_answer_is_retried_and_then_not_checked(answer: bytes, passes: bool) -> None:
    """A cut or malformed answer is retried once and ends as ReadError, never as a traceback."""
    calls: list[str] = []
    opener = _wire_opener(answer, calls)
    if passes:
        assert hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=opener) == b"ok"
        assert len(calls) == 1
        return
    with pytest.raises(hub_presets.ReadError, match="request failed"):
        hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=opener)
    assert len(calls) == hub_presets.MAX_ATTEMPTS


def test_a_slow_body_ends_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that sends one byte per wait is cut off once 15 seconds have passed."""
    clock = [0.0]
    reads: list[float] = []
    monkeypatch.setattr(hub_presets.time, "monotonic", lambda: clock[0])

    class SlowResponse(_FakeHTTPResponse):
        """One byte every five seconds."""

        def read1(self, size: int = -1) -> bytes:
            """Advance the clock and return one byte."""
            clock[0] += 5.0
            reads.append(clock[0])
            return super().read1(1)

    class SlowOpener:
        """Opener whose body never ends in time."""

        def open(self, req: urllib.request.Request, timeout: float) -> SlowResponse:
            """Return a body of 100 bytes."""
            return SlowResponse(b"x" * 100)

    with pytest.raises(hub_presets.ReadError, match="did not end before the deadline"):
        hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=SlowOpener)
    assert reads == [5.0, 10.0, 15.0, 20.0, 25.0, 30.0]


def test_fetch_url_retry_and_http_errors() -> None:
    """fetch_url retries transient 5xx/URLError once, closes HTTPError and refuses HTTP."""
    attempts = 0

    class FlakyOnceOpener:
        """Opener failing with HTTP 503 once before returning 200 OK."""

        def open(self, req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
            """Fail first attempt with 503, succeed on second attempt."""
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 503, "Unavailable", email.message.Message(), io.BytesIO(b"")
                )
            return _FakeHTTPResponse(b"ok")

    assert (
        hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=FlakyOnceOpener) == b"ok"
    )
    assert attempts == 2

    fail_attempts = 0
    last_err: urllib.error.HTTPError | None = None

    class Always503Opener:
        """Opener always raising HTTP 503."""

        def open(self, req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
            """Raise HTTP 503 on every attempt."""
            nonlocal fail_attempts, last_err
            fail_attempts += 1
            last_err = urllib.error.HTTPError(
                req.full_url, 503, "Unavailable", email.message.Message(), io.BytesIO(b"")
            )
            raise last_err

    with pytest.raises(hub_presets.ReadError, match="HTTP 503"):
        hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=Always503Opener)
    assert fail_attempts == 2
    assert last_err is not None and last_err.closed


class _UnreadBody(io.BytesIO):
    """A body that fails the test when anything reads it."""

    def read(self, _size: int | None = -1) -> bytes:
        """Refuse the read."""
        raise AssertionError("the body of a failed answer was read")


@pytest.mark.parametrize(
    ("status", "location", "requests", "failure"),
    [
        (503, None, 2, None),
        (404, None, 1, "HTTP 404"),
        (302, "https://proxy.golang.org/b", 1, "HTTP 302"),
        (301, "https://example.org/b", 1, "HTTP 301"),
        (307, "https://[", 1, "HTTP 307"),
        (308, "https://proxy.golang.org:abc/b", 1, "HTTP 308"),
    ],
    ids=["error-retried", "missing", "same-host", "other-host", "bad-address", "bad-port"],
)
def test_the_real_opener_retries_and_follows_no_redirect(
    status: int, location: str | None, requests: int, failure: str | None
) -> None:
    """The opener fetch_url builds itself acts on the status; only the network is replaced."""
    calls: list[str] = []

    class FirstAnswer(urllib.request.BaseHandler):
        """Answer the first request with the given status and every later one with 200."""

        handler_order = 100

        def https_open(self, req: urllib.request.Request) -> urllib.response.addinfourl:
            """Return a prepared response in place of a connection."""
            headers = email.message.Message()
            first = not calls
            if first and location:
                headers["Location"] = location
            calls.append(req.full_url)
            body = _UnreadBody(b"no") if first else io.BytesIO(b"ok")
            answer = urllib.response.addinfourl(
                body, headers, req.full_url, status if first else 200
            )
            answer.msg = "answer"
            answer.length = 0
            return answer

    def build() -> urllib.request.OpenerDirector:
        """Build the real opener with the prepared answer in front of the network."""
        opener = hub_presets._default_opener()
        opener.add_handler(FirstAnswer())
        return opener

    if failure is None:
        assert hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=build) == b"ok"
    else:
        with pytest.raises(hub_presets.ReadError, match=failure):
            hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=build)
    assert calls == ["https://proxy.golang.org/a"] * requests


def test_fetch_url_404_urlerror_and_non_https() -> None:
    """fetch_url does not retry HTTP 404, retries URLError once and rejects plain HTTP."""
    not_found_calls = 0

    class NotFoundOpener:
        """Opener raising non-retryable HTTP 404."""

        def open(self, req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
            """Raise HTTP 404."""
            nonlocal not_found_calls
            not_found_calls += 1
            raise urllib.error.HTTPError(
                req.full_url, 404, "Not Found", email.message.Message(), io.BytesIO(b"")
            )

    with pytest.raises(hub_presets.ReadError, match="HTTP 404"):
        hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=NotFoundOpener)
    assert not_found_calls == 1

    url_attempts = 0

    class TimeoutOpener:
        """Opener raising the same error on every attempt."""

        def open(self, req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
            """Raise the error of this round."""
            nonlocal url_attempts
            url_attempts += 1
            raise failures[-1]

    failures: list[Exception] = []
    for failure in (TimeoutError("late"), ValueError("bad address"), OverflowError("bad size")):
        failures.append(failure)
        url_attempts = 0
        with pytest.raises(hub_presets.ReadError, match="request failed"):
            hub_presets.fetch_url("https://proxy.golang.org/a", opener_factory=TimeoutOpener)
        assert url_attempts == 2

    with pytest.raises(hub_presets.ReadError, match="only HTTPS"):
        hub_presets.fetch_url("http://proxy.golang.org/a")
    with pytest.raises(hub_presets.ReadError, match="IPv6"):
        hub_presets.fetch_url("https://[bad")


def test_stale_and_unknown_files_refused_with_repair_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Online check refuses stale, missing and unknown files in hub/ and names write."""
    repo = _stage_repo(tmp_path)
    root_mod = f"module {ROOT_MOD}\nrequire {CORE_MOD} v0.14.1\n"
    core_mod = f"module {CORE_MOD}\nrequire golang.org/x/net v0.35.0\n"
    fetcher, _ = _make_fetcher({(ROOT_MOD, "v0.23.1"): root_mod, (CORE_MOD, "v0.14.1"): core_mod})
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)
    assert hub_presets.main(["write", "--root", str(repo)]) == 0
    capsys.readouterr()

    core_path = repo / "hub/golusoris-core.json"
    stale = json.loads(core_path.read_text(encoding="utf-8"))
    stale["packageRules"][0]["matchPackageNames"].append("golang.org/x/sys")
    core_path.write_text(json.dumps(stale, indent=2) + "\n", encoding="utf-8")
    assert hub_presets.main(["check", "--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "hub/golusoris-core.json: packageRules differ" in err
    assert "python3 -B tools/hub_presets.py write" in err

    assert hub_presets.main(["write", "--root", str(repo)]) == 0
    capsys.readouterr()
    (repo / "hub/unknown.json").write_text("{}\n", encoding="utf-8")
    assert hub_presets.main(["check", "--root", str(repo)]) == 1
    assert "hub/unknown.json: unknown file in hub/" in capsys.readouterr().err
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 1
    assert "hub/unknown.json: unknown file in hub/" in capsys.readouterr().err


def test_offline_check_refuses_moved_pin_missing_and_noncanonical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Offline check detects moved pins, missing files, duplicate JSON keys and 4-space JSON."""
    repo = _stage_repo(tmp_path)
    root_mod = f"module {ROOT_MOD}\nrequire {CORE_MOD} v0.14.1\n"
    core_mod = f"module {CORE_MOD}\nrequire golang.org/x/net v0.35.0\n"
    fetcher, _ = _make_fetcher({(ROOT_MOD, "v0.23.1"): root_mod, (CORE_MOD, "v0.14.1"): core_mod})
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)
    assert hub_presets.main(["write", "--root", str(repo)]) == 0
    capsys.readouterr()

    core_path = repo / "hub/golusoris-core.json"
    good_bytes = core_path.read_bytes()
    good_doc = json.loads(good_bytes.decode("utf-8"))

    moved = SAMPLE_MODULES_TOML.replace('version = "v0.14.1"', 'version = "v0.15.0"')
    (repo / "hub/modules.toml").write_text(moved, encoding="utf-8")
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "pinned github.com/golusoris/golusoris/core@v0.15.0" in err
    assert "python3 -B tools/hub_presets.py write" in err
    (repo / "hub/modules.toml").write_text(SAMPLE_MODULES_TOML, encoding="utf-8")

    core_path.write_text(json.dumps(good_doc, indent=4) + "\n", encoding="utf-8")
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 1
    assert "not in canonical form" in capsys.readouterr().err

    core_path.write_text('{"$schema": "a", "$schema": "b"}\n', encoding="utf-8")
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 1
    assert "duplicate JSON key" in capsys.readouterr().err

    core_path.unlink()
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 1
    assert "missing preset" in capsys.readouterr().err
    assert hub_presets.main(["check", "--root", str(repo)]) == 1
    assert "missing preset" in capsys.readouterr().err


def test_offline_check_refuses_own_pkg_duplicates_and_unsorted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Offline check refuses own-org entries, duplicates, unsorted lists and non-module names."""
    repo = _stage_repo(tmp_path)
    root_mod = f"module {ROOT_MOD}\nrequire {CORE_MOD} v0.14.1\n"
    core_mod = (
        f"module {CORE_MOD}\nrequire (\n\tgolang.org/x/net v0.35.0\n\tgolang.org/x/sys v0.30.0\n)\n"
    )
    fetcher, _ = _make_fetcher({(ROOT_MOD, "v0.23.1"): root_mod, (CORE_MOD, "v0.14.1"): core_mod})
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)
    assert hub_presets.main(["write", "--root", str(repo)]) == 0
    capsys.readouterr()

    core_path = repo / "hub/golusoris-core.json"
    good_doc = json.loads(core_path.read_text(encoding="utf-8"))
    cases = [
        (["github.com/plurano/planted", "golang.org/x/net"], "holds own-organisation package"),
        (["golang.org/x/net", "golang.org/x/net"], "holds duplicates"),
        (["golang.org/x/sys", "golang.org/x/net"], "is not sorted"),
        (["toolchain"], "exact Go module paths"),
    ]
    for bad_names, expected in cases:
        planted = copy.deepcopy(good_doc)
        planted["packageRules"][0]["matchPackageNames"] = bad_names
        core_path.write_text(json.dumps(planted, indent=2) + "\n", encoding="utf-8")
        assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 1
        assert expected in capsys.readouterr().err


def test_missing_or_changed_default_json_rule_exits_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Missing or structurally altered own-Go-modules rule in default.json exits 3."""
    repo = _stage_repo(tmp_path)
    preset = json.loads(DEFAULT_JSON_TEXT)

    # Missing rule
    without_rule = copy.deepcopy(preset)
    without_rule["packageRules"] = [
        r
        for r in without_rule["packageRules"]
        if not r["description"].startswith(hub_presets.OWN_GO_RULE_PREFIX)
    ]
    (repo / "default.json").write_text(json.dumps(without_rule), encoding="utf-8")
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 3
    assert "expected one" in capsys.readouterr().err

    # Changed regex pattern
    changed_rule = copy.deepcopy(preset)
    for r in changed_rule["packageRules"]:
        if r["description"].startswith(hub_presets.OWN_GO_RULE_PREFIX):
            r["matchPackageNames"] = ["github.com/plurano/**"]
    (repo / "default.json").write_text(json.dumps(changed_rule), encoding="utf-8")
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 3
    assert "regex changed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("bad_toml", "expected"),
    [
        ("extra = 1\n", "expected non-empty"),
        (
            (
                '[[modules]]\nname = "../escape"\nmodule = "a.com/x"\n'
                'version = "v1.0.0"\nincludes = []\n'
            ),
            "invalid preset name",
        ),
        (
            '[[modules]]\nname = "a"\nmodule = "nodot"\nversion = "v1.0.0"\nincludes = []\n',
            "invalid Go module path",
        ),
        (
            '[[modules]]\nname = "a"\nmodule = "a.com/x"\nversion = "1.0.0"\nincludes = []\n',
            "invalid Go module version",
        ),
        (
            (
                '[[modules]]\nname = "a"\nmodule = "a.com/x"\n'
                'version = "v1.0.0"\nincludes = ["missing"]\n'
            ),
            "unknown entry",
        ),
        (
            (
                '[[modules]]\nname = "a"\nmodule = "a.com/x"\n'
                'version = "v1.0.0"\nincludes = ["b"]\n'
                '[[modules]]\nname = "b"\nmodule = "b.com/y"\n'
                'version = "v1.0.0"\nincludes = ["a"]\n'
            ),
            "cycle in includes",
        ),
        (
            (
                '[[modules]]\nname = "a"\nmodule = "a.com/x"\n'
                'version = "v1.0.0"\nincludes = []\n'
                '[[modules]]\nname = "b"\nmodule = "a.com/x"\n'
                'version = "v1.1.0"\nincludes = []\n'
            ),
            "two presets for module a.com/x",
        ),
    ],
)
def test_invalid_modules_toml_exits_3(tmp_path: Path, bad_toml: str, expected: str) -> None:
    """Malformed hub/modules.toml configurations raise ReadError and exit 3."""
    repo = _stage_repo(tmp_path, bad_toml)
    with pytest.raises(hub_presets.ReadError, match=expected):
        hub_presets.read_pins(repo)
    assert hub_presets.main(["check", "--offline", "--root", str(repo)]) == 3


@pytest.mark.parametrize("redirect", [">/dev/full", ">&-", ">/dev/full 2>&1", ">&- 2>&-"])
@pytest.mark.parametrize("command", ["write", "check --offline"])
def test_a_result_that_cannot_be_written_is_neither_pass_nor_finding(
    tmp_path: Path, command: str, redirect: str
) -> None:
    """A full or closed output ends with 3, or with 120 from Python itself."""
    repo = _stage_repo(tmp_path)
    if command != "write":
        shutil.copytree(ROOT / "hub", repo / "hub", dirs_exist_ok=True)
    tool = shlex.join([sys.executable, "-B", str(ROOT / "tools/hub_presets.py")])
    # Nothing listens on port 1, so `write` always has an error to report.
    line = f"{tool} {command} --root {shlex.quote(str(repo))} --proxy-url https://127.0.0.1:1"
    shell = ["sh", "-c", f"{line} {redirect}"]
    done = subprocess.run(shell, stderr=subprocess.PIPE, timeout=60, check=False)
    assert done.returncode in {3, 120}
    assert b"Traceback" not in done.stderr


def test_a_finding_that_cannot_be_written_is_not_reported_as_one(tmp_path: Path) -> None:
    """A missing preset ends with 1; without a place to say so, it does not."""
    repo = _stage_repo(tmp_path)
    tool = shlex.join([sys.executable, "-B", str(ROOT / "tools/hub_presets.py")])
    line = f"{tool} check --offline --root {shlex.quote(str(repo))}"
    codes = [
        subprocess.run(["sh", "-c", f"{line} {end}"], timeout=60, check=False).returncode
        for end in ("2>/dev/null", "2>/dev/full", "2>&-")
    ]
    assert codes[0] == 1
    assert codes[1] in {3, 120} and codes[2] in {3, 120}


def test_included_module_missing_from_parent_direct_requires_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An included module that the parent go.mod does not directly require exits 3."""
    repo = _stage_repo(tmp_path)
    root_without_core = f"module {ROOT_MOD}\nrequire golang.org/x/net v0.35.0\n"
    core_mod = f"module {CORE_MOD}\nrequire golang.org/x/sys v0.30.0\n"
    fetcher, _ = _make_fetcher(
        {(ROOT_MOD, "v0.23.1"): root_without_core, (CORE_MOD, "v0.14.1"): core_mod}
    )
    monkeypatch.setattr(hub_presets, "fetch_url", fetcher)
    assert hub_presets.main(["write", "--root", str(repo)]) == 3
    assert "does not directly require" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no POSIX file mode")
def test_a_written_preset_is_readable_by_every_user(tmp_path: Path) -> None:
    """The validator runs as another user in its container and must open the file."""
    target = tmp_path / "hub" / "golusoris.json"
    hub_presets._write_atomic(target, b"{}\n")
    assert target.read_bytes() == b"{}\n"
    assert target.stat().st_mode & 0o777 == 0o644
