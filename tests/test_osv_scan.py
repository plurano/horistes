# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Replay discovery and offline scans of checkouts with the stub and the real scanner."""

from __future__ import annotations

import datetime
import json
import re
import shutil
import sys
import zipfile
from contextlib import chdir
from pathlib import Path

import osv_db
import osv_locks
import osv_scan
import pytest
from conftest import ROOT, Tree
from test_osv_db import archive, fetch

TODAY = datetime.date(2026, 11, 23)
ENTRY = """\
[[IgnoredVulns]]
id = "PYSEC-2026-4320"
ignoreUntil = 2026-11-24
reason = "category B: planted"
"""


SCANNER = """\
import json
import os
import sys
import zipfile
from pathlib import Path

def matches(affected, name, version):
    '''Match a synthetic listed version or exact single-release range for this package.'''
    if affected["package"]["name"] != name:
        return False
    events = [{"introduced": version}, {"last_affected": version}]
    return version in affected.get("versions", []) or any(
        r["type"] == "ECOSYSTEM" and r["events"] == events for r in affected.get("ranges", [])
    )

args = sys.argv[1:]
assert args[:3] == ["scan", "source", "--offline"]
assert "--all-packages" in args
assert args[args.index("--format") + 1] == "json"
config = Path(args[args.index("--config") + 1]).read_text()
output = Path(args[args.index("--output-file") + 1])
locks = [Path(args[i + 1].split(":")[-1]) for i, arg in enumerate(args) if arg == "-L"]
cache = Path(os.environ["OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY"])
proof = output.name == "proof.json"
assert not proof or not config
records = []
if (cache / "osv-scalibr/PyPI/all.zip").exists():
    with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as archive:
        records = [json.loads(archive.read(member)) for member in archive.infolist()]
results = []
rc = RC
for lock in locks:
    name, _, version = lock.read_text().strip().partition("==")
    if not version:
        continue
    vulnerable = (name, version) == ("certifi", "2026.7.22")
    red = vulnerable and "ignoreUntil" not in config and not FALSE_GREEN
    if red and rc == 0 and not INCONSISTENT:
        rc = 1
    ids = [{"id": "PYSEC-2026-4320"}, {"id": "GHSA-6q48-6c7w-9gw2"}] if red else []
    if red:
        ids += [{"id": a["id"]} for a in records for affected in a.get("affected", [])
                if matches(affected, name, version) and {"id": a["id"]} not in ids]
    if proof:
        ids = [{"id": a["id"]} for a in records for affected in a.get("affected", [])
               if matches(affected, name, version)]
        if ids and rc == 0:
            rc = 1
    results.append({
        "source": {"path": str(lock.resolve()), "type": "lockfile"},
        "packages": [{
            "package": {"name": name, "version": version, "ecosystem": "PyPI"},
            "vulnerabilities": ids,
        }],
    })
output.write_text("{" if BROKEN else json.dumps({"results": results}))
sys.exit(rc)
"""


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
    "name",
    [
        "package-lock.json",
        "Cargo.lock",
        "uv.lock",
        "packages.lock.json",
        "custom.txt",
        "App.deps.json",
        "packages.App.lock.json",
        "pylock.dev.toml",
    ],
)
def test_listed_non_requirements(checkout: Tree, name: str) -> None:
    """Refuse each listed path before attempting extraction or reading the database."""
    path = f"nested/{name}"
    checkout.write({path: "demo==1\n"})
    checkout.git("add", path)
    with pytest.raises(
        osv_locks.ScanError, match=rf"{re.escape(path)}.*only requirements files.*315"
    ):
        osv_scan.scan(
            Path("missing"),
            checkout.root,
            Path("absent.toml"),
            ["requirements/tools.txt", path],
            TODAY,
        )


def test_discovery_scope(
    checkout: Tree, offline_scanner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Other tracked formats stay outside discovery and the job says so once."""
    names = ("App.deps.json", "packages.App.lock.json", "Cargo.lock", "yarn.lock")
    checkout.write(dict.fromkeys(names, "unread"))
    checkout.git("--literal-pathspecs", "add", "--", *names)
    assert (
        osv_scan.scan(
            offline_scanner, checkout.root, Path("absent.toml"), ["requirements/tools.txt"], TODAY
        )
        == 0
    )
    assert (
        capsys.readouterr().out.count("Other lock formats in this repository are not scanned.") == 1
    )


def test_listed_tracked_unsupported_lock(checkout: Tree) -> None:
    """Listing an unsupported tracked file cannot make a partial scan pass."""
    checkout.write({"web/yarn.lock": 'demo@1:\n  version "1"\n'})
    checkout.git("add", "web/yarn.lock")
    locks = ["requirements/tools.txt", "web/yarn.lock"]
    with pytest.raises(osv_locks.ScanError, match=r"web/yarn\.lock: unsupported.*yarn\.lock"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)


def test_unsupported_path_with_omission(checkout: Tree) -> None:
    """Identify a wrong format even when the caller also omitted a requirements file."""
    with pytest.raises(
        osv_locks.ScanError,
        match=r"Cargo\.lock.*only requirements files.*315.*requirements/tools.txt",
    ):
        osv_scan.scan(Path("missing"), checkout.root, Path("absent.toml"), ["Cargo.lock"], TODAY)


def test_empty_list_names_omitted_locks(checkout: Tree) -> None:
    """Name omissions even when the caller supplied an empty array."""
    with pytest.raises(osv_locks.ScanError, match=r"unlisted.*requirements/tools\.txt"):
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), [], TODAY)


def test_tracked_lock_names_and_vendored_paths(checkout: Tree) -> None:
    """Report every omission, keeping embedded newlines inside a single Git path."""
    paths = (
        "vendor/lib/requirements.txt",
        "app/requirements.txt",
        "app/requirements-dev.txt",
        "app/requirements/test group/linux.txt",
        "line\nbreak/requirements.txt",
    )
    checkout.write(dict.fromkeys(paths, "planted"))
    checkout.git("--literal-pathspecs", "add", "--", *paths)
    locks = ["requirements.txt:requirements/tools.txt"]
    with pytest.raises(osv_locks.ScanError, match="unlisted") as caught:
        osv_scan.scan(stub(checkout.root), checkout.root, Path("absent.toml"), locks, TODAY)
    for path in paths:
        assert repr(path) in str(caught.value)


def test_tracked_file_limit_and_non_locks(checkout: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count all tracked paths, excluding untracked locks and unpinned inputs from coverage."""
    checkout.write({"requirements/tools.in": "certifi", "notes.txt": "", "poetry.lock": ""})
    checkout.git("add", "requirements/tools.in", "notes.txt")
    scanner = stub(checkout.root)
    locks = ["requirements.txt:requirements/tools.txt"]
    monkeypatch.setattr(osv_locks, "MAX_TRACKED_FILES", 3, raising=False)
    assert osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY) == 0
    monkeypatch.setattr(osv_locks, "MAX_TRACKED_FILES", 2)
    with pytest.raises(osv_locks.ScanError, match="3 tracked files.*2"):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY)


def test_git_listing_size_limit(checkout: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Include the NUL terminator in the byte budget and never accept a truncated list."""
    size = len(b"requirements/tools.txt\0")
    scanner = stub(checkout.root)
    locks = ["requirements.txt:requirements/tools.txt"]
    monkeypatch.setattr(osv_locks, "MAX_TRACKED_BYTES", size, raising=False)
    assert osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY) == 0
    monkeypatch.setattr(osv_locks, "MAX_TRACKED_BYTES", size - 1)
    with pytest.raises(osv_locks.ScanError, match="git ls-files.*bytes"):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), locks, TODAY)


def test_requirements_paths_share_discovery_and_parsing(checkout: Tree) -> None:
    """Discover each path and check its version even without a parser prefix."""
    names = ("dev-requirements.txt", "requirements-dev.txt", "requirements/x.txt")
    checkout.write(dict.fromkeys(names, "demo==1\n"))
    checkout.git("--literal-pathspecs", "add", "--", *names)
    with pytest.raises(osv_locks.ScanError, match="unlisted") as caught:
        osv_locks.require_listed_locks(
            [osv_locks.Lockfile(checkout.root / "requirements/tools.txt")]
        )
    for name in names:
        assert name in str(caught.value)
        path = checkout.root / name
        assert osv_locks.is_requirements(path)
        assert osv_locks.Lockfile(path).argument() == f"requirements.txt:{path}"
        with pytest.raises(osv_locks.ScanError, match="demo"):
            osv_locks.require_coverage(
                [osv_locks.Lockfile(path)], {path: [osv_locks.Package("demo", "2", (), "PyPI")]}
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
    with pytest.raises(osv_locks.ScanError, match=rf"tools\.txt:{number}: unsupported requirement"):
        osv_scan.scan(
            Path("missing-scanner"),
            checkout.root,
            Path("absent.toml"),
            ["requirements.txt:requirements/tools.txt"],
            TODAY,
        )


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


def test_offline_scanner_expiry(tmp_path: Path, offline_scanner: Path) -> None:
    """Exercise both dates with a local scanner and a synthetic offline advisory."""
    today = datetime.date.today()
    for offset, expected in ((0, 1), (1, 0)):
        day = today + datetime.timedelta(days=offset)
        config = osv_scan.planted_exception(day, dated=True)
        rc, _ = osv_scan.planted_scan(
            offline_scanner, tmp_path, f"day{offset}", osv_scan.RED_VERSION, config
        )
        assert rc == expected


def test_offline_caller_locks(tmp_path: Path, offline_scanner: Path) -> None:
    """Check that the pinned scanner accounts for the caller's universal lock files."""
    locks = [f"requirements.txt:{ROOT}/requirements/{name}" for name in ("tools.txt", "fuzz.txt")]
    # git ls-files lists the tracked files of the working directory's checkout.
    with chdir(ROOT):
        assert osv_scan.scan(offline_scanner, tmp_path, tmp_path / "absent.toml", locks, TODAY) == 0


@pytest.mark.parametrize(
    ("version", "listed"),
    [
        ("2.2.4.0", "v2.2.4"),
        ("1.0b0", "1.0-beta"),
        ("2026.7.22", "2026.07.22"),
        ("2026.7.22.0", "2026.7.22"),
        ("0!01.0", "V1"),
        ("v1.0", "1.0.0"),
        ("1.0rc01", "1.0c1"),
        ("1.0a0", "  01_ALPHA  "),
        ("1.0rc0.post0.dev0", "1-preview_rev-dev"),
        ("1.0rc2.post3.dev4", "V00!1pre_02.r-03DEV.04"),
        ("1.0.post1", "1-01"),
        ("1", "1.0.0"),
        ("0.0", "0"),
        ("2!1.0rc1.post2.dev3", "2!1rc1.post2.dev3"),
    ],
)
def test_versions_only_spelling(
    checkout: Tree,
    offline_scanner: Path,
    version: str,
    listed: str,
    capsys: pytest.CaptureFixture[str],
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
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY) == 1
    assert "TEST-1" in capsys.readouterr().out


@pytest.mark.parametrize("limit", ["MAX_DATABASE_BYTES", "MAX_MEMBERS", "MAX_MEMBER_BYTES"])
def test_cached_database_bounds(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """A cached archive beyond the fetch bounds cannot bypass preparation."""
    fetch(checkout.root, archive())
    monkeypatch.setattr(osv_db, limit, 0)
    with pytest.raises(osv_locks.ScanError, match="bytes|members"):
        osv_scan.scan(
            Path("missing-scanner"),
            checkout.root,
            Path("absent.toml"),
            ["requirements/tools.txt"],
            TODAY,
        )


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("only-list", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
        ("only-range", "second.txt.*scanner does not match.*certifi.*2026.10.19"),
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
        if output.name != "proof.json":
            if fault == "missing-real":
                del results[second]
        elif fault == "exit-zero":
            rc = 0
        elif fault == "extra-proof":
            results[second].append(osv_locks.Package("extra", "1", (), "PyPI"))
        elif fault in {"only-list", "only-range"}:
            ids = sorted(results[second][0].ids)
            assert len(ids) == 2
            kept = ids[0 if fault == "only-list" else 1]
            results[second] = [osv_locks.Package("certifi", "2026.10.19", (kept,), "PyPI")]
        elif fault in {"listed", "wrong-id"}:
            ids = ("SYNTHETIC-999",) if fault == "wrong-id" else ()
            results[second] = [osv_locks.Package("certifi", "2026.10.19", ids, "PyPI")]
        return rc, results

    monkeypatch.setattr(osv_scan, "run_scanner", incomplete)
    with pytest.raises(osv_locks.ScanError, match=error):
        osv_scan.scan(scanner, checkout.root, Path("absent.toml"), paths, TODAY)
    assert len(calls) == (2 if fault == "missing-real" else 1)
    assert not calls[0].exists()


GIT_RANGE = {"type": "GIT", "repo": "https://example.org/demo", "events": [{"introduced": "0"}]}
PACKAGE_RANGE = {"type": "ECOSYSTEM", "events": [{"introduced": "1"}, {"fixed": "3"}]}


@pytest.mark.parametrize(
    "record",
    [
        {"ranges": [GIT_RANGE, PACKAGE_RANGE]},
        {"ranges": [{"type": "UNSPECIFIED", "events": [{"introduced": "0"}]}, PACKAGE_RANGE]},
        {"ranges": [dict(GIT_RANGE, type=1), dict(PACKAGE_RANGE, type=3)]},
        {"ranges": [PACKAGE_RANGE, GIT_RANGE]},
        {"ranges": [GIT_RANGE], "versions": ["2"]},
    ],
)
def test_range_order(
    checkout: Tree, offline_scanner: Path, capsys: pytest.CaptureFixture[str], record: dict
) -> None:
    """A Git or unspecified range must leave package ranges and listed releases usable."""
    path = "requirements/tools.txt"
    checkout.write({path: "demo==2\n"})
    affected = {"package": {"name": "demo", "ecosystem": "PyPI"}, **record}
    advisory = {"id": "TEST-2", "affected": [affected]}
    fetch(checkout.root, archive(extra=json.dumps(advisory).encode()))
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY) == 1
    assert "TEST-2" in capsys.readouterr().out


def test_empty_selection(
    checkout: Tree, offline_scanner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A valid source archive can yield an empty offline database and a complete inventory."""
    path = "requirements/tools.txt"
    checkout.write({path: "unrelated==1\n"})
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), [path], TODAY) == 0
    assert "0 advisories for 1 pinned" in capsys.readouterr().out


def test_offline_match_isolated(
    checkout: Tree, offline_scanner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check both temporary databases, caller exceptions and cleanup at the scanner boundary."""
    path = "requirements/tools.txt"
    checkout.write({path: "certifi==2026.7.22\nother==2!1.0rc1.post2.dev3\n"})
    database = checkout.root / "osv-scalibr/PyPI/all.zip"
    before = database.read_bytes()
    day = datetime.date.today()
    config = checkout.root / "caller.toml"
    # The caller's own dated exception for the feed record, not the planted one.
    tomorrow = day + datetime.timedelta(days=1)
    config.write_text(ENTRY.replace("2026-11-24", str(tomorrow)), encoding="utf-8")
    original = osv_scan.run_scanner
    calls = []

    def observe(scanner, cache, explicit, locks, output):
        """Require one prepared pair per pin and isolate both configs and reports."""
        calls.append(cache)
        assert cache != checkout.root
        with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as archive_file:
            records = [json.loads(archive_file.read(info)) for info in archive_file.infolist()]
        if output.name == "proof.json":
            assert explicit.read_bytes() == b""
            assert len({a["id"] for a in records}) == len(records) == 4
            for name, version in (("certifi", "2026.7.22"), ("other", "2!1.0rc1.post2.dev3")):
                pair = [r for a in records for r in a["affected"] if r["package"]["name"] == name]
                assert len(pair) == 2
                (listed,) = [r["versions"] for r in pair if "versions" in r]
                assert len(listed) == 2 and listed[0] != listed[1] == version
                (ranged,) = [r for r in pair if "ranges" in r]
                assert "versions" not in ranged
                assert [r["type"] for r in ranged["ranges"]] == ["ECOSYSTEM"]
        else:
            assert explicit.read_bytes() == config.read_bytes()
            assert [a["id"] for a in records] == ["PYSEC-2026-4320"]
        return original(scanner, cache, explicit, locks, output)

    monkeypatch.setattr(osv_scan, "run_scanner", observe)
    assert osv_scan.scan(offline_scanner, checkout.root, config, [path], day) == 0
    assert len(set(calls)) == 2 and all(not cache.exists() for cache in calls)
    assert database.read_bytes() == before


def test_planted_self_test_with_the_real_scanner(tmp_path: Path, offline_scanner: Path) -> None:
    """The pinned scanner reports the synthetic record on red and clears green and dated."""
    (tmp_path / osv_db.DATABASE).unlink()
    osv_scan.self_test(offline_scanner, datetime.date.today())


def test_prepared_records(
    checkout: Tree, monkeypatch: pytest.MonkeyPatch, offline_scanner: Path
) -> None:
    """Preserve unrelated records, literal versions, metadata and all equivalent pin spellings."""
    paths = ["requirements/tools.txt", "requirements/second.txt"]
    checkout.write({paths[0]: "Foo._Bar==1.0\n", paths[1]: "foo-bar==1.0.0\n"})
    package = {"name": "foo-bar", "ecosystem": "PyPI"}
    other = {"package": {"name": "foo-bar", "ecosystem": "Go"}, "versions": ["1"]}
    literal = ["1garbage", "1.0+", "1+cpu", "1!1", "1.0rc0", "1-"]
    mixed = {"package": package, "ranges": [GIT_RANGE, PACKAGE_RANGE], "versions": ["1", "01"]}
    untouched = {"package": package, "ranges": [GIT_RANGE], "versions": literal}
    advisory = {"id": "TEST-3", "aliases": ["OSV-3"], "affected": [other, mixed, untouched]}
    fetch(checkout.root, archive(extra=json.dumps(advisory).encode()))
    original = osv_scan.run_scanner

    def observe(scanner, cache, explicit, locks, output):
        """Compare the scanner's inputs with the original advisory after just two edits."""
        if output.name != "proof.json":
            with zipfile.ZipFile(cache / "osv-scalibr/PyPI/all.zip") as database:
                (member,) = database.infolist()
                actual = json.loads(database.read(member))
            updated = dict(mixed, ranges=[PACKAGE_RANGE], versions=["1", "01", "1.0", "1.0.0"])
            assert actual == dict(advisory, affected=[other, updated, untouched])
        return original(scanner, cache, explicit, locks, output)

    monkeypatch.setattr(osv_scan, "run_scanner", observe)
    assert osv_scan.scan(offline_scanner, checkout.root, Path("absent.toml"), paths, TODAY) == 1
