# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Offline checks for the hub-pins composite action."""

from __future__ import annotations

import http.client
import json
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import ciwf
import pytest
from conftest import ROOT
from test_lock_cutoff import git, isolated_env, make_repo

sys.path.insert(0, str(ROOT / "actions/hub-pins"))
import hub_pins

ACTION = ROOT / "actions/hub-pins/action.yml"
SHARED = "github.com/golusoris/golusoris"
CORE = f"{SHARED}/core"
PKG = "github.com/google/uuid"
PRESET = "github>plurano/horistes//hub/golusoris"
CARRIED = "v1.4.0"
PIN = "v1.6.0"
GRAPH = f"""app {CORE}@v0.9.0
app {PKG}@{PIN}
{CORE}@v0.9.0 {PKG}@{CARRIED}
app go@1.25
go@1.25 toolchain@go1.25
"""
GO = """import json, os, sys
from pathlib import Path
assert os.environ["GOTOOLCHAIN"] == "local"
assert os.environ["GOWORK"] == "off"
assert os.environ["GOFLAGS"] == "-mod=readonly"
assert os.environ["HUB_TEST"] == "preserved"
if sys.argv[1:4] == ["mod", "edit", "-json"]:
    path = Path(sys.argv[4]) if len(sys.argv) > 4 else Path("go.mod")
    sys.stdout.buffer.write(path.read_bytes())
elif sys.argv[1:] == ["mod", "graph"]:
    sys.stdout.buffer.write(Path("graph").read_bytes())
elif sys.argv[1:4] == ["list", "-m", "-json"]:
    assert Path("go.mod").read_text() == "module hub-pins.invalid\\n"
    assert os.environ["GOSUMDB"] == "sum.golang.org"
    assert os.environ["GONOSUMDB"] == "none"
    assert os.environ["GOMODCACHE"] == str(Path.cwd() / "cache")
    path = Path(os.environ["HUB_RELEASES"], sys.argv[4].replace("/", "_"))
    print(json.dumps({"GoMod": str(path)} if path.is_file() else {}))
else:
    sys.exit("unexpected go command")
"""


def requirement(path: str, version: str, indirect: bool = False) -> dict:
    """One go mod edit requirement."""
    return {"Path": path, "Version": version, "Indirect": indirect}


def module(version: str = PIN) -> dict:
    """A consumer whose direct version exceeds the shared release."""
    return {
        "Module": {"Path": "app"},
        "Go": "1.25",
        "Require": [requirement(CORE, "v0.9.0"), requirement(PKG, version)],
        "Replace": None,
    }


@dataclass
class Consumer:
    """A checkout with prepared go mod edit and graph answers."""

    root: Path
    go: Path
    capture: pytest.CaptureFixture[str]
    head: dict = field(default_factory=module)
    graph: str = GRAPH
    answers: list = field(default_factory=lambda: [(200, b"{}")])
    queries: list = field(default_factory=list)
    releases: dict | None = None

    def published(self) -> dict:
        """The go.mod of each shared release: as the graph shows it, unless a test says more."""
        if self.releases is not None:
            return self.releases
        required = [(item["Path"], item["Version"]) for item in self.head["Require"]]
        found = {f"{p}@{v}": [] for p, v in required if p in (SHARED, CORE)}
        for line in self.graph.splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[0].startswith((SHARED + "@", CORE + "@")):
                found.setdefault(fields[0], []).append(requirement(*fields[1].rsplit("@", 1)))
                if fields[1].startswith(CORE + "@"):
                    found.setdefault(fields[1], [])
        return found

    def extends(self, *values: str) -> None:
        """Write the consumer's Renovate configuration."""
        (self.root / "renovate.json").write_text(json.dumps({"extends": values}))

    def run(self, *args: str, path: str = "go.mod") -> tuple[int, str]:
        """Run the CLI against both real Git and the isolated go stub."""
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.head))
        target.with_name("graph").write_text(self.graph)
        for release, needs in self.published().items():
            file = Path(os.environ["HUB_RELEASES"], release.replace("/", "_"))
            file.write_text(json.dumps({"Require": needs}))
        argv = [str(self.root), *([] if path == "go.mod" else [path]), *args]
        code = hub_pins.main(argv)
        out = self.capture.readouterr()
        return code, out.out + out.err

    def connection(self, host: str, timeout: int):
        """Stand in for HTTPS without opening a socket."""
        assert host == "api.osv.dev" and timeout == 15
        return Connection(self)


class Connection:
    """Record the exact OSV request and play back one answer."""

    length = None

    def __init__(self, consumer: Consumer):
        """Keep all request state on the fixture."""
        self.consumer = consumer

    def request(self, method, url, body, headers):
        """Check the method, path and JSON type before recording the query."""
        assert (method, url) == ("POST", "/v1/query")
        assert headers["Content-Type"] == "application/json"
        self.consumer.queries.append(json.loads(body))

    def getresponse(self):
        """Return a bounded body, or raise the prepared connection error."""
        answer = self.consumer.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        self.status, self.body = answer
        return self

    def read(self, limit):
        """The caller must bound the read, including the oversize sentinel."""
        assert limit == 1024 * 1024 + 1
        return self.body[:limit]

    def close(self):
        """No socket to close."""


@pytest.fixture
def repo(tmp_path, monkeypatch, capsys) -> Consumer:
    """Isolate Git, serve Go answers from files and replace all OSV connections."""
    root = make_repo(tmp_path, {"go.mod": json.dumps(module()), "renovate.json": "{}"})
    go = tmp_path / "go"
    go.write_text(f"#!{sys.executable} -I\n{GO}")
    go.chmod(0o755)
    monkeypatch.setattr(os, "environ", isolated_env())
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HUB_TEST", "preserved")
    monkeypatch.setenv("HUB_RELEASES", str(tmp_path / "releases"))
    (tmp_path / "releases").mkdir()
    consumer = Consumer(root, go, capsys)
    consumer.extends(PRESET + "-core")
    monkeypatch.setattr(http.client, "HTTPSConnection", consumer.connection)
    return consumer


def test_planted_new_pin_with_committed_hub(repo):
    """The committed core list and the graph together expose a planted direct pin."""
    code, text = repo.run("--base", "")
    assert code == 1
    assert all(value in text for value in (CORE, f"{PKG}@{PIN}", f"go get {PKG}@{CARRIED}"))
    assert repo.queries == [{"package": {"name": PKG, "ecosystem": "Go"}, "version": CARRIED}]


def test_standing_pin(repo):
    """No OSV call for an unchanged pin."""
    code, text = repo.run("--base", git(repo.root, "rev-parse", "HEAD"))
    assert code == 0 and "stands since the base" in text and not repo.queries


def test_changed_pin(repo):
    """A different direct version at the base does not cover the new pin."""
    repo.head = module("v1.7.0")
    repo.graph = GRAPH.replace(PIN, "v1.7.0")
    code, text = repo.run("--base", git(repo.root, "rev-parse", "HEAD"))
    assert code == 1 and "v1.7.0" in text and "stands" not in text


def test_new_module_in_subdirectory(repo):
    """A missing base file means the whole module is new."""
    code, text = repo.run("--base", git(repo.root, "rev-parse", "HEAD"), path="cmd/app/go.mod")
    assert code == 1 and f"go get {PKG}" in text


@pytest.mark.parametrize("base", ["a" * 40, "123abc", "--help", "HEAD", "0" * 64])
def test_bad_base(repo, base):
    """Unresolved or abbreviated commits stop the check with a checkout hint."""
    code, text = repo.run(f"--base={base}")
    assert code == 3 and "enough history" in text and not repo.queries


def test_another_module_needs_the_version(repo):
    """A module the consumer uses, or one behind it, makes the version necessary."""
    repo.head["Require"].append(requirement("example.org/direct", "v1.0.0"))
    repo.graph += "example.org/direct@v1.0.0 example.org/other@v1.0.0\n"
    repo.graph += f"example.org/other@v1.0.0 {PKG}@{PIN}\n"
    assert repo.run()[0] == 0 and not repo.queries


@pytest.mark.parametrize("case", ["unlisted", "absent", "old-release", "same"])
def test_scope(repo, case):
    """Both the preset and the selected release must carry the consumer's package."""
    if case == "unlisted":
        repo.head["Require"][1]["Path"] = PKG + "/child"
        repo.graph = GRAPH.replace(PKG, PKG + "/child")
    elif case == "absent":
        repo.graph = GRAPH.replace(f"{CORE}@v0.9.0 {PKG}@{CARRIED}\n", "")
    elif case == "old-release":
        repo.graph = GRAPH.replace(f"{CORE}@v0.9.0 {PKG}", f"{CORE}@v0.8.0 {PKG}")
    else:
        repo.head = module(CARRIED)
        repo.graph = GRAPH.replace(PIN, CARRIED)
    assert repo.run()[0] == 0 and not repo.queries


def test_indirect_pin(repo):
    """The indirect mark does not excuse a version nothing asks for."""
    repo.head["Require"][1]["Indirect"] = True
    code, text = repo.run()
    assert code == 1 and f"go get {PKG}@{CARRIED}" in text


OTEL = "go.opentelemetry.io/otel"


@pytest.mark.parametrize("mark", [True, False], ids=["indirect", "direct"])
@pytest.mark.parametrize("partner", [f"{OTEL}/metric", "example.org/unlisted"])
def test_pins_that_only_need_each_other(repo, partner, mark):
    """A request that exists only because of the new pin is no reason for the pin."""
    repo.extends(PRESET)
    old, new = "v1.48.0", "v1.99.0"
    repo.head["Require"] = [
        requirement(SHARED, "v0.8.0"),
        requirement(OTEL, new),
        requirement(partner, new, mark),
    ]
    repo.graph = f"{SHARED}@v0.8.0 {OTEL}@{old}\n{SHARED}@v0.8.0 {OTEL}/metric@{old}\n"
    repo.graph += "".join(
        f"{a}@{v} {b}@{v}\n" for v in (old, new) for a, b in ((OTEL, partner), (partner, OTEL))
    )
    repo.answers = [(200, b"{}")] * 2
    code, text = repo.run()
    if partner == "example.org/unlisted" and not mark:
        assert code == 0 and not repo.queries  # the consumer uses that module itself
        return
    assert code == 1 and f"go get {OTEL}@{old}" in text
    assert (f"go get {OTEL}/metric@{old}" in text) == (partner == f"{OTEL}/metric")
    repo.graph += f"example.org/tool@v1.0.0 {partner}@{new}\n"
    repo.head["Require"].append(requirement("example.org/tool", "v1.0.0", True))
    assert repo.run()[0] == 0


def test_an_indirect_update_needs_the_version(repo):
    """The pin asks for an older version of the module, so the newer one is a reason."""
    other = "example.org/other"
    repo.head["Require"].append(requirement(other, "v1.1.0", True))
    repo.graph += f"{PKG}@{CARRIED} {other}@v1.0.0\n{PKG}@{PIN} {other}@v1.0.0\n"
    repo.graph += f"{other}@v1.1.0 {PKG}@{PIN}\n"
    assert repo.run()[0] == 0 and not repo.queries
    repo.graph += f"{PKG}@{PIN} {other}@v1.1.0\n"
    assert repo.run()[0] == 1


@pytest.mark.parametrize("order", [1, -1])
def test_two_requests_of_one_module(repo, order):
    """Go prints both lines if a module requires a package twice. Each request counts."""
    repo.head["Require"].append(requirement("example.org/direct", "v1.0.0"))
    lines = [f"example.org/direct@v1.0.0 {PKG}@{version}\n" for version in (PIN, CARRIED)]
    repo.graph += "".join(lines[::order])
    assert repo.run()[0] == 0 and not repo.queries


def security_update(repo, *, ends: str = "") -> list[str]:
    """Four listed packages. Only the first has an advisory, and each one needs the next."""
    repo.extends(PRESET)
    names = [f"golang.org/x/{name}" for name in ("net", "crypto", "sys", "text")]
    repo.head["Require"] = [requirement(SHARED, "v0.8.0")]
    repo.head["Require"] += [requirement(name, "v0.9.0", name != names[0]) for name in names]
    repo.graph = "".join(f"{SHARED}@v0.8.0 {name}@v0.5.0\n" for name in names)
    for first, second in zip(names, names[1:], strict=False):
        if first != ends:
            repo.graph += f"{first}@v0.9.0 {second}@v0.9.0\n"
    fixed = {names[0]}
    if ends:
        repo.graph += f"{names[3]}@v0.9.0 {names[0]}@v0.9.0\n"
    known = {name: b'{"vulns":[{"id":"GO-1"}]}' if name in fixed else b"{}" for name in names}
    repo.answers = AnswerByPackage(repo, known)
    return names


class AnswerByPackage(list):
    """Answer each OSV query for the package it names, in whatever order they come."""

    def __init__(self, consumer: Consumer, known: dict[str, bytes]):
        """Keep the answers by package name."""
        super().__init__()
        self.consumer, self.known = consumer, known

    def pop(self, _index=0):
        """The connection has recorded the query before it asks for the answer."""
        return 200, self.known[self.consumer.queries[-1]["package"]["name"]]


def test_an_allowed_pin_brings_what_it_needs(repo):
    """A security update passes together with every version it asks for."""
    names = security_update(repo)
    code, text = repo.run()
    assert code == 0 and f"{names[0]}@v0.9.0" in text and "go get" not in text
    asked = [query["package"]["name"] for query in repo.queries]
    assert len(asked) == len(set(asked))


@pytest.mark.parametrize("position", [0, 1, 2])
def test_an_allowed_pin_excuses_nothing_else(repo, position):
    """Behind a missing request the raised packages stay unexplained."""
    names = security_update(repo, ends=f"golang.org/x/{('net', 'crypto', 'sys')[position]}")
    code, text = repo.run()
    assert code == 1
    refused = [name for name in names if f"go get {name}@v0.5.0" in text]
    assert refused == names[position + 1 :]


def test_an_allowed_pin_does_not_excuse_a_replacement(repo):
    """Nothing asks for a replacement, so it stays a pin of its own."""
    names = security_update(repo)
    repo.head["Replace"] = [replacement(names[2])]
    code, text = repo.run()
    assert code == 1 and f"go get {names[2]}@v0.5.0" in text


def test_an_allowed_replacement(repo):
    """An advisory on the shared version allows a replacement as well."""
    repo.head = module(CARRIED)
    repo.head["Replace"] = [replacement(PKG)]
    repo.graph = GRAPH.replace(PIN, CARRIED)
    repo.answers = [(200, b'{"vulns":[{"id":"GO-1"}]}')]
    code, text = repo.run()
    assert code == 0 and "replace" in text and "GO-1" in text


def test_an_allowed_pin_that_a_refused_one_asks_for(repo):
    """An allowed indirect pin keeps its versions although a refused pin asks for it too."""
    names = security_update(repo, ends="golang.org/x/sys")
    repo.head["Require"][1]["Indirect"] = True
    code, text = repo.run()
    assert code == 1
    assert [name for name in names if f"go get {name}@v0.5.0" in text] == [names[3]]


def test_each_allowed_pin_brings_its_versions(repo):
    """Two pins with advisories explain the two packages behind them."""
    names = security_update(repo, ends="golang.org/x/net")
    repo.answers.known[names[1]] = b'{"vulns":[{"id":"GO-2"}]}'
    code, text = repo.run()
    assert code == 0 and "GO-1" in text and "GO-2" in text


@pytest.mark.parametrize(
    "low,high",
    [("v1.4.0", "v1.10.0"), ("v1.4.0-rc.2", "v1.4.0-rc.10"), ("v1.4.0-rc.1", "v1.4.0")],
)
def test_highest_carried_version_decides(repo, low, high):
    """Two shared releases can request different versions. Go selects the higher one."""
    repo.head["Require"].append(requirement(SHARED, "v0.8.0"))
    repo.extends(PRESET)
    for first, second in ((low, high), (high, low)):
        repo.queries.clear()
        repo.answers = [(200, b"{}")]
        repo.graph = f"{SHARED}@v0.8.0 {PKG}@{first}\n{CORE}@v0.9.0 {PKG}@{second}\n"
        code, text = repo.run()
        assert code == 1 and f"go get {PKG}@{high} " in text
        assert [query["version"] for query in repo.queries] == [high]


def test_carried_version_must_be_ordered(repo):
    """Two carried versions that cannot be compared stop the check."""
    repo.head["Require"].append(requirement(SHARED, "v0.8.0"))
    repo.extends(PRESET)
    repo.graph += f"{SHARED}@v0.8.0 {PKG}@latest\n"
    code, text = repo.run()
    assert code == 3 and "invalid version 'latest'" in text


def replacement(path, version=PIN):
    """A version replacement or a local directory."""
    new = {"Path": path, "Version": version} if version else {"Path": "../local"}
    return {"Old": {"Path": path}, "New": new}


def test_shared_replacement(repo):
    """A shared replacement has no comparable release even if indirect."""
    repo.head["Replace"] = [replacement(CORE)]
    repo.head["Require"][0]["Indirect"] = True
    repo.extends()
    code, text = repo.run()
    assert code == 3 and CORE in text and "replace" in text and not repo.queries


@pytest.mark.parametrize("version", [PIN, None])
def test_package_replacement(repo, version):
    """Replacing a carried package is a pin even when the requirement is indirect."""
    repo.head = module(CARRIED)
    repo.head["Require"][1]["Indirect"] = True
    repo.head["Replace"] = [replacement(PKG, version)]
    repo.graph = GRAPH.replace(PIN, CARRIED)
    code, text = repo.run()
    assert code == 1 and (version or "../local") in text
    assert "Remove the replace line, then run go get" in text


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("indirect", [None, PIN, CARRIED])
def test_two_lines_for_a_package(repo, order, indirect):
    """Go uses the higher of two required versions, whatever their order or marks."""
    lines = [requirement(PKG, version, version == indirect) for version in (PIN, CARRIED)]
    repo.head["Require"] = [requirement(CORE, "v0.9.0"), *lines[::order]]
    code, text = repo.run()
    assert code == 1 and f"{PKG}@{PIN}: " in text


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("indirect", [None, "v0.8.0", "v0.10.0"])
def test_two_lines_for_a_shared_module(repo, order, indirect):
    """The higher shared release decides, and one direct line makes the module direct."""
    lines = [requirement(CORE, version, version == indirect) for version in ("v0.8.0", "v0.10.0")]
    repo.head["Require"] = [*lines[::order], requirement(PKG, PIN)]
    repo.releases = {
        f"{CORE}@v0.8.0": [requirement(PKG, CARRIED)],
        f"{CORE}@v0.10.0": [requirement(PKG, PIN)],
    }
    repo.graph = f"app {CORE}@v0.10.0\napp {PKG}@{PIN}\n{CORE}@v0.10.0 {PKG}@{PIN}\n"
    code, text = repo.run()
    assert code == 0 and "nothing to check" not in text


def test_two_lines_in_the_base(repo):
    """A base with two lines stays readable, and its higher version is the standing pin."""
    repo.head["Require"].append(requirement(PKG, CARRIED))
    repo.run()
    git(repo.root, "add", "go.mod")
    git(repo.root, "commit", "-m", "two lines")
    base = git(repo.root, "rev-parse", "HEAD")
    repo.head = module()
    code, text = repo.run("--base", base)
    assert code == 0 and "stands since the base" in text


def test_replacement_vs_base(repo):
    """An old require cannot hide a new replace. Only the same replacement stands."""
    repo.head["Replace"] = [replacement(PKG)]
    assert repo.run("--base", git(repo.root, "rev-parse", "HEAD"))[0] == 1
    git(repo.root, "add", "go.mod")
    git(repo.root, "commit", "-m", "base replacement")
    base = git(repo.root, "rev-parse", "HEAD")
    code, text = repo.run("--base", base)
    assert code == 0 and "stands since the base" in text
    repo.head["Replace"] = [replacement(PKG, "v1.7.0")]
    repo.answers = [(200, b"{}")]
    code, text = repo.run("--base", base)
    assert code == 1 and "v1.7.0" in text


@pytest.mark.parametrize(
    "entry",
    [
        "",
        PRESET,
        PRESET + "-core#v1",
        PRESET + "-core.json",
        PRESET.replace("//", ":") + "-core",
        "local>plurano/horistes//hub/x",
        "gitlab>mirror/shared//hub/golusoris",
    ],
)
def test_wrong_or_missing_preset(repo, entry):
    """Only the exact untagged top-level entry counts."""
    repo.extends(*([entry] if entry else []))
    repo.head["Require"].pop()
    code, text = repo.run()
    assert code == 1 and PRESET + "-core" in text and not repo.queries


@pytest.mark.parametrize(
    "entry",
    [
        PRESET,
        PRESET + "-core#v2",
        PRESET + "-core",
        "local>plurano/horistes//hub/x",
        "gitlab>mirror/shared//hub/golusoris",
    ],
)
def test_extra_preset(repo, entry):
    """Another hub spelling or a duplicate cannot hide beside the correct one."""
    repo.extends(PRESET + "-core", entry)
    repo.head["Require"].pop()
    assert repo.run()[0] == 1


def test_root_includes_core(repo):
    """Root alone covers both direct modules, including edges from core."""
    repo.head["Require"].append(requirement(SHARED, "v0.8.0"))
    repo.graph += f"app {SHARED}@v0.8.0\n{SHARED}@v0.8.0 {CORE}@v0.9.0\n"
    repo.extends(PRESET)
    code, text = repo.run()
    assert code == 1 and CORE in text and "renovate.json" not in text and repo.queries
    repo.head["Require"].pop(1)
    assert repo.run()[0] == 0
    repo.extends(PRESET + "-core")
    assert repo.run()[0] == 1


@pytest.mark.parametrize("indirect", [True, False])
def test_no_direct_shared_module(repo, indirect):
    """Neither an absent module nor an indirect one asks for a preset or a graph."""
    if indirect:
        repo.head["Require"][0]["Indirect"] = True
    else:
        repo.head["Require"].pop(0)
    repo.graph = "invalid"
    repo.extends(
        "github>plurano/horistes", "github>golusoris/golusoris", "github>acme/shared//hub/base"
    )
    code, text = repo.run()
    assert code == 0 and "nothing to check" in text and not repo.queries
    repo.extends(PRESET + "-core")
    assert repo.run()[0] == 1


def test_config_reader(repo):
    """The shared reader rejects ambiguous keys and accepts another tracked location."""
    config = repo.root / "renovate.json"
    config.write_text('{"extends":[],"extends":[]}')
    code, text = repo.run()
    assert code == 3 and "duplicate" in text
    repo.extends(PRESET + "-core")
    git(repo.root, "mv", "renovate.json", ".renovaterc")
    repo.head["Require"].pop()
    assert repo.run()[0] == 0


@pytest.mark.parametrize("extends", ["x", [1], ["x"] * 129])
def test_unreadable_config_is_not_a_finding(repo, extends):
    """Without a shared module, a configuration the check cannot read is no finding either."""
    repo.head["Require"] = []
    (repo.root / "renovate.json").write_text(json.dumps({"extends": extends}))
    assert repo.run()[0] == 3
    git(repo.root, "mv", "renovate.json", "renovate.json5")
    code, text = repo.run()
    assert code == 3 and "renovate.json5" in text


@pytest.mark.parametrize("line", ["extra", "one two three", "app path", "a@b@c x@y", "a@ x@y"])
def test_malformed_graph(repo, line):
    """Malformed edges cannot conceal a necessary version."""
    repo.graph += line + "\n"
    code, text = repo.run()
    assert code == 3 and "graph" in text and not repo.queries


@pytest.mark.parametrize("path", ["-go.mod", "../go.mod", "/go.mod", "go.sum"])
def test_bad_path(repo, path):
    """An input cannot become an option or select a file outside the checkout."""
    assert hub_pins.main([str(repo.root), path]) == 3


@pytest.mark.parametrize("link", ["file", "folder"])
def test_symlinked_go_mod(repo, link):
    """A link could lead the check to a file outside the module under judgement."""
    real = repo.root / "real"
    real.mkdir()
    (real / "go.mod").write_text(json.dumps(module()))
    if link == "folder":
        (repo.root / "link").symlink_to(real)
    else:
        (repo.root / "link").mkdir()
        (repo.root / "link/go.mod").symlink_to(real / "go.mod")
    assert hub_pins.main([str(repo.root), "link/go.mod"]) == 3
    assert "without symlinks" in repo.capture.readouterr().err


def test_unexpected_exception_is_not_a_finding(repo, monkeypatch):
    """An error no part of the action expects ends with exit 3 and its type."""

    def broken(*_args):
        """Fail in an unplanned way."""
        raise ZeroDivisionError("planted")

    monkeypatch.setattr(hub_pins, "read_module", broken)
    code, text = repo.run()
    assert code == 3 and "ZeroDivisionError: planted" in text


@pytest.mark.parametrize("redirect", ["2>/dev/full", "2>&-"])
def test_an_error_that_cannot_be_written_is_not_a_finding(tmp_path, redirect):
    """Without a place for the message, the code still says that nothing was checked."""
    command = shlex.join(
        [sys.executable, "-B", str(ACTION.with_name("hub_pins.py")), str(tmp_path)]
    )
    done = subprocess.run(["sh", "-c", f"{command} {redirect}"], timeout=60, check=False)
    assert done.returncode in {3, 120}


def test_missing_go(repo, monkeypatch):
    """An empty tool path gives a named error."""
    monkeypatch.setenv("PATH", str(repo.root))
    code, text = repo.run()
    assert code == 3 and "go" in text


def test_go_failure(repo):
    """Keep the useful tail, escaping workflow and terminal control sequences."""
    repo.go.write_text(f"#!{sys.executable}\nimport sys\nsys.exit('bad\\n::error::tail\\x1b')\n")
    code, text = repo.run()
    assert code == 3 and "tail" in text and "::" not in text and "\\x1b" in text


def test_too_much_output(repo):
    """A valid graph prefix does not excuse a response over the cap."""
    repo.graph += " " * (17 * 1024 * 1024)
    code, text = repo.run()
    assert code == 3 and "exceeds" in text


@pytest.mark.parametrize("size,reason", [(17 * 1024 * 1024, "exceeds"), (1, "TimeoutError")])
def test_child_of_the_command_does_not_hold_the_check(repo, size, reason):
    """Stopping the command also ends a child that keeps its output open."""
    repo.go.write_text(
        f"#!{sys.executable} -I\nimport subprocess, sys\n"
        f"subprocess.Popen(['sleep', '20'])\nsys.stdout.write(' ' * {size})\n"
    )
    start = time.monotonic()
    code, text = repo.run()
    assert code == 3 and reason in text and time.monotonic() - start < 10


def test_escaped_name(repo):
    """Names with a newline and command prefix stay on one line."""
    repo.head["Replace"] = [{"Old": {"Path": PKG}, "New": {"Path": "::error::\n\x1b"}}]
    code, text = repo.run()
    assert code == 1 and "::" not in text and "\\n" in text and "\\x1b" in text


def test_osv_pages(repo):
    """The advisory on page two allows the pin and names every id."""
    repo.answers = [
        (200, b'{"next_page_token":"next"}'),
        (200, b'{"vulns":[{"id":"GO-1"},{"id":"GO-2"}]}'),
    ]
    code, text = repo.run()
    assert code == 0 and "GO-1" in text and "GO-2" in text
    assert repo.queries[1] == {**repo.queries[0], "page_token": "next"}


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionError("offline"),
        http.client.BadStatusLine("x"),
        OverflowError("negative chunk size"),
        (503, b""),
    ],
    ids=["connection", "protocol", "unexpected", "server"],
)
def test_retry(repo, failure):
    """Retry a transient failure once, then fail closed."""
    repo.answers = [failure, failure]
    code, text = repo.run()
    assert code == 3 and "OSV" in text and len(repo.queries) == 2
    repo.answers = [failure, (200, b'{"vulns":[{"id":"GO-123"}]}')]
    assert repo.run()[0] == 0 and len(repo.queries) == 4


@pytest.mark.parametrize(
    "status,body",
    [
        (302, b"{}"),
        (400, b"{}"),
        (429, b"{}"),
        (200, b"x" * 1048577),
        (200, b"[]"),
        (200, b'{"error":"bad"}'),
        (200, b'{"vulns":null}'),
        (200, b'{"vulns":[{}]}'),
        (200, b'{"vulns":[{"id":42}]}'),
        (200, b'{"next_page_token":3}'),
        (200, b"\xff"),
        (200, b"{"),
    ],
    ids=[
        "redirect",
        "bad-request",
        "rate-limit",
        "oversize",
        "array",
        "error",
        "null",
        "no-id",
        "numeric-id",
        "bad-token",
        "encoding",
        "invalid-json",
    ],
)
def test_bad_osv_response(repo, status, body):
    """No redirect, client error, oversize or malformed response authorizes a pin."""
    repo.answers = [(status, body)]
    code, text = repo.run()
    assert code == 3 and "OSV" in text and len(repo.queries) == 1


def test_osv_page_limit(repo):
    """A partial result cannot authorize a pin."""
    repo.answers = [(200, b'{"vulns":[{"id":"GO-1"}],"next_page_token":"more"}')] * 10
    assert repo.run()[0] == 3 and len(repo.queries) == 10


def test_composite_step(repo):
    """Run the actual isolated step with a nested module, a standing pin and a bad base."""
    doc = ciwf.load(ACTION)
    assert doc["runs"]["using"] == "composite"
    assert {key: opt["default"] for key, opt in doc["inputs"].items()} == {
        "go-mod": "go.mod",
        "base": "",
    }
    (step,) = doc["runs"]["steps"]
    assert step["env"] == {"BASE": "${{ inputs.base }}", "GO_MOD": "${{ inputs.go-mod }}"}
    assert "${{" not in step["run"] and "python3 -I -B" in step["run"]
    path = "nested dir/go.mod"
    target = repo.root / path
    target.parent.mkdir()
    target.write_text(json.dumps(module()))
    target.with_name("graph").write_text(GRAPH)
    release = Path(os.environ["HUB_RELEASES"], f"{CORE}@v0.9.0".replace("/", "_"))
    release.write_text(json.dumps({"Require": [requirement(PKG, CARRIED)]}))
    git(repo.root, "add", path)
    git(repo.root, "commit", "-m", "nested")
    (repo.go.parent / "python3").symlink_to(sys.executable)
    env = {
        **os.environ,
        "GITHUB_WORKSPACE": str(repo.root),
        "GITHUB_ACTION_PATH": str(ACTION.parent),
        "GO_MOD": path,
    }
    for base, expected in [(git(repo.root, "rev-parse", "HEAD"), 0), ("--help", 3)]:
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            cwd=repo.root,
            env={**env, "BASE": base},
            capture_output=True,
            timeout=15,
            text=True,
        )
        assert result.returncode == expected, result.stderr
        if expected == 0:
            assert "stands since the base" in result.stdout


def test_included_release_from_the_shared_release(repo):
    """The root can pull in core at a version absent from the consumer file."""
    repo.head["Require"][0] = requirement(SHARED, "v0.8.0")
    repo.extends(PRESET)
    repo.graph = GRAPH.replace(f"app {CORE}", f"app {SHARED}@v0.8.0\n{SHARED}@v0.8.0 {CORE}")
    code, text = repo.run()
    assert code == 1 and f"{CORE}@v0.9.0" in text and repo.queries


def test_an_exclude_does_not_hide_the_carried_version(repo):
    """Go drops requests for an excluded version from the graph. The release still names it."""
    repo.releases = {f"{CORE}@v0.9.0": [requirement(PKG, CARRIED)]}
    repo.head["Exclude"] = [{"Path": PKG, "Version": CARRIED}]
    repo.graph = GRAPH.replace(f"{CORE}@v0.9.0 {PKG}@{CARRIED}\n", "")
    code, text = repo.run()
    assert code == 1 and f"{CORE}@v0.9.0 carries {PKG}@{CARRIED}" in text


def test_an_included_release_the_graph_leaves_out(repo):
    """Go can prune the requests of core. Its release still decides."""
    repo.head["Require"][0] = requirement(SHARED, "v0.8.0")
    repo.extends(PRESET)
    repo.graph = f"app {SHARED}@v0.8.0\n{SHARED}@v0.8.0 {CORE}@v0.9.0\n"
    repo.releases = {
        f"{SHARED}@v0.8.0": [requirement(CORE, "v0.9.0")],
        f"{CORE}@v0.9.0": [requirement(PKG, CARRIED)],
    }
    code, text = repo.run()
    assert code == 1 and f"{CORE}@v0.9.0 carries {PKG}@{CARRIED}" in text


@pytest.mark.parametrize("own,named", [("v0.9.0", "v0.10.0"), ("v0.10.0", "v0.9.0")])
def test_the_higher_version_of_an_included_module_decides(repo, own, named):
    """The consumer and the root can name different versions of core. Go takes the higher one."""
    repo.head["Require"][0] = requirement(CORE, own)
    repo.head["Require"].append(requirement(SHARED, "v0.8.0"))
    repo.extends(PRESET)
    repo.releases = {
        f"{SHARED}@v0.8.0": [requirement(CORE, named)],
        f"{CORE}@v0.9.0": [requirement(PKG, "v1.5.0")],
        f"{CORE}@v0.10.0": [requirement(PKG, CARRIED)],
    }
    code, text = repo.run()
    assert code == 1 and f"{CORE}@v0.10.0 carries {PKG}@{CARRIED}" in text


def test_the_list_of_core_counts_beside_the_root_preset(repo, monkeypatch, tmp_path):
    """A package that only the list of core names is judged under the root preset too."""
    (tmp_path / "hub").mkdir()
    for name, listed in (("golusoris", []), ("golusoris-core", [PKG])):
        doc = {"packageRules": [{"matchPackageNames": listed}]}
        (tmp_path / f"hub/{name}.json").write_text(json.dumps(doc))
    pins = hub_pins.hub_presets.read_pins(ROOT)
    monkeypatch.setattr(hub_pins.hub_presets, "read_pins", lambda _root: pins)
    monkeypatch.setattr(hub_pins, "ROOT", tmp_path)
    repo.head["Require"].append(requirement(SHARED, "v0.8.0"))
    repo.extends(PRESET)
    code, text = repo.run()
    assert code == 1 and f"go get {PKG}@{CARRIED}" in text


def test_settings_of_the_runner_do_not_lift_the_checksum(repo, monkeypatch):
    """The Go stub refuses a release read that keeps an exemption or a cache of the runner."""
    for name, value in (("GOSUMDB", "off"), ("GONOSUMDB", "*"), ("GOMODCACHE", "/cache")):
        monkeypatch.setenv(name, value)
    code, text = repo.run()
    assert code == 1 and f"go get {PKG}@{CARRIED}" in text


def test_a_release_go_cannot_verify(repo):
    """Go names no go.mod if it cannot check the sum. That is not an empty release."""
    repo.releases = {}
    code, text = repo.run()
    assert code == 3 and f"no verified go.mod for {CORE}@v0.9.0" in text and not repo.queries


@pytest.mark.parametrize("old", ["", "v0.0.0"], ids=["every-version", "one-version"])
@pytest.mark.parametrize("folder,standing", [("sib", False), ("sib", True), ("../sib", False)])
def test_own_local_module(repo, folder, standing, old):
    """A pin added to a module of the same repository does not excuse the pin beside it."""
    sibling = repo.root / folder / "go.mod"
    sibling.parent.mkdir()
    sibling.write_text(json.dumps({"Require": [requirement(PKG, PIN if standing else CARRIED)]}))
    if folder == "sib":
        git(repo.root, "add", "sib")
    repo.head["Require"].pop()
    (repo.root / "go.mod").write_text(json.dumps(repo.head))
    git(repo.root, "add", "go.mod")
    git(repo.root, "commit", "-m", "base with a sibling")
    sibling.write_text(json.dumps({"Require": [requirement(PKG, PIN)]}))
    repo.head = module()
    repo.head["Require"].append(requirement("example.org/sib", "v0.0.0"))
    source = {"Path": "example.org/sib", **({"Version": old} if old else {})}
    repo.head["Replace"] = [{"Old": source, "New": {"Path": f"./{folder}"}}]
    repo.graph += f"example.org/sib@v0.0.0 {PKG}@{PIN}\n"
    code, text = repo.run("--base", git(repo.root, "rev-parse", "HEAD"))
    assert code == (0 if standing else 1), text
    assert (f"go get {PKG}@{CARRIED}" in text) != standing


def test_a_local_module_of_another_version_is_not_in_use(repo):
    """A replace of one version leaves the published versions of that module alone."""
    repo.head["Require"].append(requirement("example.org/sib", "v1.0.0"))
    source = {"Path": "example.org/sib", "Version": "v0.0.0"}
    repo.head["Replace"] = [{"Old": source, "New": {"Path": "./sib"}}]
    repo.graph += f"example.org/sib@v1.0.0 {PKG}@{PIN}\n"
    assert repo.run()[0] == 0


@pytest.mark.parametrize("own", ["./old", "example.org/fork"])
@pytest.mark.parametrize("order", [1, -1])
def test_a_line_for_one_version_overrides_the_general_one(repo, own, order):
    """Only the module Go uses for this version decides which requests are new."""
    (repo.root / "old").mkdir()
    (repo.root / "old/go.mod").write_text(json.dumps({"Require": [requirement(PKG, PIN)]}))
    (repo.root / "go.mod").write_text(json.dumps({"Require": repo.head["Require"][:-1]}))
    git(repo.root, "add", "old/go.mod", "go.mod")
    git(repo.root, "commit", "-m", "module that already needs the version")
    (repo.root / "new").mkdir()
    (repo.root / "new/go.mod").write_text("{}")
    sib = "example.org/sib"
    repo.head["Require"].append(requirement(sib, "v1.0.0"))
    new = {"Path": own, **({} if own.startswith(".") else {"Version": "v1.0.0"})}
    lines = [
        {"Old": {"Path": sib, "Version": "v1.0.0"}, "New": new},
        {"Old": {"Path": sib}, "New": {"Path": "./new"}},
    ]
    repo.head["Replace"] = lines[::order]
    repo.graph += f"{sib}@v1.0.0 {PKG}@{PIN}\n"
    assert repo.run("--base", git(repo.root, "rev-parse", "HEAD"))[0] == 0 and not repo.queries


def test_missing_config(repo):
    """With no tracked configuration, report the exact line only if a module needs it."""
    git(repo.root, "mv", "renovate.json", "other.json")
    repo.head["Require"].pop()
    code, text = repo.run()
    assert code == 1 and PRESET + "-core" in text
    repo.head["Require"].clear()
    assert repo.run()[0] == 0


def test_unrelated_presets(repo):
    """An unrelated owner or path ending in hub does not select a hub preset."""
    repo.extends("github>github/recommended", "github>org/teamhub/default", PRESET + "-core")
    repo.head["Require"].pop()
    assert repo.run()[0] == 0


@pytest.mark.parametrize("part", [{"packageRules": [{}]}, {"golang": {}}])
def test_nested_wanted_preset(repo, part):
    """The wanted entry below the top level neither counts nor passes as harmless."""
    (key, value), *_ = part.items()
    table = {"extends": [PRESET + "-core"]}
    config = {key: [table] if isinstance(value, list) else table}
    (repo.root / "renovate.json").write_text(json.dumps(config))
    repo.head["Require"].pop()
    code, text = repo.run()
    assert code == 1 and "unexpected preset" in text and "to extends" in text


@pytest.mark.parametrize("nested", [False, True])
def test_ignored_preset(repo, nested):
    """An ignored preset has no effect, so its extends entry proves nothing."""
    ignored = {"ignorePresets": [PRESET + "-core"]}
    config = {"extends": [PRESET + "-core"], **({"golang": ignored} if nested else ignored)}
    (repo.root / "renovate.json").write_text(json.dumps(config))
    repo.head["Require"].pop()
    code, text = repo.run()
    assert code == 1 and "from ignorePresets" in text
    for value, reason in ('"x"', "invalid ignorePresets"), ("[1]", "invalid ignorePresets entry"):
        (repo.root / "renovate.json").write_text(f'{{"ignorePresets": {value}}}')
        code, text = repo.run()
        assert code == 3 and reason in text


def track(repo, path, *modules):
    """Add a go.mod that requires these shared modules to the tracked files."""
    file = repo.root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"Require": [requirement(name, "v0.9.0") for name in modules]}))
    git(repo.root, "add", path)


def test_module_beside_one_with_a_preset(repo):
    """The preset of the root module is right although this module needs none."""
    track(repo, "go.mod", CORE)
    repo.head["Require"] = []
    code, text = repo.run(path="cmd/go.mod")
    assert code == 0 and "nothing to check" in text and not repo.queries
    repo.extends()
    code, text = repo.run(path="cmd/go.mod")
    assert code == 1 and f'add "{PRESET}-core"' in text


def test_modules_with_different_shared_modules(repo):
    """One preset satisfies the check of the root module and of a nested one."""
    track(repo, "go.mod", CORE)
    track(repo, "cmd/go.mod", SHARED)
    repo.extends(PRESET)
    repo.head["Require"].pop()
    assert repo.run()[0] == 0
    repo.head["Require"] = [requirement(SHARED, "v0.9.0")]
    repo.graph = f"app {SHARED}@v0.9.0\n{SHARED}@v0.9.0 {CORE}@v0.9.0\n"
    assert repo.run(path="cmd/go.mod")[0] == 0
    repo.extends(PRESET + "-core")
    assert repo.run(path="cmd/go.mod")[0] == 1


@pytest.mark.parametrize("folder", ["testdata", "vendor", "_old", ".cache", "a/testdata/b"])
def test_folders_go_ignores(repo, folder):
    """A go.mod in a folder Go ignores asks for no preset."""
    track(repo, f"{folder}/go.mod", SHARED)
    repo.head["Require"].pop()
    assert repo.run()[0] == 0


def test_tracked_link_and_deleted_module(repo):
    """Neither a link out of the checkout nor a deleted file is read as a module."""
    track(repo, "gone/go.mod", SHARED)
    (repo.root / "gone/go.mod").unlink()
    outside = repo.root.parent / "go.mod"
    outside.write_text(json.dumps({"Require": [requirement(SHARED, "v0.9.0")]}))
    (repo.root / "link").mkdir()
    (repo.root / "link/go.mod").symlink_to(outside)
    git(repo.root, "add", "link/go.mod")
    repo.head["Require"].pop()
    assert repo.run()[0] == 0


def test_too_many_modules(repo, monkeypatch):
    """The number of modules read has a limit, and the limit itself still passes."""
    track(repo, "cmd/go.mod", CORE)
    repo.head["Require"].pop()
    monkeypatch.setattr(hub_pins, "MAX_MODULES", 2)
    assert repo.run()[0] == 0
    monkeypatch.setattr(hub_pins, "MAX_MODULES", 1)
    code, text = repo.run()
    assert code == 3 and "more than 1 tracked go.mod" in text


def test_nested_hub_preset(repo):
    """A nested extra preset is still a finding."""
    config = {"extends": [PRESET + "-core"], "packageRules": [{"extends": [PRESET]}]}
    (repo.root / "renovate.json").write_text(json.dumps(config))
    repo.head["Require"].pop()
    assert repo.run()[0] == 1


def test_normalized_dash_path(repo):
    """A dot prefix cannot turn the path passed to Git into an option."""
    assert repo.run("--base", git(repo.root, "rev-parse", "HEAD"), path="./-dir/go.mod")[0] == 3


def test_host_declarations():
    """Every outside host in the action description has a reason in the host list."""
    import tomllib

    hosts = tomllib.loads((ROOT / "hosts.toml").read_text())["files"]["actions/hub-pins/action.yml"]
    assert set(hosts) == {"api.osv.dev", "proxy.golang.org", "sum.golang.org"}
    description = ciwf.load(ACTION)["description"]
    assert all(
        f"https://{host}" in description and entry["reason"] for host, entry in hosts.items()
    )


def test_standing_replace_does_not_hide_changed_requirement(repo):
    """The base comparison applies separately to the replacement and direct version."""
    repo.head["Replace"] = [replacement(PKG, "v1.7.0")]
    (repo.root / "go.mod").write_text(json.dumps(repo.head))
    git(repo.root, "add", "go.mod")
    git(repo.root, "commit", "-m", "old replace")
    repo.head["Require"][1]["Version"] = "v1.8.0"
    repo.graph = GRAPH.replace(PIN, "v1.8.0")
    code, text = repo.run("--base", git(repo.root, "rev-parse", "HEAD"))
    assert code == 1 and "stands since the base" in text and "v1.8.0" in text


def test_partial_osv_body(repo, monkeypatch):
    """Even a valid object is incomplete if the response still owes bytes."""
    monkeypatch.setattr(Connection, "length", 20)
    repo.answers = [(200, b'{"vulns":[{"id":"GO-1"}]}')] * 2
    code, text = repo.run()
    assert code == 3 and "OSV" in text and len(repo.queries) == 2


def test_osv_at_page_limit(repo):
    """The tenth page may conclude the query."""
    repo.answers = [(200, b'{"next_page_token":"next"}')] * 9 + [(200, b"{}")]
    assert repo.run()[0] == 1 and len(repo.queries) == 10
