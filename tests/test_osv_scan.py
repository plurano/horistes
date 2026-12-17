# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay OSV configuration, downloads, scan output, and the planted self-test."""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import json
import re
import shutil
import signal
import sys
import zipfile
from contextlib import chdir
from email.message import Message
from pathlib import Path

import osv_scan
import pytest
from conftest import ROOT, Tree

TODAY = datetime.date(2026, 11, 23)
ENTRY = """\
[[IgnoredVulns]]
id = "PYSEC-2026-4320"
ignoreUntil = 2026-11-24
reason = "category B: planted"
"""
URL = "https://osv-vulnerabilities.storage.googleapis.com"
SCANNER = """\
import json
import os
import sys
import zipfile
from pathlib import Path

args = sys.argv[1:]
assert args[:3] == ["scan", "source", "--offline"]
assert "--all-packages" in args
assert args[args.index("--format") + 1] == "json"
config = Path(args[args.index("--config") + 1]).read_text()
output = Path(args[args.index("--output-file") + 1])
locks = [Path(args[i + 1].split(":")[-1]) for i, arg in enumerate(args) if arg == "-L"]
cache = Path(os.environ["OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY"])
proof = cache != Path(__file__).parent
if proof:
    assert not config
    with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as archive:
        records = [json.loads(archive.read(member)) for member in archive.infolist()]
results = []
rc = RC
for lock in locks:
    version = lock.read_text().strip().removeprefix("certifi==")
    if not version:
        continue
    red = version == "2026.7.22" and "ignoreUntil" not in config and not FALSE_GREEN
    if red and rc == 0 and not INCONSISTENT:
        rc = 1
    ids = [{"id": "PYSEC-2026-4320"}, {"id": "GHSA-6q48-6c7w-9gw2"}] if red else []
    if proof:
        ids = [{"id": a["id"]} for a in records for affected in a.get("affected", [])
               if affected["versions"] == [version]]
        if ids and rc == 0:
            rc = 1
    results.append({
        "source": {"path": str(lock.resolve()), "type": "lockfile"},
        "packages": [{
            "package": {"name": "certifi", "version": version, "ecosystem": "PyPI"},
            "vulnerabilities": ids,
        }],
    })
output.write_text("{" if BROKEN else json.dumps({"results": results}))
sys.exit(rc)
"""


def test_valid_config_and_boundaries() -> None:
    """Tomorrow and the category limit are both valid."""
    for day in ("2026-11-24", "2026-11-26"):
        osv_scan.validate_config(ENTRY.replace("2026-11-24", day).encode(), TODAY)
    osv_scan.validate_config(
        ENTRY.replace("PYSEC-2026-4320", "GHSA-6q48-6c7w-9gw2").encode(), TODAY
    )
    osv_scan.validate_config(b"", TODAY)


@pytest.mark.parametrize("day", ["2026-11-22", "2026-11-23"])
def test_scanner_expiry(day: str) -> None:
    """The first inactive day cannot be today or earlier."""
    with pytest.raises(osv_scan.ScanError, match=f"scanner.*expired.*{day}"):
        osv_scan.validate_config(ENTRY.replace("2026-11-24", day).encode(), TODAY)


@pytest.mark.parametrize("ident", ["", "PYSEC-1,GHSA-2", "PYSEC-1 GHSA-2", "bad", "GHSA-"])
def test_one_advisory_per_exception(ident: str) -> None:
    """Reject missing, malformed and bundled advisory identifiers."""
    with pytest.raises(osv_scan.ScanError, match="id must be"):
        osv_scan.validate_config(ENTRY.replace("PYSEC-2026-4320", ident).encode(), TODAY)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(
            ENTRY.replace("ignoreUntil = 2026-11-24\n", ""),
            "entry 1.*PYSEC-2026-4320.*ignoreUntil",
            id="missing-date",
        ),
        pytest.param(ENTRY.replace("11-24", "11-24T00:00:00"), "TOML local date", id="datetime"),
        pytest.param(ENTRY.replace("2026-11-24", '"2026-11-24"'), "TOML local date", id="string"),
        pytest.param("enabled = true\n" + ENTRY, "enabled", id="unknown-top-key"),
        pytest.param(ENTRY + "enabled = true\n", "entry 1.*enabled", id="unknown-entry-key"),
        pytest.param(ENTRY + ENTRY, "entry 2.*duplicate id", id="duplicate-id"),
        pytest.param(ENTRY.replace("category B", "category X"), "category", id="bad-category"),
        pytest.param(ENTRY.replace("11-24", "11-22"), "expired on 2026-11-22", id="expired"),
        pytest.param(ENTRY.replace("11-24", "11-27"), "more than 3 days ahead", id="too-far"),
        pytest.param(ENTRY.replace("PYSEC-2026-4320", "  "), "non-empty", id="empty-id"),
        pytest.param(ENTRY.replace("B: planted", "B:  "), "category", id="empty-reason"),
        pytest.param("IgnoredVulns = true\n", "array of tables", id="non-array"),
        pytest.param("[[", "TOML", id="malformed-toml"),
    ],
)
def test_refuses_bad_config(text: str, error: str) -> None:
    with pytest.raises(osv_scan.ScanError, match=error):
        osv_scan.validate_config(text.encode(), TODAY)


def stub(
    tmp_path: Path,
    rc: int = 0,
    *,
    broken: bool = False,
    false_green: bool = False,
    inconsistent: bool = False,
) -> Path:
    """Install the scanner double and the cache read by the requirements check."""
    fetch(tmp_path, archive())
    path = tmp_path / "scanner"
    settings = (
        f"RC = {rc}\nBROKEN = {broken}\nFALSE_GREEN = {false_green}\n"
        f"INCONSISTENT = {inconsistent}\n"
    )
    path.write_text(f"#!{sys.executable}\n" + settings + SCANNER, encoding="utf-8")
    path.chmod(0o700)
    return path


def lock(tmp_path: Path, name: str, version: str = "") -> Path:
    path = tmp_path / name
    path.write_text(f"certifi=={version}\n" if version else "", encoding="utf-8")
    return path


def scan(scanner: Path, config: Path, *locks: Path) -> int:
    """Run stub scans inside an isolated checkout, independent of the host index."""
    Tree(scanner.parent).git("init")
    with chdir(scanner.parent):
        return osv_scan.scan(
            scanner, scanner.parent, config, [f"requirements.txt:{path}" for path in locks], TODAY
        )


@pytest.fixture
def checkout(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> Tree:
    """Start with one tracked requirements file in the caller's working directory."""
    tree.git("init")
    tree.write({"requirements/tools.txt": "certifi==2026.10.19\n"})
    tree.git("add", "requirements/tools.txt")
    monkeypatch.chdir(tree.root)
    return tree


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (
            "Pipfile.lock",
            '{"default":{"clean":{"version":"==1"}},"docs":{"certifi":{"version":"==2026.7.22"}}}',
        ),
        ("poetry.lock", '[[package]]\nname="clean"\nversion="1"'),
        ("pdm.lock", '[[package]]\nname="clean"\nversion="1"'),
        ("pylock.toml", '[[packages]]\nname="clean"\nversion="1"'),
        ("pylock.dev.toml", '[[packages]]\nname="clean"\nversion="1"'),
        ("composer.lock", '{"packages":[{"name":"clean","version":"1"}]}'),
        ("npm-shrinkwrap.json", '{"dependencies":{"clean":{"version":"1"}}}'),
    ],
)
def test_removed_format_still_blocks_checkout(checkout: Tree, name: str, content: str) -> None:
    """Neither omitting nor listing a tracked unsupported format can yield a clean scan."""
    path = f"nested/{name}"
    checkout.write({path: content})
    checkout.git("add", path)
    locks = ["requirements/tools.txt"]
    with pytest.raises(osv_scan.ScanError, match=rf"unlisted.*{re.escape(path)}"):
        osv_scan.scan(Path("missing-scanner"), checkout.root, Path("absent.toml"), locks, TODAY)
    kind = "pylock.toml" if name.startswith("pylock.") else name
    with pytest.raises(
        osv_scan.ScanError, match=rf"{re.escape(path)}: unsupported.*{re.escape(kind)}"
    ):
        osv_scan.expected_pins([osv_scan.Lockfile.parse(item) for item in [*locks, path]])


@pytest.mark.parametrize(
    ("parser", "name"),
    [
        ("Cargo.lock", "poetry.lock"),
        ("Cargo.lock", "Cargo.lock"),
        ("uv.lock", "custom.txt"),
        ("package-lock.json", "custom.json"),
        ("packages.lock.json", "custom.json"),
        *[
            ("requirements.txt", name)
            for name in (
                "poetry.lock",
                "pylock.dev.toml",
                "uv.lock",
                "Cargo.lock",
                "packages.lock.json",
                "package-lock.json",
                "npm-shrinkwrap.json",
                "yarn.lock",
            )
        ],
    ],
)
def test_override_cannot_switch_formats(tmp_path: Path, parser: str, name: str) -> None:
    """Even matching name/version pairs cannot justify a different extractor."""
    path = tmp_path / name
    content = '[[package]]\nname="clean"\nversion="1"'
    if parser == "requirements.txt":
        content = "clean==1\n"
    if parser.endswith(".json"):
        content = '{"dependencies":{}}'
    path.write_text(content, encoding="utf-8")
    lockfile = osv_scan.Lockfile.parse(f"{parser}:{path}")
    with pytest.raises(
        osv_scan.ScanError, match=rf"{re.escape(name)}: unsupported.*{re.escape(parser)}"
    ):
        osv_scan.expected_pins([lockfile])
    with pytest.raises(osv_scan.ScanError, match=re.escape(parser)):
        lockfile.argument()


@pytest.mark.parametrize(
    ("header", "line"),
    [
        (b"# coding: unicode_escape\nclean==1\n# x\\ncertifi==2026.7.22", 1),
        (b"clean==1\n# -*- coding=utf-8 -*-", 2),
        (b"# header\n# encoding:\tiso-8859-1\n# \xff", 2),
        (b"\xef\xbb\xbf#coding:utf-8\nclean==1", 1),
    ],
)
def test_pip_coding_declaration(tmp_path: Path, header: bytes, line: int) -> None:
    """Check pip's byte pattern before decoding, including declarations on line two."""
    path = tmp_path / "requirements.txt"
    path.write_bytes(b"# ordinary\nclean==1\n# coding: unicode_escape")
    assert osv_scan.declared_pins(path, path.name) == [("clean", "1")]
    path.write_bytes(header)
    with pytest.raises(osv_scan.ScanError, match=rf"requirements\.txt:{line}: .*coding"):
        osv_scan.declared_pins(path, path.name)


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-be", "utf-32-le"])
def test_wide_requirements_bom(tmp_path: Path, encoding: str) -> None:
    """All four byte orders must fail at the first line."""
    path = tmp_path / "requirements.txt"
    path.write_bytes("\ufeffclean==1\n".encode(encoding))
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:1: .*BOM"):
        osv_scan.declared_pins(path, path.name)


CARGO = 'version=4\n[[package]]\nname="demo"\nversion="1"\n'
UV = 'version=1\n[[package]]\nname="demo"\nversion="1"\nsource={registry="https://pypi.org/simple"}\n'
NPM = {"lockfileVersion": 3, "packages": {"node_modules/demo": {"version": "1"}}}
NUGET = {"version": 1, "dependencies": {"net8.0": {"Demo": {"type": "Direct", "resolved": "1"}}}}


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("requirements.txt", "demo==1\n", "PyPI"),
        ("uv.lock", UV, "PyPI"),
        ("Cargo.lock", CARGO, "crates.io"),
        ("package-lock.json", json.dumps(NPM), "npm"),
        ("packages.lock.json", json.dumps(NUGET), "NuGet"),
    ],
)
@pytest.mark.parametrize("reported", ["Go", None, ""])
def test_report_ecosystem(
    tmp_path: Path, name: str, content: str, expected: str, reported: str | None
) -> None:
    """Read real report fields and require each package to match its file's ecosystem."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    report = tmp_path / "report.json"
    package = {"name": "demo", "version": "1"}
    if reported is not None:
        package["ecosystem"] = reported
    source = {"source": {"path": str(path)}, "packages": [{"package": package}]}
    report.write_text(json.dumps({"results": [source]}), encoding="utf-8")
    with pytest.raises(
        osv_scan.ScanError, match=rf"{re.escape(name)}.*demo.*ecosystem.*{re.escape(expected)}"
    ) as error:
        osv_scan.require_coverage([osv_scan.Lockfile(path)], osv_scan.read_report(report))
    assert (reported or "missing") in str(error.value)


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("uv.lock", UV + 'dependencies=[{name="demo",future="hidden"}]', "future"),
        ("Cargo.lock", CARGO + '[future]\nname="hidden"', "future"),
        ("Cargo.lock", CARGO + '[[patch.unused]]\nname="hidden"\nversion="2"', "patch.unused"),
        ("Cargo.lock", CARGO + '[root]\nname="hidden"\nversion="2"', "root"),
        ("Cargo.lock", CARGO + '[metadata]\nchecksum="hidden"', "metadata"),
        ("Cargo.lock", CARGO + 'replace="hidden 2"', "replace"),
        ("Cargo.lock", CARGO.replace("version=4", "version=5"), "version"),
        ("Cargo.lock", CARGO + '[[package]]\nname="hidden"', "hidden"),
        ("Cargo.lock", CARGO + '[[package]]\nname="lib"\nversion="1"\nfuture=[]', "future"),
        ("uv.lock", UV + '[[package]]\nname="hidden"\nversion="2"', "source"),
        ("uv.lock", UV + 'future=[{name="hidden"}]', "future"),
        ("uv.lock", UV + '[package.metadata]\nfuture=[{name="hidden"}]', "future"),
        ("uv.lock", UV + '[future]\nname="hidden"', "future"),
        ("uv.lock", UV + '[[distribution]]\nname="hidden"\nversion="2"', "distribution"),
        ("uv.lock", UV.replace("version=1", "version=2"), "version"),
        ("uv.lock", UV + '[[package]]\nname="hidden"\nsource={editable="."}', "hidden"),
        (
            "uv.lock",
            UV + '[[package]]\nname="hidden"\nsource={registry="https://pypi.org/simple"}',
            "hidden",
        ),
        ("uv.lock", UV + "[manifest]\nfuture=[]", "future"),
        ("uv.lock", UV + '[package.metadata]\nrequires-dist=[{name="demo",future="x"}]', "future"),
        (
            "uv.lock",
            UV
            + '[[package]]\nname="lib"\nversion="1"\nsource={virtual="."}\nsdist={url="https://example.org/lib.zip"}',
            "lib",
        ),
        (
            "uv.lock",
            UV
            + '[[package]]\nname="lib"\nversion="1"\nsource={virtual="."}\nwheels=[{url="https://example.org/lib.whl"}]',
            "lib",
        ),
        ("uv.lock", UV + '[[package]]\nname="lib"\nversion="1"\nsource={future="."}', "future"),
        (
            "uv.lock",
            UV
            + '[[package]]\nname="lib"\nversion="1"\nsource={virtual=".",registry="https://pypi.org/simple"}',
            "source",
        ),
    ],
)
def test_unread_toml_sections(tmp_path: Path, name: str, content: str, reason: str) -> None:
    """Identify unsupported records and missing release fields."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(name)}.*{re.escape(reason)}"):
        osv_scan.expected_pins([osv_scan.Lockfile(path)])


@pytest.mark.parametrize(
    "source",
    [
        'editable="."',
        'editable="lib"',
        'directory="lib"',
        'virtual="lib"',
        'registry="https://pypi.org/simple/"',
        'registry="https://example.org/simple"',
        'url="https://example.org/lib.zip",subdirectory="src"',
        'git="https://example.org/lib#abc"',
        'path="dist/lib.whl"',
    ],
)
def test_uv_source_requires_release(tmp_path: Path, source: str) -> None:
    """Every source except the virtual dot root must match by name and version."""
    path = tmp_path / "uv.lock"
    path.write_text(UV + f'[[package]]\nname="lib"\nversion="2"\nsource={{{source}}}')
    locks = [osv_scan.Lockfile(path)]
    results = {path: [osv_scan.Package("demo", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match="missing packages.*lib"):
        osv_scan.require_coverage(locks, results)
    results[path].append(osv_scan.Package("lib", "2", (), "PyPI"))
    osv_scan.require_coverage(locks, results)


WORKSPACE = {
    "": {"workspaces": ["apps/*"]},
    "apps/demo": {"version": "1"},
    "node_modules/demo": {"link": True, "resolved": "apps/demo"},
}
PROJECT = {"type": "Project", "dependencies": {"Other": "[2]"}}
TARGETS = {
    "net8.0": {"App": PROJECT, "Demo": {"requested": "[2]", "resolved": "1"}},
    "net9.0": {"demo": {"resolved": "1", "dependencies": {"Other": "2"}}},
}


@pytest.mark.parametrize(
    ("name", "content", "ecosystem"),
    [
        (
            "Cargo.lock",
            CARGO
            + '[[package]]\nname="demo"\nversion="1"\nsource="git+https://example.org/lib#abc"',
            "crates.io",
        ),
        ("uv.lock", UV + '[[package]]\nname="Demo"\nversion="1"\nsource={directory="lib"}', "PyPI"),
        (
            "packages.lock.json",
            json.dumps(
                NUGET
                | {
                    "dependencies": {
                        "net8": {"Demo": {"resolved": "1"}},
                        "net9": {"demo": {"resolved": "1"}},
                    }
                }
            ),
            "NuGet",
        ),
        (
            "package-lock.json",
            json.dumps(
                {
                    "lockfileVersion": 2,
                    "packages": NPM["packages"]
                    | {"node_modules/lib/node_modules/demo": {"version": "1"}},
                    "dependencies": {"demo": {"version": "1", "requires": {"other": "2.0.0"}}},
                }
            ),
            "npm",
        ),
    ],
)
def test_structured_sets(tmp_path: Path, name: str, content: str, ecosystem: str) -> None:
    """Collapse repeat installs on either side while checking every ecosystem and extra pin."""
    path = tmp_path / name
    path.write_text(content)
    locks = [osv_scan.Lockfile(path)]
    demo = osv_scan.Package("demo", "1", (), ecosystem)
    for count in (1, 3):
        osv_scan.require_coverage(locks, {path: [demo] * count})
    with pytest.raises(osv_scan.ScanError, match="unexpected packages.*demo"):
        osv_scan.require_coverage(
            locks, {path: [demo, osv_scan.Package("demo", "2", (), ecosystem)]}
        )
    with pytest.raises(osv_scan.ScanError, match="demo.*ecosystem"):
        osv_scan.require_coverage(locks, {path: [demo, osv_scan.Package("demo", "1", (), "Go")]})


@pytest.mark.parametrize("version", ["", None])
def test_commit_only_report_names_release(tmp_path: Path, version: str | None) -> None:
    """A commit cannot stand in for the declared release."""
    path = tmp_path / "package-lock.json"
    path.write_text(json.dumps(NPM))
    package = {"name": "demo", "ecosystem": "npm", "commit": "abc"}
    if version is not None:
        package["version"] = version
    report = tmp_path / "report.json"
    source = {"source": {"path": str(path)}, "packages": [{"package": package}]}
    report.write_text(json.dumps({"results": [source]}))
    with pytest.raises(osv_scan.ScanError, match="demo.*version"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], osv_scan.read_report(report))


def test_nuget_project_identity(tmp_path: Path) -> None:
    """An empty version must match exactly the local Project, never a resolved dependency."""
    path = tmp_path / "packages.lock.json"
    path.write_text(json.dumps(NUGET | {"dependencies": TARGETS}))
    locks = [osv_scan.Lockfile(path)]
    demo = osv_scan.Package("demo", "1", (), "NuGet")
    app = osv_scan.Package("App", "", (), "NuGet")
    osv_scan.require_coverage(locks, {path: [demo, app]})
    with pytest.raises(osv_scan.ScanError, match="missing packages.*app"):
        osv_scan.require_coverage(locks, {path: [demo]})
    with pytest.raises(osv_scan.ScanError, match="missing packages.*demo"):
        osv_scan.require_coverage(locks, {path: [app, osv_scan.Package("demo", "", (), "NuGet")]})
    path.write_text(
        json.dumps(NUGET | {"dependencies": {"net8": {"App": PROJECT | {"resolved": "2"}}}})
    )
    with pytest.raises(osv_scan.ScanError, match="missing packages.*app.*2"):
        osv_scan.require_coverage(locks, {path: [app]})


@pytest.mark.parametrize(
    "resolved",
    ["git+https://example.org/demo#abc", "file:dist/demo.tgz", "https://example.org/archive.tgz"],
)
def test_npm_remote_release(tmp_path: Path, resolved: str) -> None:
    """A remote artifact needs the same npm identity as a registry release."""
    path = tmp_path / "package-lock.json"
    entry = {"version": "1", "resolved": resolved}
    path.write_text(json.dumps(NPM | {"packages": {"node_modules/demo": entry}}))
    locks = [osv_scan.Lockfile(path)]
    osv_scan.require_coverage(locks, {path: [osv_scan.Package("demo", "1", (), "npm")]})
    with pytest.raises(osv_scan.ScanError, match="demo.*ecosystem.*GIT"):
        osv_scan.require_coverage(locks, {path: [osv_scan.Package("demo", "1", (), "GIT")]})


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"lockfileVersion": 1, "dependencies": {"demo": {"version": "npm:broken"}}}, "version"),
        (NPM | {"requires": {"hidden": "1.0.0"}}, "requires"),
        (NPM | {"packages": {"": {"link": True}}}, "link"),
        (NPM | {"packages": {"": {"future": {"hidden": "1.0.0"}}}}, "future"),
        (
            {
                "lockfileVersion": 1,
                "dependencies": {"demo": {"version": "1", "future": {"hidden": "1.0.0"}}},
            },
            "future",
        ),
        (NPM | {"future": {"hidden": "1"}}, "future"),
        (
            NPM | {"lockfileVersion": 2, "dependencies": {"hidden": {"version": "2"}}},
            "dependencies",
        ),
        (NPM | {"dependencies": {"hidden": {"version": "2"}}}, "dependencies"),
        (NPM | {"lockfileVersion": 1}, "packages"),
        (NPM | {"lockfileVersion": 2}, "dependencies"),
        ({"lockfileVersion": 3, "dependencies": {}}, "dependencies"),
        (
            NPM | {"packages": {"": {"version": "1", "resolved": "https://example.org/demo"}}},
            "resolved",
        ),
        (
            NPM
            | {
                "packages": WORKSPACE
                | {"node_modules/demo": {"link": True, "resolved": "apps/demo", "version": "2"}}
            },
            "version",
        ),
        (
            NPM
            | {
                "packages": {
                    "node_modules/demo": {"link": True, "resolved": "https://example.org/demo"}
                }
            },
            "link",
        ),
        (
            {
                "lockfileVersion": 2,
                "packages": WORKSPACE,
                "dependencies": {"demo": {"version": "file:apps/other"}},
            },
            "version",
        ),
        (
            NPM
            | {
                "packages": WORKSPACE
                | {"apps/demo": {"version": "1", "resolved": "https://example.org/demo"}}
            },
            "link",
        ),
        (
            NPM | {"packages": WORKSPACE | {"apps/demo": {"link": True, "resolved": "apps/demo"}}},
            "link",
        ),
        ({"dependencies": {}}, "lockfileVersion"),
        *[
            (NPM | {"lockfileVersion": value}, "lockfileVersion")
            for value in (0, 4, True, 2.0, "3")
        ],
        *[
            (NPM | {"packages": {"node_modules/demo": entry}}, reason)
            for entry, reason in [
                ({"link": True, "resolved": "packages/demo"}, "link"),
                ({"version": "git+ssh://example.org/demo"}, "version"),
                ({"version": "file:demo.tgz"}, "version"),
                ({"version": "npm:demo@1"}, "version"),
                ({"name": "demo"}, "demo"),
            ]
        ],
        ({"lockfileVersion": 1, "dependencies": {"demo": {"version": "npm:alias@^2"}}}, "version"),
        (
            {
                "lockfileVersion": 1,
                "dependencies": {"demo": {"version": "https://example.org/a.tgz"}},
            },
            "version",
        ),
        ({"lockfileVersion": 1, "dependencies": {"demo": {"link": True, "version": "1"}}}, "link"),
    ],
)
def test_npm_refusals(tmp_path: Path, data: dict, reason: str) -> None:
    """Fail closed on ambiguous maps, unsupported sources and incomplete package entries."""
    path = tmp_path / "package-lock.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=rf"package-lock\.json.*{reason}"):
        osv_scan.expected_pins([osv_scan.Lockfile(path)])


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (
            {"version": 1, "dependencies": {"net8.0": {"Demo": {"resolved": "1", "future": {}}}}},
            "future",
        ),
        (NUGET | {"future": {}}, "future"),
        ({"dependencies": {}}, "version"),
        *[(NUGET | {"version": value}, "version") for value in (0, 3, 4, True, 1.0, "1")],
        ({"version": 3, "net9.0": {"framework": "net9.0", "dependencies": {}}}, "version"),
        (
            {"version": 1, "dependencies": {"net8.0": {"Demo": {"type": "Transitive"}}}},
            "Demo.*resolved",
        ),
        (
            NUGET | {"dependencies": {"net8": {"App": {"type": "Project", "contentHash": "abc"}}}},
            "App.*resolved",
        ),
    ],
)
def test_nuget_refusals(tmp_path: Path, data: dict, reason: str) -> None:
    """Reject unsupported layouts and versionless registry dependencies."""
    path = tmp_path / "packages.lock.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=rf"packages\.lock\.json.*{reason}"):
        osv_scan.expected_pins([osv_scan.Lockfile(path)])


def test_no_extra_scanner_sources(tmp_path: Path) -> None:
    """A package from an unlisted source has no independently verified ecosystem."""
    path = tmp_path / "requirements.txt"
    path.write_text("demo==1\n", encoding="utf-8")
    report = tmp_path / "report.json"
    sources = [
        {
            "source": {"path": str(path)},
            "packages": [{"package": {"name": "demo", "version": "1", "ecosystem": "PyPI"}}],
        },
        {
            "source": {"path": str(tmp_path / "other.lock")},
            "packages": [{"package": {"name": "hidden", "version": "1", "ecosystem": "Go"}}],
        },
    ]
    report.write_text(json.dumps({"results": sources}), encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=r"other\.lock.*hidden.*Go"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], osv_scan.read_report(report))


def test_unambiguous_scanner_ecosystem(tmp_path: Path) -> None:
    """A second ecosystem key must not overwrite the first."""
    report = tmp_path / "report.json"
    report.write_text(
        '{"results":[{"source":{"path":"uv.lock"},"packages":[{"package":'
        '{"name":"demo","version":"1","ecosystem":"Go","ecosystem":"PyPI"}}]}]}',
        encoding="utf-8",
    )
    with pytest.raises(osv_scan.ScanError, match="duplicate JSON field"):
        osv_scan.read_report(report)


def test_listed_tracked_unsupported_lock(checkout: Tree) -> None:
    """Listing an unsupported tracked file cannot make a partial scan pass."""
    checkout.write({"web/yarn.lock": 'demo@1:\n  version "1"\n'})
    checkout.git("add", "web/yarn.lock")
    locks = ["requirements/tools.txt", "web/yarn.lock"]
    with pytest.raises(osv_scan.ScanError, match=r"web/yarn\.lock: unsupported.*yarn\.lock"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)


def test_empty_list_names_omitted_locks(checkout: Tree) -> None:
    """Name omissions even when the caller supplied an empty array."""
    with pytest.raises(osv_scan.ScanError, match=r"unlisted.*requirements/tools\.txt"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), [], TODAY)


def test_empty_list_without_tracked_locks(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty checkout still needs at least one explicit scan target."""
    tree.git("init")
    monkeypatch.chdir(tree.root)
    with pytest.raises(osv_scan.ScanError, match="expected 1 to"):
        osv_scan.scan(stub(tree.root), tree.root, Path("absent.toml"), [], TODAY)


def test_tracked_lock_names_and_vendored_paths(checkout: Tree) -> None:
    """Report every omission, keeping embedded newlines inside a single Git path."""
    paths = (
        "vendor/lib/Cargo.lock",
        "third_party/app/package-lock.json",
        "nested/Pipfile.lock",
        "composer.lock",
        "npm-shrinkwrap.json",
        "packages.lock.json",
        "uv.lock",
        "pdm.lock",
        "pylock.toml",
        "pylock.dev.toml",
        "app/requirements.txt",
        "app/requirements-dev.txt",
        "app/requirements/test group/linux.txt",
        "line\nbreak/poetry.lock",
    )
    checkout.write(dict.fromkeys(paths, "planted"))
    checkout.git("add", "--", *paths)
    locks = ["requirements.txt:requirements/tools.txt"]
    with pytest.raises(osv_scan.ScanError, match="unlisted") as caught:
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)
    for path in paths:
        assert repr(path) in str(caught.value)


def test_tracked_file_limit_and_non_locks(checkout: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count all tracked paths, excluding untracked locks and unpinned inputs from coverage."""
    checkout.write({"requirements/tools.in": "certifi", "notes.txt": "", "poetry.lock": ""})
    checkout.git("add", "requirements/tools.in", "notes.txt")
    scanner = stub(checkout.root)
    locks = ["requirements.txt:requirements/tools.txt"]
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_FILES", 3, raising=False)
    assert osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY) == 0
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_FILES", 2)
    with pytest.raises(osv_scan.ScanError, match="3 tracked files.*2"):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY)


def test_git_listing_size_limit(checkout: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Include the NUL terminator in the byte budget and never accept a truncated list."""
    size = len(b"requirements/tools.txt\0")
    scanner = stub(checkout.root)
    locks = ["requirements.txt:requirements/tools.txt"]
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_BYTES", size, raising=False)
    assert osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY) == 0
    monkeypatch.setattr(osv_scan, "MAX_TRACKED_BYTES", size - 1)
    with pytest.raises(osv_scan.ScanError, match="git ls-files.*bytes"):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY)


def test_missing_repository_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Failure to enumerate the checkout cannot yield a passing scan."""
    monkeypatch.chdir(tmp_path)
    lock(tmp_path, "requirements.txt", "2026.10.19")
    with pytest.raises(osv_scan.ScanError, match="git ls-files"):
        osv_scan.scan(stub(tmp_path), tmp_path, Path("absent.toml"), ["requirements.txt"], TODAY)


def test_all_listed_files_are_scanned(tmp_path: Path) -> None:
    first = lock(tmp_path, "first lock.txt", "2026.10.19")
    second = lock(tmp_path, "second.txt", "2026.10.19")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", first, second) == 0


@pytest.mark.parametrize(
    ("name", "parser"), [("dev-requirements.txt", ""), ("custom.lock", "requirements.txt")]
)
def test_mixed_requirements_missing_package(tmp_path: Path, name: str, parser: str) -> None:
    """A clean pin and a certifi result in another file cannot hide a skipped pin."""
    mixed = tmp_path / name
    mixed.write_text("clean==1\ncertifi==2026.7.22\n", encoding="utf-8")
    other = lock(tmp_path, "requirements.txt", "2026.10.19")
    results = {
        mixed: [osv_scan.Package("clean", "1", (), "PyPI")],
        other: [osv_scan.Package("certifi", "2026.10.19", (), "PyPI")],
    }
    with pytest.raises(osv_scan.ScanError, match=rf"{name}.*certifi"):
        locks = [osv_scan.Lockfile(mixed, parser), osv_scan.Lockfile(other)]
        osv_scan.require_coverage(locks, results)


def test_requirements_paths_share_discovery_and_parsing(checkout: Tree) -> None:
    """Discover each path and check its version even without a parser prefix."""
    names = ("dev-requirements.txt", "requirements-dev.txt", "requirements/x.txt")
    checkout.write(dict.fromkeys(names, "demo==1\n"))
    checkout.git("add", "--", *names)
    with pytest.raises(osv_scan.ScanError, match="unlisted") as caught:
        osv_scan.require_listed_locks([osv_scan.Lockfile(checkout.root / "requirements/tools.txt")])
    for name in names:
        assert name in str(caught.value)
        path = checkout.root / name
        assert osv_scan.lock_format(osv_scan.Lockfile(path)) == "requirements.txt"
        assert osv_scan.Lockfile(path).argument() == f"requirements.txt:{path}"
        with pytest.raises(osv_scan.ScanError, match="demo"):
            osv_scan.require_coverage(
                [osv_scan.Lockfile(path)], {path: [osv_scan.Package("demo", "2", (), "PyPI")]}
            )


@pytest.mark.parametrize(
    "line",
    [
        "--requirement deps.txt",
        "-r deps.txt",
        "-c constraints.txt",
        "-e ./local",
        "--index-url https://example.invalid",
        "--require-hashes",
        "--hash=sha256:abcd",
        "foo (==2)",
        "foo>=2",
        "https://example.invalid/foo.whl",
        "./local",
        "foo==2 ; os_name == '${NAME}'",
        "foo==2 \\",
        "foo==2 \\\n    --hash=bad",
        "foo==2 \\\nbar==3",
        "foo==2\\\n--hash=sha256:abcd",
    ],
)
def test_refuse_before_extraction(checkout: Tree, line: str) -> None:
    """Reject options and malformed continuations before the scanner can follow includes."""
    checkout.write({"requirements/tools.txt": f"clean==1\n{line}\n"})
    number = 3 if "\n" in line else 2
    with pytest.raises(osv_scan.ScanError, match=rf"tools\.txt:{number}: unsupported requirement"):
        osv_scan.scan(
            Path("missing-scanner"),
            checkout.root,
            Path("absent.toml"),
            ["requirements.txt:requirements/tools.txt"],
            TODAY,
        )


@pytest.mark.parametrize(
    "separator", ["\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
)
def test_non_lf_requirement_break(tmp_path: Path, separator: str) -> None:
    """Check physical lines before a comment can hide a second pin."""
    path = tmp_path / "requirements.txt"
    suffix = "" if separator == "\r\n" else "certifi==2026.7.22\n"
    path.write_bytes(f"clean==1\n# comment{separator}{suffix}".encode())
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:2: .*LF"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("Cargo.lock", '[[package]]\nname="clean"\r\nversion="1"\n'),
        ("package-lock.json", '{\n"packages":[{"name":"clean","version":"1"}]\r}'),
    ],
)
def test_non_lf_structured_lock(tmp_path: Path, name: str, content: str) -> None:
    """Refuse non-LF separators even when the TOML or JSON reader accepts them."""
    path = tmp_path / name
    path.write_bytes(content.encode())
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(name)}:2: .*LF"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_included_requirements_cannot_hide_behind_clean_pin(tmp_path: Path) -> None:
    """Even a matching report for the first pin cannot cover an ignored include."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\n--requirement deps.txt\n", encoding="utf-8")
    (tmp_path / "deps.txt").write_text("certifi==2026.7.22\n", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=r"requirements\.txt:2: unsupported requirement"):
        osv_scan.require_coverage(
            [osv_scan.Lockfile(path)], {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
        )


@pytest.mark.parametrize(
    ("pins", "reported"),
    [
        (["1", "2"], ["2"]),
        (["1"], ["1.0"]),
        (["1"], ["1", "2"]),
        (["1"], ["1", "1"]),
        (["1", "1"], ["1"]),
        (["1", "1"], ["1", "1"]),
    ],
)
def test_exact_pin_multiset(tmp_path: Path, pins: list[str], reported: list[str]) -> None:
    """Require distinct exact versions in both directions after name normalization."""
    path = tmp_path / "requirements.txt"
    locks = [osv_scan.Lockfile(path)]
    path.write_text("Demo_Pkg[a,b]==1 ; python_version < '3.12'\ndemo.pkg==2\n", encoding="utf-8")
    both = [osv_scan.Package("demo-pkg", v, (), "PyPI") for v in ("2", "1")]
    osv_scan.require_coverage(locks, {path: both})
    path.write_text("".join(f"Demo_Pkg=={v}\n" for v in pins), encoding="utf-8")
    packages = [osv_scan.Package("demo-pkg", v, (), "PyPI") for v in reported]
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*demo-pkg"):
        osv_scan.require_coverage(locks, {path: packages})


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("Cargo.lock", CARGO),
        ("uv.lock", UV),
        ("package-lock.json", json.dumps(NPM)),
        ("packages.lock.json", json.dumps(NUGET)),
    ],
)
def test_structured_versions(tmp_path: Path, name: str, content: str) -> None:
    """A correct name cannot compensate for a different version in any supported format."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    locks = [osv_scan.Lockfile(path)]
    osv_scan.require_coverage(
        locks, {path: [osv_scan.Package("demo", "1", (), osv_scan.SUPPORTED_LOCKS[name])]}
    )
    with pytest.raises(osv_scan.ScanError, match=rf"{name}.*demo.*1"):
        osv_scan.require_coverage(
            locks, {path: [osv_scan.Package("demo", "2", (), osv_scan.SUPPORTED_LOCKS[name])]}
        )


def test_missing_source_names_the_pin(tmp_path: Path) -> None:
    """Include the missing declaration even for a wholly absent result."""
    path = lock(tmp_path, "requirements.txt", "2026.7.22")
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*certifi"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], {})


def test_requirements_normalization(tmp_path: Path) -> None:
    """Match normalized names, extras, comments and uv's continued hashes."""
    path = tmp_path / "requirements.txt"
    path.write_text(
        "\n  # comment\nFoo._-Bar[extra]==1 \\\n    --hash=sha256:abcd\nother == 2  # via foo\n",
        encoding="utf-8",
    )
    packages = [
        osv_scan.Package("foo-bar", "1", (), "PyPI"),
        osv_scan.Package("OTHER", "2", (), "PyPI"),
    ]
    osv_scan.require_coverage([osv_scan.Lockfile(path)], {path: packages})


def test_conditional_pin_is_required(tmp_path: Path) -> None:
    """The repository's Windows-only dependency needs coverage on Linux too."""
    path = tmp_path / "requirements.txt"
    path.write_text("clean==1\ncolorama==0.4.6 ; sys_platform == 'win32'\n", encoding="utf-8")
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*colorama"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)
    results[path].append(osv_scan.Package("colorama", "0.4.6", (), "PyPI"))
    osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    "line", ["./local", "foo @ https://example.invalid", "foo==1 ; broken marker", "foo==1 ???"]
)
def test_unreadable_requirement_refused(tmp_path: Path, line: str) -> None:
    """Unrecognized syntax must fail even when the name was reported."""
    path = tmp_path / "requirements.txt"
    path.write_text(f"foo==1\n{line}\n", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match="requirements.txt:2"):
        results = {path: [osv_scan.Package("foo", "1", (), "PyPI")]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (
            "uv.lock",
            UV
            + '[[package]]\nname="missed"\nversion="1"\nsource={registry="https://pypi.org/simple"}',
        ),
        ("Cargo.lock", CARGO + '[[package]]\nname="missed"\nversion="1"'),
        (
            "package-lock.json",
            json.dumps(
                NPM | {"packages": {"": {}, "node_modules/@scope/missed": {"version": "1"}}}
            ),
        ),
        ("packages.lock.json", json.dumps(NUGET).replace("Demo", "missed")),
        (
            "package-lock.json",
            '{"lockfileVersion":1,"dependencies":{"foo":{"version":"1","dependencies":{"missed":{"version":"1"}}}}}',
        ),
    ],
)
def test_structured_lock_missing_package(tmp_path: Path, name: str, content: str) -> None:
    """Read package pins independently from standard TOML and JSON lock tables."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=rf"{name}.*missed"):
        results = {path: [osv_scan.Package("foo", "1", (), osv_scan.SUPPORTED_LOCKS[name])]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


@pytest.mark.parametrize(
    ("name", "prefix"), [("yarn.lock", ""), ("requirements.txt", "yarn.lock:")]
)
def test_unsupported_lock_format(tmp_path: Path, name: str, prefix: str) -> None:
    """One clean result cannot establish coverage without an independent parser."""
    path = tmp_path / name
    path.write_bytes(b'clean@1:\n  version "1"\nmissed@2:\n  version "2"\n')
    lockfile = osv_scan.Lockfile.parse(f"{prefix}{path}")
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match=rf"{re.escape(name)}: unsupported.*yarn\.lock"):
        osv_scan.require_coverage([lockfile], results)


def test_unsupported_parser_with_precomputed_pins(tmp_path: Path) -> None:
    """The report check must also refuse a format missing from precomputed pins."""
    path = tmp_path / "requirements.txt"
    lockfile = osv_scan.Lockfile(path, "pnpm-lock.yaml")
    results = {path: [osv_scan.Package("clean", "1", (), "PyPI")]}
    with pytest.raises(
        osv_scan.ScanError, match=r"requirements\.txt: unsupported.*pnpm-lock\.yaml"
    ):
        osv_scan.require_coverage([lockfile], results, expected={})


@pytest.mark.parametrize("name", ["uv.lock", "package-lock.json"])
def test_malformed_lock_refused(tmp_path: Path, name: str) -> None:
    """An unreadable package table cannot fall back to per-file coverage."""
    path = tmp_path / name
    path.write_text("[", encoding="utf-8")
    with pytest.raises(osv_scan.ScanError, match=name):
        results = {path: [osv_scan.Package("foo", "1", (), "PyPI")]}
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_oversized_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse an over-limit lock instead of checking a prefix."""
    path = lock(tmp_path, "requirements.txt", "1")
    monkeypatch.setattr(osv_scan, "MAX_LOCK_BYTES", 1, raising=False)
    results = {path: [osv_scan.Package("certifi", "1", (), "PyPI")]}
    with pytest.raises(osv_scan.ScanError, match="requirements.txt.*bytes"):
        osv_scan.require_coverage([osv_scan.Lockfile(path)], results)


def test_rc_zero_cannot_hide_a_missing_lock(tmp_path: Path) -> None:
    first = lock(tmp_path, "green.txt", "2026.10.19")
    second = lock(tmp_path, "empty.txt")
    with pytest.raises(osv_scan.ScanError, match="no packages.*empty.txt"):
        scan(stub(tmp_path), tmp_path / "absent.toml", first, second)


def test_rc_one_reports_each_vulnerable_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    red = lock(tmp_path, "red.txt", "2026.7.22")
    assert scan(stub(tmp_path), tmp_path / "absent.toml", red) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "certifi 2026.7.22" in lines[0]
    assert "PYSEC-2026-4320" in lines[0] and "GHSA-6q48-6c7w-9gw2" in lines[0]


def test_zero_exit_with_a_reported_vulnerability_is_refused(tmp_path: Path) -> None:
    red = lock(tmp_path, "red.txt", "2026.7.22")
    with pytest.raises(osv_scan.ScanError, match="exit 0 disagrees"):
        scan(stub(tmp_path, inconsistent=True), tmp_path / "absent.toml", red)


@pytest.mark.parametrize("rc", [127, 128])
def test_scanner_setup_failures_are_refused(tmp_path: Path, rc: int) -> None:
    green = lock(tmp_path, "green.txt", "2026.10.19")
    with pytest.raises(osv_scan.ScanError, match=f"exit {rc}"):
        scan(stub(tmp_path, rc), tmp_path / "absent.toml", green)


def test_unreadable_report_is_refused(tmp_path: Path) -> None:
    green = lock(tmp_path, "green.txt", "2026.10.19")
    with pytest.raises(osv_scan.ScanError, match="JSON"):
        scan(stub(tmp_path, broken=True), tmp_path / "absent.toml", green)


def test_caller_config_is_validated_even_in_direct_scan(tmp_path: Path) -> None:
    config = tmp_path / "osv-scanner.toml"
    config.write_text(ENTRY.replace("category B", "category X"), encoding="utf-8")
    red = lock(tmp_path, "red.txt", "2026.7.22")
    with pytest.raises(osv_scan.ScanError, match="category"):
        scan(tmp_path / "missing-scanner", config, red)


def test_dangling_config_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "osv-scanner.toml"
    config.symlink_to("absent.toml")
    with pytest.raises(osv_scan.ScanError, match="osv-scanner.toml.*dangling symlink"):
        osv_scan.check_config(config, TODAY)


def archive(member: bool = True, *, extra: bytes | None = None) -> bytes:
    """Make a stable ZIP with an optional second advisory."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        if member:
            info = zipfile.ZipInfo("OSV.json")
            info.create_system = 3
            zipped.writestr(info, '{"id":"OSV-1"}')
        if extra is not None:
            zipped.writestr("extra.json", extra)
    return data.getvalue()


def fetch(
    cache: Path,
    data: bytes,
    url: str = URL,
    *,
    hashes: tuple[str, ...] | None = None,
    ecosystems: list[str] | None = None,
) -> list[str]:
    """Serve local bytes and HTTP response headers without network access."""
    calls = []

    def open_database(address: str, *, timeout: float) -> io.BytesIO:
        """Return the requested integrity headers or a correct MD5 by default."""
        assert timeout == 300
        calls.append(address)
        response = io.BytesIO(data)
        response.headers = Message()
        md5 = base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()
        for value in hashes if hashes is not None else (f"md5={md5}",):
            response.headers["X-Goog-Hash"] = value
        return response

    osv_scan.fetch(url, ecosystems or ["npm"], cache, opener=open_database)
    return calls


def test_download_adds_pypi_and_places_readable_zip(tmp_path: Path) -> None:
    data = archive()
    assert fetch(tmp_path, data) == [f"{URL}/PyPI/all.zip", f"{URL}/npm/all.zip"]
    for ecosystem in ("PyPI", "npm"):
        assert (tmp_path / "osv-scalibr" / ecosystem / "all.zip").read_bytes() == data


@pytest.mark.parametrize(
    "hashes",
    [
        ("crc32c=fkoItg==",),
        ("crc32c=fkoItg==", "md5=nc3zg0YWuLGLKJZ0lZ6QXQ=="),
        ("crc32c=fkoItg==, md5=nc3zg0YWuLGLKJZ0lZ6QXQ==",),
    ],
)
def test_storage_hash_forms(tmp_path: Path, hashes: tuple[str, ...]) -> None:
    """Check CRC32C independently computed with crcmod on the fixed ZIP fixture."""
    fetch(tmp_path, archive(), hashes=hashes)


@pytest.mark.parametrize(
    "hashes",
    [
        (),
        ("unknown=x",),
        ("md5=AAAAAAAAAAAAAAAAAAAAAA==",),
        ("crc32c=AAAAAA==", "md5=nc3zg0YWuLGLKJZ0lZ6QXQ=="),
        ("crc32c=fkoItg==, md5=bad",),
    ],
)
def test_bad_storage_hash(tmp_path: Path, hashes: tuple[str, ...]) -> None:
    """Missing or mismatched checksums must stop publication."""
    with pytest.raises(osv_scan.ScanError, match="PyPI.*x-goog-hash"):
        fetch(tmp_path, archive(), hashes=hashes)
    assert not (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").exists()


@pytest.mark.parametrize(
    "bad",
    [
        b"{",
        b"[]",
        b"{}",
        b'{"id":""}',
        b'{"id":" "}',
        b'{"id":3}',
        b'{"id":"x","v":NaN}',
        b'{"id":"x","id":"y"}',
    ],
)
def test_bad_second_advisory(tmp_path: Path, bad: bytes) -> None:
    """A usable first advisory must not conceal a malformed second one."""
    fetch(tmp_path, archive())
    with pytest.raises(osv_scan.ScanError, match="PyPI.*extra.json"):
        fetch(tmp_path, archive(extra=bad))
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == archive()


@pytest.mark.parametrize(
    ("fields", "location"),
    [
        ({"affected": {}}, "affected"),
        ({"aliases": "CVE-2026-1234"}, "aliases"),
        ({"aliases": [None]}, "aliases[0]"),
        ({"extra": 1}, "extra"),
        ({"summary": "\ud800"}, "summary"),
        ({"database_specific": {"rank": "overflow"}}, "database_specific.rank"),
        ({"database_specific": {"rank": 10**400}}, "database_specific.rank"),
        (
            {"affected": [{"ranges": [{"database_specific": []}]}]},
            "affected[0].ranges[0].database_specific",
        ),
        (
            {"affected": [{"ranges": [{"events": [{"lastAffected": "1"}]}]}]},
            "affected[0].ranges[0].events[0].lastAffected",
        ),
        ({"schemaVersion": "1.7.0"}, "schemaVersion"),
        ({"modified": "yesterday"}, "modified"),
        ({"published": "2026-02-30T00:00:00Z"}, "published"),
        ({"withdrawn": 123}, "withdrawn"),
        ({"affected": [{"package": {"name": []}}]}, "affected[0].package.name"),
        ({"affected": [{"versions": [3]}]}, "affected[0].versions[0]"),
        ({"affected": [{"ecosystem_specific": []}]}, "affected[0].ecosystem_specific"),
        ({"affected": [{"ranges": [{"events": ["1"]}]}]}, "affected[0].ranges[0].events[0]"),
        (
            {"affected": [{"ranges": [{"events": [{"fixed": 2}]}]}]},
            "affected[0].ranges[0].events[0].fixed",
        ),
        ({"affected": [{"ranges": [{"type": "semver"}]}]}, "affected[0].ranges[0].type"),
        ({"affected": [{"severity": [{"source": "other"}]}]}, "affected[0].severity[0].source"),
        ({"severity": [{"score": 5}]}, "severity[0].score"),
        ({"severity": [{"type": True}]}, "severity[0].type"),
        ({"references": [{"url": {}}]}, "references[0].url"),
        ({"references": [{"type": 2**31}]}, "references[0].type"),
        ({"credits": [{"contact": [False]}]}, "credits[0].contact[0]"),
        ({"credits": [{"unknown": None}]}, "credits[0].unknown"),
        ({"database_specific": "metadata"}, "database_specific"),
    ],
)
def test_advisory_schema(tmp_path: Path, fields: dict, location: str) -> None:
    """Reject a bad second member by filename and field path before replacing the cache."""
    good = archive(extra=json.dumps(sample_advisory()).encode())
    fetch(tmp_path, good)
    with pytest.raises(osv_scan.ScanError, match=rf"PyPI.*extra\.json.*{re.escape(location)}"):
        payload = json.dumps({"id": "OSV-1"} | fields).replace('"overflow"', "1e999")
        fetch(tmp_path, archive(extra=payload.encode()))
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == good


def sample_advisory() -> dict:
    """Exercise all nested message types, enum forms and free metadata fields."""
    severity = [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N", "source": "NVD"}]
    metadata = {"reviewed": True, "extra": [None, {"score": 4.5}]}
    affected = {
        "package": {"name": "demo", "ecosystem": "PyPI", "purl": "pkg:pypi/demo"},
        "ranges": [
            {
                "type": "ECOSYSTEM",
                "events": [{"introduced": "0"}, {"fixed": "2"}],
                "database_specific": metadata,
            }
        ],
        "versions": ["1"],
        "severity": severity,
        "ecosystem_specific": metadata,
        "database_specific": metadata,
    }
    advisory = {
        "id": "OSV-1",
        "schema_version": "1.7.0",
        "aliases": ["CVE-2026-1234"],
        "published": "2026-02-28T15:00:00+01:00",
        "modified": "2026-03-01T10:11:12.123456789Z",
        "affected": [affected],
        "severity": severity,
        "database_specific": metadata,
        "references": [{"type": "WEB", "url": "https://example.invalid"}],
        "credits": [{"type": 2, "name": "Finder", "contact": ["user@example.invalid"]}],
    }
    return advisory


def test_corrupt_member(tmp_path: Path) -> None:
    """Recompute the download checksum but leave the second ZIP member's CRC stale."""
    broken = archive(extra=b'{"id":"OSV-2"}').replace(b"OSV-2", b"OSV-3")
    with pytest.raises(osv_scan.ScanError, match="PyPI.*extra.json"):
        fetch(tmp_path, broken)


def test_member_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept one member at the limit and refuse a second one."""
    monkeypatch.setattr(osv_scan, "MAX_MEMBERS", 1, raising=False)
    fetch(tmp_path, archive())
    with pytest.raises(osv_scan.ScanError, match="members"):
        fetch(tmp_path, archive(extra=b'{"id":"OSV-2"}'))


def test_member_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept an exact size and reject a member above the uncompressed limit."""
    monkeypatch.setattr(osv_scan, "MAX_MEMBER_BYTES", len(b'{"id":"OSV-1"}'), raising=False)
    fetch(tmp_path, archive())
    monkeypatch.setattr(osv_scan, "MAX_MEMBER_BYTES", 1)
    with pytest.raises(osv_scan.ScanError, match="OSV.json.*bytes"):
        fetch(tmp_path, archive())


def test_unusable_database_ecosystem(tmp_path: Path) -> None:
    """A direct database fetch must reject an unsafe cache path before opening it."""
    with pytest.raises(osv_scan.ScanError, match="ecosystem"):
        osv_scan.fetch_database(URL, "../escape", tmp_path, lambda *a, **kw: io.BytesIO(archive()))
    assert not (tmp_path / "escape").exists()


def test_member_invisible_to_scanner(tmp_path: Path) -> None:
    """OSV's local reader skips members without a .json suffix."""
    data = archive().replace(b"OSV.json", b"OSV.text")
    with pytest.raises(osv_scan.ScanError, match="OSV.text"):
        fetch(tmp_path, data)


def test_compression_unreadable_by_scanner(tmp_path: Path) -> None:
    """Python reads bzip2 ZIP members that the scanner's Go reader skips."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_BZIP2) as zipped:
        zipped.writestr("OSV.json", '{"id":"OSV-1"}')
    with pytest.raises(osv_scan.ScanError, match="OSV.json.*compression"):
        fetch(tmp_path, data.getvalue())


@pytest.fixture
def offline_scanner(tmp_path: Path) -> Path:
    """Use a local scanner with a synthetic database and no downloads."""
    binary = shutil.which("osv-scanner")
    if binary is None:
        pytest.skip("local OSV-Scanner unavailable")
    affected = {"package": {"name": "certifi", "ecosystem": "PyPI"}, "versions": ["2026.7.22"]}
    advisory = {"id": "PYSEC-2026-4320", "affected": [affected]}
    fetch(tmp_path, archive(extra=json.dumps(advisory).encode()))
    return Path(binary)


@pytest.mark.parametrize(
    ("name", "content", "ecosystem", "expected"),
    [
        (
            "Cargo.lock",
            CARGO + 'source="registry+https://example.org"\ndependencies=["absent 2"]\n'
            '[metadata]\n"checksum demo 1 (registry+https://example.org)"="abc"',
            "crates.io",
            {"demo"},
        ),
        (
            "uv.lock",
            UV + 'dependencies=[{name="absent", version="2"}]\n'
            'optional-dependencies={dev=[{name="absent"}]}\n'
            'dev-dependencies={extra=[{name="absent"}]}\n'
            '[package.metadata]\nrequires-dist=[{name="absent",specifier="==2",index="https://example.org"}]\n'
            'requires-dev={dev=[{name="absent",editable="lib"}]}\n'
            '[[package]]\nname="root"\nversion="1"\nsource={virtual="."}\n'
            '[[package]]\nname="member"\nversion="2"\nsource={editable="."}\n'
            '[[package]]\nname="local"\nversion="3"\nsource={directory="lib"}\n'
            '[manifest]\nmembers=["member"]\nconstraints=[{name="absent"}]\n'
            'requirements=[{name="absent"}]\noverrides=[{name="demo",specifier="==2"}]\n'
            'dependency-groups={dev=[{name="absent"}]}\nbuild-constraints=[{name="tool"}]\n'
            'dependency-metadata=[{name="tool",version="2"}]',
            "PyPI",
            {"demo", "member", "local"},
        ),
        (
            "package-lock.json",
            json.dumps(
                NPM
                | {
                    "packages": WORKSPACE
                    | {
                        "node_modules/lib": {
                            "version": "2.0.0",
                            "workspaces": ["apps/*"],
                            "bundleDependencies": ["other"],
                            "acceptDependencies": {"other": "1.0.0"},
                            "peerDependencies": {"other": "1.0.0"},
                            "peerDependenciesMeta": {"other": {"optional": True}},
                            "dependencies": {"demo": "3.0.0"},
                            "optionalDependencies": {"absent": "4.0.0"},
                            "devDependencies": {"other": "1.0.0"},
                        }
                    }
                }
            ),
            "npm",
            {"demo", "lib"},
        ),
        (
            "package-lock.json",
            json.dumps(
                {
                    "lockfileVersion": 2,
                    "packages": WORKSPACE,
                    "dependencies": {"demo": {"version": "file:apps/demo"}},
                }
            ),
            "npm",
            {"demo"},
        ),
        (
            "packages.lock.json",
            json.dumps(NUGET | {"dependencies": TARGETS}),
            "NuGet",
            {"App", "Demo", "demo"},
        ),
        (
            "Cargo.lock",
            CARGO + 'dependencies=["lib 2.0.0"]\n[[package]]\nname="lib"\nversion="2.0.0"\n'
            'source="registry+https://github.com/rust-lang/crates.io-index"',
            "crates.io",
            {"demo", "lib"},
        ),
        (
            "uv.lock",
            UV + '[[package]]\nname="root"\nsource={virtual="."}\n'
            'dependencies=[{name="demo"}]\n[package.metadata]\nrequires-dist=[{name="demo",specifier="==1"}]',
            "PyPI",
            {"demo"},
        ),
        (
            "package-lock.json",
            json.dumps(
                {
                    "lockfileVersion": 1,
                    "dependencies": {"alias": {"version": "npm:@org/demo@1.2.3"}},
                }
            ),
            "npm",
            {"@org/demo"},
        ),
        (
            "package-lock.json",
            json.dumps(
                {
                    "lockfileVersion": 2,
                    "packages": {
                        "": {"dependencies": {"alias": "npm:demo@1.2.3"}},
                        "node_modules/alias": {
                            "name": "demo",
                            "version": "1.2.3",
                            "resolved": "https://registry.npmjs.org/demo/-/demo-1.2.3.tgz",
                        },
                    },
                    "dependencies": {"alias": {"version": "npm:demo@1.2.3"}},
                }
            ),
            "npm",
            {"demo"},
        ),
        ("package-lock.json", json.dumps(NPM), "npm", {"demo"}),
        ("packages.lock.json", json.dumps(NUGET), "NuGet", {"Demo"}),
        ("packages.lock.json", json.dumps(NUGET | {"version": 2}), "NuGet", {"Demo"}),
        (
            "packages.lock.json",
            json.dumps(
                {
                    "version": 1,
                    "dependencies": {
                        "net8.0": {
                            "Demo": {"resolved": "1", "dependencies": {"Lib": "1.0.0"}},
                            "Lib": {"resolved": "1.0.0", "requested": "[1.0.0]"},
                        },
                        "net9.0": {"Demo": {"resolved": "2"}},
                    },
                }
            ),
            "NuGet",
            {"Demo", "Lib"},
        ),
    ],
)
def test_offline_structured_sources(
    tmp_path: Path,
    offline_scanner: Path,
    name: str,
    content: str,
    ecosystem: str,
    expected: set[str],
) -> None:
    """Compare supported layouts and ecosystems against local offline extraction."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    config = tmp_path / "empty.toml"
    config.write_bytes(b"")
    if ecosystem not in {"PyPI", "npm"}:
        fetch(tmp_path, archive(), ecosystems=[ecosystem])
    locks = [osv_scan.Lockfile(path)]
    rc, results = osv_scan.run_scanner(
        offline_scanner, tmp_path, config, locks, tmp_path / "out.json"
    )
    assert rc == 0
    assert {package.name for package in results[path]} == expected
    osv_scan.require_coverage(locks, results)
    assert {getattr(package, "ecosystem", None) for package in results[path]} == {ecosystem}


def test_offline_npm_gaps(tmp_path: Path, offline_scanner: Path) -> None:
    """A root alone yields no scan and an extracted Git commit has no npm coverage."""
    config = tmp_path / "empty.toml"
    config.write_bytes(b"")
    path = tmp_path / "package-lock.json"
    output = tmp_path / "out.json"
    locks = [osv_scan.Lockfile(path)]
    packages = {"": {"name": "root", "version": "1.0.0"}}
    path.write_text(json.dumps(NPM | {"packages": packages}))
    with pytest.raises(osv_scan.ScanError, match="scanner exit 128"):
        osv_scan.run_scanner(offline_scanner, tmp_path, config, locks, output)
    with pytest.raises(osv_scan.ScanError, match="no packages"):
        osv_scan.require_coverage(locks, {})

    # The scanner needs a GIT database to emit its report for commit-based npm installs.
    database = tmp_path / "osv-scalibr" / "GIT"
    database.mkdir()
    (database / "all.zip").write_bytes(archive())
    packages["node_modules/demo"] = {
        "version": "1.0.0",
        "resolved": "git+https://example.org/org/demo.git#" + "a" * 40,
    }
    path.write_text(json.dumps(NPM | {"packages": packages}))
    rc, results = osv_scan.run_scanner(offline_scanner, tmp_path, config, locks, output)
    assert rc == 0
    with pytest.raises(osv_scan.ScanError, match="ecosystem.*GIT.*expected npm"):
        osv_scan.require_coverage(locks, results)


def test_offline_scanner_expiry(tmp_path: Path, offline_scanner: Path) -> None:
    """Exercise both dates with a local scanner and a synthetic offline advisory."""
    today = datetime.date.today()
    for offset, expected in ((0, 1), (1, 0)):
        day = today + datetime.timedelta(days=offset)
        config = osv_scan.planted_exception(day, dated=True)
        rc, _ = osv_scan.planted_scan(
            offline_scanner, tmp_path, tmp_path, f"day{offset}", osv_scan.RED_VERSION, config
        )
        assert rc == expected


def test_offline_caller_locks(tmp_path: Path, offline_scanner: Path) -> None:
    """Check that the pinned scanner accounts for the caller's universal lock files."""
    locks = [f"requirements.txt:{ROOT}/requirements/{name}" for name in ("tools.txt", "fuzz.txt")]
    assert osv_scan.scan(offline_scanner, tmp_path, tmp_path / "absent.toml", locks, TODAY) == 0


def test_download_requires_https(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="HTTPS"):
        fetch(tmp_path, archive(), "http://example.invalid")


def test_redirect_does_not_reach_another_host() -> None:
    response = io.BytesIO()
    with pytest.raises(osv_scan.ScanError, match="redirect"):
        osv_scan.NoRedirect().redirect_request(None, response, 302, "", {}, "https://example.org")
    assert response.closed


def test_unknown_ecosystem_is_refused(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="ecosystem"):
        osv_scan.fetch(URL, ["unsafe"], tmp_path, opener=pytest.fail)


def test_download_size_limit_accepts_exact_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = archive()
    monkeypatch.setattr(osv_scan, "MAX_DATABASE_BYTES", len(data))
    fetch(tmp_path, data)
    with pytest.raises(osv_scan.ScanError, match="PyPI.*byte"):
        fetch(tmp_path, data + b"x")
    assert (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").read_bytes() == data


def test_download_deadline_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter((0.0, 301.0))
    monkeypatch.setattr(osv_scan.time, "monotonic", lambda: next(ticks))
    with pytest.raises(osv_scan.ScanError, match="PyPI.*deadline"):
        fetch(tmp_path, archive())
    assert not (tmp_path / "osv-scalibr" / "PyPI" / "all.zip").exists()


def test_download_deadline_interrupts_a_read(tmp_path: Path) -> None:
    class BlockedRead(io.BytesIO):
        def read1(self, size: int = -1) -> bytes:
            signal.raise_signal(signal.SIGALRM)
            return b""

    def opener(address: str, *, timeout: float) -> BlockedRead:
        return BlockedRead()

    with pytest.raises(osv_scan.ScanError, match="PyPI.*deadline exceeded"):
        osv_scan.fetch(URL, [], tmp_path, opener=opener)


@pytest.mark.parametrize("data", [b"not a zip", archive(False)], ids=["broken", "empty"])
def test_download_rejects_unusable_archive(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(osv_scan.ScanError, match="PyPI.*ZIP"):
        fetch(tmp_path, data)


def test_planted_self_test_passes(tmp_path: Path) -> None:
    osv_scan.self_test(stub(tmp_path), tmp_path, TODAY)


def test_planted_self_test_refuses_a_red_case_with_rc_zero(tmp_path: Path) -> None:
    with pytest.raises(osv_scan.ScanError, match="planted red"):
        osv_scan.self_test(stub(tmp_path, false_green=True), tmp_path, TODAY)


def test_discovery_includes_all_known_locks(checkout: Tree) -> None:
    """Catch omitted lock names even in mixed Go and Maven projects."""
    manifests = {"pom.xml", "go.mod"}
    names = (osv_scan.KNOWN_LOCKS | {"yarn.lock"}) - manifests
    checkout.write({f"sub/{name}": "" for name in names | manifests})
    checkout.git("add", "sub")
    with pytest.raises(osv_scan.ScanError, match="unlisted.*yarn.lock") as caught:
        osv_scan.require_listed_locks([osv_scan.Lockfile(checkout.root / "requirements/tools.txt")])
    for name in names | manifests:
        assert (f"'sub/{name}'" in str(caught.value)) == (name in names)


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("2026.07.22", "2026.7.22"),
        ("v1.0", "1.0"),
        ("0!1.0", "1.0"),
        ("1.0+cpu", "local"),
        ("1.0rc01", "1.0rc1"),
        ("1.0garbage", "canonical"),
    ],
)
def test_requirement_spelling(tmp_path: Path, version: str, reason: str) -> None:
    """Refuse ambiguous handwritten versions with the offending pin and correction."""
    path = lock(tmp_path, "requirements.txt", version)
    message = rf"requirements.txt:1.*certifi.*{re.escape(version)}.*{re.escape(reason)}"
    with pytest.raises(osv_scan.ScanError, match=message):
        osv_scan.expected_pins([osv_scan.Lockfile(path)])


@pytest.mark.parametrize(
    ("version", "listed"),
    [
        ("2026.7.22.0", "2026.7.22"),
        ("1", "1.0.0"),
        ("0.0", "0"),
        ("2!1.0rc1.post2.dev3", "2!1rc1.post2.dev3"),
    ],
)
def test_versions_only_spelling(
    checkout: Tree, offline_scanner: Path, version: str, listed: str
) -> None:
    """Include every affected record and normalize names before comparing release zeros."""
    path = "requirements/tools.txt"
    checkout.write({path: f"Foo.Bar=={version}\n"})
    package = {"name": "foo_BAR", "ecosystem": "PyPI"}
    affected = [
        {"package": {"name": "other", "ecosystem": "PyPI"}, "versions": [version]},
        {"package": package, "versions": [listed]},
    ]
    advisory = {"id": "TEST-1", "affected": affected}
    fetch(checkout.root, archive(extra=json.dumps(advisory).encode()))
    message = rf"tools.txt.*foo-bar.*{re.escape(version)}.*listed.*{re.escape(listed)}"
    with pytest.raises(osv_scan.ScanError, match=message):
        osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY)


@pytest.mark.parametrize("limit", ["MAX_DATABASE_BYTES", "MAX_MEMBERS", "MAX_MEMBER_BYTES"])
def test_cached_spelling_bounds(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """A cached archive beyond the fetch bounds cannot bypass spelling validation."""
    fetch(checkout.root, archive())
    monkeypatch.setattr(osv_scan, limit, 0)
    with pytest.raises(osv_scan.ScanError, match="bytes|members"):
        osv_scan.scan(
            Path("missing-scanner"),
            checkout.root,
            Path("absent.toml"),
            ["requirements/tools.txt"],
            TODAY,
        )


def synthetic_releases(cache: Path) -> set[tuple[str, str, str]]:
    """Read each unique synthetic ID and its one exact release, excluding ranges."""
    releases = {}
    for ecosystem in ("PyPI", "NuGet", "npm"):
        with zipfile.ZipFile(cache / "osv-scalibr" / ecosystem / "all.zip") as database:
            for member in database.infolist():
                advisory = json.loads(database.read(member))
                ident = advisory["id"]
                assert ident.startswith("SYNTHETIC-") and ident not in releases
                (record,) = advisory["affected"]
                assert "ranges" not in record and record["package"]["ecosystem"] == ecosystem
                (version,) = record["versions"]
                releases[ident] = (ecosystem, record["package"]["name"], version)
    assert len(releases) == 3
    return set(releases.values())


def test_offline_match_isolated(
    checkout: Tree, offline_scanner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove canonical epochs and local projects in one run, then use caller exceptions."""
    checkout.write(
        {
            "requirements/tools.txt": "certifi==2026.7.22\nother==2!1.0rc1.post2.dev3\n",
            "package-lock.json": json.dumps(NPM | {"packages": WORKSPACE}),
            "packages.lock.json": json.dumps(NUGET | {"dependencies": TARGETS}),
        }
    )
    database = checkout.root / "osv-scalibr/PyPI/all.zip"
    fetch(checkout.root, database.read_bytes(), ecosystems=["NuGet"])
    day = datetime.date.today()
    config = checkout.root / "caller.toml"
    config.write_bytes(osv_scan.planted_exception(day + datetime.timedelta(days=1), dated=True))
    original = osv_scan.run_scanner
    calls = []

    def observe(scanner, cache, explicit, locks, output):
        """Check separation, contents, advisory identity and cleanup at the scanner boundary."""
        calls.append(cache)
        assert len(locks) == 3
        if cache != checkout.root:
            assert explicit.read_bytes() == b""
            assert synthetic_releases(cache) == {
                ("PyPI", "certifi", "2026.7.22"),
                ("PyPI", "other", "2!1.0rc1.post2.dev3"),
                ("NuGet", "demo", "1"),
            }
        else:
            assert explicit.read_bytes() == config.read_bytes()
        return original(scanner, cache, explicit, locks, output)

    monkeypatch.setattr(osv_scan, "run_scanner", observe)
    paths = ["requirements/tools.txt", "package-lock.json", "packages.lock.json"]
    assert osv_scan.scan(offline_scanner, checkout.root, config, paths, day) == 0
    assert len(calls) == 2 and not calls[0].exists() and calls[1] == checkout.root


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("listed", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("wrong-id", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("missing-real", "no packages.*second.txt"),
        ("extra-proof", "unexpected packages.*extra"),
        ("exit-zero", "exit 0 disagrees.*proof"),
    ],
)
def test_proof_per_file(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, fault: str, error: str
) -> None:
    """An identical pin in another file or a different release's id cannot supply a match."""
    checkout.write({"requirements/second.txt": "certifi==2026.10.19\n"})
    paths = ["requirements/tools.txt", "requirements/second.txt"]
    scanner = stub(checkout.root)
    original = osv_scan.run_scanner
    calls = []

    def incomplete(binary, cache, config, locks, output):
        """Lose only the second file's evidence, keeping its package in the inventory."""
        calls.append(cache)
        rc, results = original(binary, cache, config, locks, output)
        second = locks[1].path
        if cache == checkout.root:
            if fault == "missing-real":
                del results[second]
        elif fault == "exit-zero":
            rc = 0
        elif fault == "extra-proof":
            results[second].append(osv_scan.Package("extra", "1", (), "PyPI"))
        elif fault in {"listed", "wrong-id"}:
            ids = ("SYNTHETIC-999",) if fault == "wrong-id" else ()
            results[second] = [osv_scan.Package("certifi", "2026.10.19", ids, "PyPI")]
        return rc, results

    monkeypatch.setattr(osv_scan, "run_scanner", incomplete)
    with pytest.raises(osv_scan.ScanError, match=error):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), paths, TODAY)
    assert len(calls) == (2 if fault == "missing-real" else 1)
    assert not calls[0].exists()


@pytest.mark.parametrize(
    "packages",
    [
        {"node_modules/demo": {"version": "1.0.0", "resolved": "file:demo.tgz"}},
        {"apps/demo": {"version": "1.0.0"}},
        {"apps/demo": {"version": "1.0.0", "resolved": "file:demo.tgz"}},
        WORKSPACE
        | {"node_modules/alias": {"name": "demo", "version": "1", "resolved": "file:demo.tgz"}},
    ],
)
def test_offline_unmatched_npm(checkout: Tree, offline_scanner: Path, packages: dict) -> None:
    """A listed local archive or unlinked target still needs its own npm advisory."""
    checkout.write({"package-lock.json": json.dumps(NPM | {"packages": packages})})
    paths = ["requirements/tools.txt", "package-lock.json"]
    with pytest.raises(
        osv_scan.ScanError, match="package-lock.json.*scanner does not match.*demo.*1"
    ):
        osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), paths, TODAY)


@pytest.mark.parametrize(
    "data",
    [
        NPM
        | {"packages": {"apps/demo": {"version": "1", "resolved": "https://example.org/demo.tgz"}}},
        NPM
        | {
            "packages": {
                "apps/node_modules/demo": {"version": "1"},
                "node_modules/demo": {"link": True, "resolved": "apps/node_modules/demo"},
            }
        },
        {
            "lockfileVersion": 2,
            "packages": WORKSPACE,
            "dependencies": {"demo": {"version": "1", "resolved": "https://example.org/demo.tgz"}},
        },
    ],
)
def test_remote_workspace_lookalike(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, data: dict
) -> None:
    """A remote artifact cannot inherit the workspace exemption from its map path."""
    tree.git("init")
    monkeypatch.chdir(tree.root)
    tree.write({"package-lock.json": json.dumps(data)})
    tree.git("add", "package-lock.json")

    def listed(scanner, cache, config, locks, output):
        """List the package without matching the install."""
        return 0, {locks[0].path: [osv_scan.Package("demo", "1", (), "npm")]}

    monkeypatch.setattr(osv_scan, "run_scanner", listed)
    paths = ["package-lock.json"]
    with pytest.raises(
        osv_scan.ScanError, match="package-lock.json.*scanner does not match.*demo.*1"
    ):
        osv_scan.scan(Path("stub"), tree.root, Path("absent.toml"), paths, TODAY)
