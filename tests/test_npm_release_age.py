# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Offline unit tests for npm package-lock.json v3 release age verification."""

from __future__ import annotations

import base64
import copy
import http.client
import json
import sys
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cargo_release_age as shared
import npm_release_age as age


def _sri(seed: int) -> str:
    """Build a deterministic canonical sha512-<64-byte base64> integrity string."""
    raw = bytes([(seed + idx) % 256 for idx in range(64)])
    return "sha512-" + base64.b64encode(raw).decode("ascii")


def _tarball(name: str, version: str) -> str:
    """Build the canonical registry.npmjs.org tarball address."""
    short = name.rsplit("/", 1)[-1]
    return f"https://registry.npmjs.org/{name}/-/{short}-{version}.tgz"


def _pkg(pkg_name: str, ver: str, seed: int, /, **extra: object) -> dict[str, object]:
    """Build a valid package-lock.json v3 node_modules entry."""
    return {
        "version": ver,
        "resolved": _tarball(pkg_name, ver),
        "integrity": _sri(seed),
        **extra,
    }


def _control_pair() -> tuple[dict[str, object], dict[str, object]]:
    """Return a passing (before_dict, after_dict) lockfile v3 pair covering valid forms."""
    before = {
        "name": "demo-app",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {
            "": {
                "name": "demo-app",
                "version": "1.0.0",
                "dependencies": {"katex": "^0.19.4", "kept": "workspace:*"},
                "devDependencies": {"@types/demo": "~1.0.0"},
                "optionalDependencies": {"opt-pkg": "1.0.0"},
                "peerDependencies": {"peer-pkg": "^2.0.0-rc.1"},
            },
            "packages/web": {
                "version": "0.1.0",
                "dependencies": {"katex": "^0.19.4"},
            },
            "node_modules/katex": _pkg("katex", "0.19.4", 1, license="MIT"),
            "node_modules/@types/demo": _pkg("@types/demo", "1.0.0", 2, dev=True),
            "node_modules/flag-only": _pkg("flag-only", "2.0.0", 3, dev=True),
            "node_modules/removed-pkg": _pkg("removed-pkg", "0.1.0", 4),
            "node_modules/untouched": _pkg("untouched", "3.1.0", 5),
        },
    }
    after = copy.deepcopy(before)
    pkgs = after["packages"]
    pkgs[""]["dependencies"]["katex"] = "^0.19.5"
    pkgs[""]["devDependencies"]["@types/demo"] = "~1.1.0-beta.1"
    pkgs[""]["optionalDependencies"]["opt-pkg"] = "1.0.1"
    pkgs[""]["peerDependencies"]["peer-pkg"] = "^2.0.0"
    pkgs["packages/web"]["dependencies"]["katex"] = "0.19.5"
    pkgs["node_modules/katex"] = _pkg("katex", "0.19.5", 10, name="katex", license="MIT")
    pkgs["packages/web/node_modules/katex"] = _pkg("katex", "0.19.5", 10, license="MIT")
    pkgs["node_modules/@types/demo"] = _pkg("@types/demo", "1.1.0-beta.1", 20, dev=True)
    pkgs["node_modules/added-dep"] = _pkg("added-dep", "0.5.0", 30, hasInstallScript=True)
    pkgs["node_modules/flag-only"] = _pkg(
        "flag-only", "2.0.0", 3, optional=True, peer=True, devOptional=False
    )
    del pkgs["node_modules/removed-pkg"]
    return before, after


def _encode(doc: dict[str, object]) -> bytes:
    """Serialize a lock dictionary to UTF-8 bytes."""
    return json.dumps(doc).encode("utf-8")


def _registry_fixture() -> dict[str, dict[str, object]]:
    """Return mock registry.npmjs.org documents matching _control_pair targets."""
    return {
        "https://registry.npmjs.org/katex": {
            "name": "katex",
            "versions": {
                "0.19.5": {
                    "version": "0.19.5",
                    "dist": {
                        "integrity": _sri(10),
                        "tarball": _tarball("katex", "0.19.5"),
                    },
                }
            },
            "time": {"0.19.5": "2026-12-29T21:43:54.238Z"},
        },
        "https://registry.npmjs.org/@types%2fdemo": {
            "name": "@types/demo",
            "versions": {
                "1.1.0-beta.1": {
                    "version": "1.1.0-beta.1",
                    "dist": {
                        "integrity": _sri(20),
                        "tarball": _tarball("@types/demo", "1.1.0-beta.1"),
                    },
                }
            },
            "time": {"1.1.0-beta.1": "2026-12-30T11:00:00+02:00"},
        },
        "https://registry.npmjs.org/added-dep": {
            "name": "added-dep",
            "versions": {
                "0.5.0": {
                    "version": "0.5.0",
                    "dist": {
                        "integrity": _sri(30),
                        "tarball": _tarball("added-dep", "0.5.0"),
                    },
                }
            },
            "time": {"0.5.0": "2026-12-28T05:15:00Z"},
        },
    }


def test_good_update_names_every_package_and_date(tmp_path: Path, capsys) -> None:
    """Verify changed_packages deduplication, scoped lookup and CLI output lines."""
    before, after = _control_pair()
    targets = age.changed_packages(_encode(before), _encode(after))
    assert targets == [
        ("katex", "0.19.5", _sri(10), _tarball("katex", "0.19.5")),
        ("@types/demo", "1.1.0-beta.1", _sri(20), _tarball("@types/demo", "1.1.0-beta.1")),
        ("added-dep", "0.5.0", _sri(30), _tarball("added-dep", "0.5.0")),
    ]
    docs = _registry_fixture()
    seen_urls: list[tuple[str, int]] = []

    def fetch(url: str, limit: int) -> dict[str, object]:
        """Return a deep copy of the mocked npm registry document."""
        seen_urls.append((url, limit))
        return copy.deepcopy(docs[url])

    before_path, after_path = tmp_path / "before.json", tmp_path / "after.json"
    before_path.write_bytes(_encode(before))
    after_path.write_bytes(_encode(after))
    status = age.main([str(before_path), str(after_path)], fetch=fetch)
    captured = capsys.readouterr()
    assert status == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "katex 0.19.5 published=2026-12-29T21:43:54.238000+00:00",
        "@types/demo 1.1.0-beta.1 published=2026-12-30T09:00:00+00:00",
        "added-dep 0.5.0 published=2026-12-28T05:15:00+00:00",
        "packages=3 newest=2026-12-30T09:00:00+00:00",
    ]
    assert all(limit == age.MAX_METADATA_BYTES for _, limit in seen_urls)


def test_planted_wrong_digest_is_refused(tmp_path: Path, capsys) -> None:
    """Reject a package whose registry dist.integrity disagrees with package-lock.json."""
    docs = _registry_fixture()
    docs["https://registry.npmjs.org/katex"]["versions"]["0.19.5"]["dist"]["integrity"] = _sri(99)
    with pytest.raises(ValueError, match="integrity"):
        age.published(
            "katex",
            "0.19.5",
            _sri(10),
            _tarball("katex", "0.19.5"),
            fetch=lambda url, _limit: docs[url],
        )
    before, after = _control_pair()
    left, right = tmp_path / "b.json", tmp_path / "a.json"
    left.write_bytes(_encode(before))
    right.write_bytes(_encode(after))
    assert age.main([str(left), str(right)], fetch=lambda url, _limit: docs[url]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "integrity" in captured.err


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d["time"].pop("0.19.5"),
        lambda d: d["versions"].pop("0.19.5"),
        lambda d: d["time"].update({"0.19.5": "2026-12-29T21:43:54"}),
        lambda d: d["time"].update({"0.19.5": "2026-12-29"}),
        lambda d: d["time"].update({"0.19.5": None}),
        lambda d: d.update({"name": "other"}),
        lambda d: d.update({"versions": []}),
        lambda d: d.update({"time": []}),
        lambda d: d["versions"]["0.19.5"].update({"version": "0.19.4"}),
        lambda d: d["versions"]["0.19.5"].update({"dist": "bad"}),
        lambda d: d["versions"]["0.19.5"]["dist"].update(
            {"tarball": "https://evil.example/katex-0.19.5.tgz"}
        ),
    ],
)
def test_missing_or_naive_date_and_inconsistent_registry_records_refused(mutator) -> None:
    """Refuse missing dates, naive dates, foreign dist tarballs and mismatched metadata."""
    doc = copy.deepcopy(_registry_fixture()["https://registry.npmjs.org/katex"])
    mutator(doc)
    with pytest.raises(ValueError):
        age.published(
            "katex",
            "0.19.5",
            _sri(10),
            _tarball("katex", "0.19.5"),
            fetch=lambda _url, _limit: doc,
        )


def test_one_unproven_package_among_proven_ones_emits_nothing_on_stdout(
    tmp_path: Path, capsys
) -> None:
    """When a later package fails verification, CLI writes nothing to stdout and exits 1."""
    before, after = _control_pair()
    docs = _registry_fixture()
    docs["https://registry.npmjs.org/added-dep"]["time"].pop("0.5.0")
    left, right = tmp_path / "before.json", tmp_path / "after.json"
    left.write_bytes(_encode(before))
    right.write_bytes(_encode(after))
    status = age.main([str(left), str(right)], fetch=lambda url, _limit: docs[url])
    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert "absent" in captured.err


def _single_pair() -> tuple[dict[str, object], dict[str, object]]:
    """Build a minimal passing single-package update used as control for negative cases."""
    before = {
        "name": "app",
        "lockfileVersion": 3,
        "packages": {
            "": {"dependencies": {"katex": "^0.19.4"}},
            "node_modules/katex": _pkg("katex", "0.19.4", 1),
        },
    }
    after = {
        "name": "app",
        "lockfileVersion": 3,
        "packages": {
            "": {"dependencies": {"katex": "^0.19.5"}},
            "node_modules/katex": _pkg("katex", "0.19.5", 2),
        },
    }
    return before, after


def _mutate_republished_integrity(_b: dict, a: dict) -> None:
    """Keep 0.19.4 at the same path while changing its integrity digest."""
    a["packages"]["node_modules/katex"] = _pkg("katex", "0.19.4", 99)


def _mutate_republished_nested(_b: dict, a: dict) -> None:
    """Move 0.19.4 to a nested node_modules path with a different integrity digest."""
    del a["packages"]["node_modules/katex"]
    a["packages"]["node_modules/other/node_modules/katex"] = _pkg("katex", "0.19.4", 99)


def _mutate_conflicting_base(b: dict, _a: dict) -> None:
    """Plant two conflicting digests for the same package version in the base lock."""
    b["packages"]["node_modules/sub/node_modules/katex"] = _pkg("katex", "0.19.4", 88)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda _b, a: a.update({"lockfileVersion": 2}),
        lambda _b, a: a.update({"lockfileVersion": 4}),
        lambda _b, a: a.update({"lockfileVersion": 3.0}),
        lambda _b, a: a.update({"lockfileVersion": True}),
        lambda _b, a: a.update({"name": "renamed"}),
        lambda b, a: (b.update({"requires": True}), a.update({"requires": 1})),
        lambda _b, a: a["packages"].update({"packages/new-ws": {"version": "1.0.0"}}),
        lambda b, _a: b["packages"].update({"packages/gone-ws": {"version": "1.0.0"}}),
        lambda _b, a: a["packages"].update({"": []}),
        lambda _b, a: a["packages"][""].update({"license": "ISC"}),
        lambda _b, a: a["packages"][""].update({"devDependencies": {}}),
        lambda _b, a: a["packages"][""].update({"dependencies": []}),
        lambda _b, a: a["packages"][""]["dependencies"].update({"extra": "1.0.0"}),
        lambda _b, a: a["packages"][""]["dependencies"].update({"katex": 123}),
        lambda _b, a: a["packages"][""]["dependencies"].update({"katex": "npm:other@0.19.5"}),
        lambda _b, a: a["packages"][""]["dependencies"].update(
            {"katex": "git+https://github.com/KaTeX/KaTeX.git"}
        ),
        lambda _b, a: a["packages"][""]["dependencies"].update({"katex": "file:../katex"}),
        lambda _b, a: a["packages"][""]["dependencies"].update(
            {"katex": "https://registry.npmjs.org/katex/-/katex-0.19.5.tgz"}
        ),
        lambda _b, a: a["packages"][""]["dependencies"].update({"katex": "latest"}),
        lambda _b, a: a["packages"][""]["dependencies"].update({"katex": ">=0.19.0 <1.0.0"}),
        lambda _b, a: a["packages"][""]["dependencies"].update({"katex": "0.19.5+build.1"}),
        lambda _b, a: a["packages"].update({"node_modules\\katex": _pkg("katex", "0.19.5", 2)}),
        lambda _b, a: a["packages"].update({"node_modules/../katex": _pkg("katex", "0.19.5", 2)}),
        lambda _b, a: a["packages"].update({"node_modules": _pkg("katex", "0.19.5", 2)}),
        lambda _b, a: a["packages"].update({"bad_node_modules/katex": _pkg("katex", "0.19.5", 2)}),
        lambda _b, a: a["packages"].update({"node_modules/katex/sub": _pkg("katex", "0.19.5", 2)}),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"link": True}),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"inBundle": True}),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"hasShrinkwrap": True}),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"scripts": {"install": "sh"}}),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"dev": 1}),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"name": "other-pkg"}),
        lambda _b, a: a["packages"]["node_modules/katex"].update(
            {"resolved": "https://registry.yarnpkg.com/katex/-/katex-0.19.5.tgz"}
        ),
        lambda _b, a: a["packages"]["node_modules/katex"].update(
            {"resolved": "https://registry.npmjs.org/other/-/other-0.19.5.tgz"}
        ),
        lambda _b, a: a["packages"]["node_modules/katex"].update(
            {"integrity": "sha256-" + base64.b64encode(b"a" * 32).decode("ascii")}
        ),
        lambda _b, a: a["packages"]["node_modules/katex"].update(
            {"integrity": f"{_sri(2)} {_sri(3)}"}
        ),
        lambda _b, a: a["packages"]["node_modules/katex"].update(
            {"integrity": "sha512-" + base64.b64encode(b"a" * 32).decode("ascii")}
        ),
        lambda _b, a: a["packages"]["node_modules/katex"].update(
            {"integrity": _sri(2)[:-3] + "Z=="}
        ),
        lambda _b, a: a["packages"]["node_modules/katex"].update({"version": "v0.19.5"}),
        lambda _b, a: a["packages"].update({"node_modules/katex": "not-an-object"}),
        lambda b, _a: b["packages"].update({"node_modules/katex": "not-an-object"}),
        _mutate_republished_integrity,
        _mutate_republished_nested,
        _mutate_conflicting_base,
        lambda _b, a: a["packages"].update(
            {"node_modules/katex": _pkg("katex", "0.19.4", 1, license="Apache-2.0")}
        ),
    ],
)
def test_refused_lockfile_forms_next_to_passing_control(mutator) -> None:
    """Passing control succeeds while every refused form of point 2 raises ValueError."""
    control_before, control_after = _single_pair()
    assert len(age.changed_packages(_encode(control_before), _encode(control_after))) == 1
    before, after = _single_pair()
    mutator(before, after)
    with pytest.raises(ValueError):
        age.changed_packages(_encode(before), _encode(after))


def test_target_bounds_zero_sixty_four_and_sixty_five() -> None:
    """Refuse 0 and 65 targets while accepting the exact upper boundary of 64 targets."""
    before, _ = _single_pair()
    with pytest.raises(ValueError, match="number of changed"):
        age.changed_packages(_encode(before), _encode(before))

    flag_after = copy.deepcopy(before)
    flag_after["packages"]["node_modules/katex"]["dev"] = True
    with pytest.raises(ValueError, match="number of changed"):
        age.changed_packages(_encode(before), _encode(flag_after))

    many_before: dict[str, object] = {"lockfileVersion": 3, "packages": {"": {}}}
    many_64 = copy.deepcopy(many_before)
    for idx in range(64):
        name = f"pkg-{idx}"
        many_64["packages"][f"node_modules/{name}"] = _pkg(name, "1.0.0", idx)
    assert len(age.changed_packages(_encode(many_before), _encode(many_64))) == 64

    many_65 = copy.deepcopy(many_64)
    many_65["packages"]["node_modules/pkg-64"] = _pkg("pkg-64", "1.0.0", 64)
    with pytest.raises(ValueError, match="number of changed"):
        age.changed_packages(_encode(many_before), _encode(many_65))


def test_malformed_duplicate_key_and_oversize_inputs_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Refuse duplicate keys, non-JSON constants, bad UTF-8, deep nesting and huge inputs."""
    dup = b'{"lockfileVersion": 3, "lockfileVersion": 3, "packages": {}}'
    with pytest.raises(ValueError, match="duplicate JSON key"):
        age.read_lock(dup)
    for bad in (
        b"\xff\xfe",
        b"[]",
        b'{"lockfileVersion": 3, "packages": [], "x": NaN}',
        b'{"lockfileVersion": 3, "packages": []}',
        b"x" * (age.MAX_LOCK_BYTES + 1),
    ):
        with pytest.raises(ValueError):
            age.read_lock(bad)
    with pytest.raises(ValueError):
        age.read_lock("not-bytes")

    too_many = {
        "lockfileVersion": 3,
        "packages": {f"node_modules/p{i}": {} for i in range(age.MAX_PACKAGES + 1)},
    }
    with pytest.raises(ValueError, match="packages"):
        age.read_lock(_encode(too_many))

    def deep_error(*_args, **_kwargs):
        """Simulate a JSON parser RecursionError."""
        raise RecursionError("too deep")

    monkeypatch.setattr(shared.json, "loads", deep_error)
    with pytest.raises(ValueError, match="nesting"):
        age.read_lock(b'{"lockfileVersion": 3, "packages": {}}')
    monkeypatch.undo()

    big = tmp_path / "big.json"
    big.write_bytes(b"a" * (age.MAX_LOCK_BYTES + 1))
    small = tmp_path / "small.json"
    small.write_bytes(b'{"lockfileVersion": 3, "packages": {}}')
    assert age.main([str(big), str(small)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "byte limit" in captured.err


@pytest.mark.parametrize(
    "exc",
    [
        OSError("network down"),
        http.client.IncompleteRead(b""),
        KeyError("missing"),
        TypeError("wrong type"),
    ],
)
def test_cli_handles_transport_and_lookup_errors_cleanly(tmp_path: Path, capsys, exc) -> None:
    """Exit 1 with stderr output and empty stdout across all five specified error classes."""
    before, after = _single_pair()
    left, right = tmp_path / "b.json", tmp_path / "a.json"
    left.write_bytes(_encode(before))
    right.write_bytes(_encode(after))

    def broken(_url: str, _limit: int) -> dict[str, object]:
        """Raise the configured transport or lookup exception."""
        raise exc

    assert age.main([str(left), str(right)], fetch=broken) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err != ""


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("../evil", "1.0.0"),
        ("@scope/pkg/extra", "1.0.0"),
        ("_leading", "1.0.0"),
        ("a" * 215, "1.0.0"),
        ("katex", "v1.0.0"),
        ("katex", "01.0.0"),
        ("katex", "1.0.0/../../evil"),
    ],
)
def test_published_validates_name_and_version_before_building_url(name: str, version: str) -> None:
    """Reject malformed package names and versions before calling fetch."""
    with pytest.raises(ValueError):
        age.published(
            name,
            version,
            _sri(1),
            f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz",
            fetch=lambda *_: pytest.fail("unexpected registry fetch"),
        )


def test_registry_bytes_allowlist_and_no_redirect_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse unapproved hosts and redirects while permitting npm and Go HTTPS endpoints."""
    for forbidden in (
        None,
        "http://registry.npmjs.org/katex",
        "https://registry.npmjs.org.evil.invalid/katex",
        "https://evil.invalid/lookup/mod@v1.0.0",
        "https://index.golang.org/index?limit=2000",
    ):
        with pytest.raises(ValueError, match="unsupported registry"):
            shared.registry_bytes(forbidden, 1024)

    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.read.return_value = b'{"ok":true}'
    seen: list[urllib.request.Request] = []

    def serve(handler, request):
        """Capture outgoing HTTPS requests while asserting no redirect handler exists."""
        handler_types = [type(h) for h in handler.parent.handlers]
        assert urllib.request.HTTPRedirectHandler not in handler_types
        seen.append(request)
        return response

    monkeypatch.setattr(shared.urllib.request.HTTPSHandler, "https_open", serve)
    for allowed in (
        "https://registry.npmjs.org/katex",
        "https://proxy.golang.org/example.com/m/@v/v1.0.0.info",
        "https://sum.golang.org/lookup/example.com/m@v1.0.0",
        "https://index.golang.org/index?since=2026-12-29T00:00:00Z&limit=2000",
    ):
        assert shared.registry_bytes(allowed, 64) == b'{"ok":true}'
    assert len(seen) == 4
    assert all(
        req.get_header("User-agent") == "Horistes (github.com/plurano/horistes)" for req in seen
    )
    assert all(req.get_header("Authorization") is None for req in seen)

    response.status = 301
    with pytest.raises(ValueError, match="HTTP 301"):
        shared.registry_bytes("https://registry.npmjs.org/katex", 64)


def test_bundled_copy_of_a_listed_version_does_not_block_an_update() -> None:
    """A bundled copy has no digest and must not conflict with the same listed version."""
    before, after = _control_pair()
    for doc in (before, after):
        doc["packages"]["node_modules/host/node_modules/untouched"] = {
            "version": "3.1.0",
            "inBundle": True,
        }
    names = [item[0] for item in age.changed_packages(_encode(before), _encode(after))]
    assert sorted(names) == ["@types/demo", "added-dep", "katex"]


def test_deep_registry_answer_and_out_of_range_date_are_value_errors(monkeypatch) -> None:
    """Every doubt is a ValueError, so a consumer keeps the waiting time."""
    monkeypatch.setattr(shared, "registry_bytes", lambda url, limit: b"[" * 200_000)
    with pytest.raises(ValueError, match="response nesting"):
        shared.registry_json("https://registry.npmjs.org/katex", 1)
    with pytest.raises(ValueError, match="out of range"):
        shared.utc_timestamp("0001-01-01T00:00:00+23:59")


def test_same_version_with_other_metadata_is_refused() -> None:
    """A listed package that keeps its version may change only its four flags."""
    before, after = _control_pair()
    assert age.changed_packages(_encode(before), _encode(after))
    after["packages"]["node_modules/untouched"]["dependencies"] = {"other": "^1.0.0"}
    with pytest.raises(ValueError, match="modified non-flag fields"):
        age.changed_packages(_encode(before), _encode(after))
