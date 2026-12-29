# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Artifact identity and publication checks at the forge revisions used by the train."""

import base64
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cargo_release_age as age
import update_age

BASE = "a" * 40
MERGE_BASE = "b" * 40
HEAD = "c" * 40
NEXT = "d" * 40


def lock(version, checksum):
    records = "".join(
        f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
        f'source = "{age.SOURCE}"\nchecksum = "{checksum}"\n'
        for name in ("serde", "serde_core", "serde_derive")
    ).encode()
    return {
        "type": "file",
        "sha": age.git_blob_id(records),
        "size": len(records),
        "encoding": "base64",
        "content": base64.b64encode(records).decode(),
    }


def responses(head=HEAD, checksum="2" * 64):
    before, after = lock("1.0.229", "1" * 64), lock("1.0.230", checksum)
    return {
        f"compare/{BASE}...{head}": {
            "files": [{"filename": "Cargo.lock", "status": "modified", "sha": after["sha"]}],
            "merge_base_commit": {"sha": MERGE_BASE},
        },
        f"contents/Cargo.lock?ref={MERGE_BASE}": before,
        f"contents/Cargo.lock?ref={head}": after,
    }


def check_publications(forge, base, head, registry):
    return age.newest_publication(
        lambda b, h: forge(f"compare/{b}...{h}"),
        lambda revision: forge(f"contents/Cargo.lock?ref={revision}"),
        base,
        head,
        registry,
    )


def registry(name, version):
    return {
        "crate": name,
        "num": version,
        "checksum": "2" * 64,
        "yanked": False,
        "created_at": "2026-12-08T22:29:31Z",
    }


def test_newest_of_every_exact_release_decides():
    seen = []

    def records(name, version):
        seen.append((name, version))
        result = registry(name, version)
        if name == "serde_core":
            result["created_at"] = "2026-12-12T03:00:00Z"
        return result

    stamp = check_publications(responses().__getitem__, BASE, HEAD, records)
    assert stamp == datetime(2026, 12, 12, 3, tzinfo=UTC)
    assert seen == [(n, "1.0.230") for n in ("serde", "serde_core", "serde_derive")]


@pytest.mark.parametrize(
    "invalid",
    [
        {"crate": "other"},
        {"num": "1.0.228"},
        {"checksum": "0" * 64},
        {"yanked": True},
        {"yanked": 0},
        {"created_at": "2026-12-08"},
        {"created_at": None},
    ],
)
def test_unverified_registry_record_cannot_supply_a_stamp(invalid):
    with pytest.raises((ValueError, TypeError)):
        check_publications(
            responses().__getitem__, BASE, HEAD, lambda n, v: registry(n, v) | invalid
        )


def test_swapped_head_and_extra_files_are_not_covered():
    evidence = responses()
    with pytest.raises(KeyError):
        check_publications(evidence.__getitem__, BASE, NEXT, registry)
    compare = evidence[f"compare/{BASE}...{HEAD}"]
    compare["files"].append({"filename": "Cargo.toml", "status": "modified"})
    with pytest.raises(ValueError, match="only covers"):
        check_publications(evidence.__getitem__, BASE, HEAD, registry)


def test_republished_checksum_and_wrong_blob_are_unverified():
    with pytest.raises(ValueError, match="checksum"):
        check_publications(responses(NEXT, "3" * 64).__getitem__, BASE, NEXT, registry)
    evidence = responses()
    evidence[f"compare/{BASE}...{HEAD}"]["files"][0]["sha"] = "0" * 40
    with pytest.raises(ValueError, match="blob disagrees"):
        check_publications(evidence.__getitem__, BASE, HEAD, registry)


def test_lock_reader_refuses_parser_depth_errors(monkeypatch):
    evidence = responses()

    def limit(_source):
        raise RecursionError("parser nesting limit")

    monkeypatch.setattr(age.tomllib, "loads", limit)
    with pytest.raises(ValueError, match="unsupported Cargo.lock nesting"):
        check_publications(evidence.__getitem__, BASE, HEAD, registry)


def test_missing_lockfile_content_is_unavailable():
    evidence = responses()
    evidence[f"contents/Cargo.lock?ref={HEAD}"]["content"] = None
    with pytest.raises(ValueError, match="unsupported Cargo.lock content"):
        check_publications(evidence.__getitem__, BASE, HEAD, registry)


def test_unrelated_metadata_and_unknown_lock_shapes_are_held():
    before = {"package": [{"name": "a"}]}
    for after in (
        {"package": []},
        {"package": ["a"]},
        {"package": "x"},
        {"package": [{"name": "b"}]},
        {"package": [{"name": "a"}], "version": 5},
        before,
    ):
        with pytest.raises(ValueError):
            age.changes(before, after)


def test_registry_read_has_a_fixed_host_deadline_and_size_bound(monkeypatch):
    from unittest.mock import MagicMock

    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.read.return_value = b'{"version":{"num":"1.0.230"}}'
    requests = []

    def serve(_handler, request):
        requests.append(request)
        return response

    monkeypatch.setattr(age.urllib.request.HTTPSHandler, "https_open", serve)
    assert age.published("serde", "1.0.230") == {"num": "1.0.230"}
    (request,) = requests
    assert request.full_url == "https://crates.io/api/v1/crates/serde/1.0.230"
    assert request.get_method() == "GET" and request.timeout == 5
    assert request.get_header("Authorization") is None
    response.read.assert_called_once_with(65537)
    response.__exit__.assert_called_once()
    response.read.return_value = b"x" * 65537
    with pytest.raises(ValueError, match="byte limit"):
        age.published("serde", "1.0.230")
    response.status = 302
    with pytest.raises(ValueError, match="HTTP 302"):
        age.published("serde", "1.0.230")
    with pytest.raises(ValueError, match="registry target"):
        age.published("/invalid", "1.0.230")


def test_git_blob_reader_matches_the_known_empty_blob_and_fails_closed(monkeypatch):
    assert age.git_blob_id(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    with monkeypatch.context() as patch:
        patch.setattr(update_age.shutil, "which", lambda _: None)
        with pytest.raises(ValueError, match="unavailable"):
            age.git_blob_id(b"")

    def timed_out(*_args, **_kwargs):
        raise update_age.subprocess.TimeoutExpired("git", 5)

    monkeypatch.setattr(update_age.subprocess, "run", timed_out)
    with pytest.raises(ValueError, match="could not verify"):
        age.git_blob_id(b"")
