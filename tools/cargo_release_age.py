# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Read publication evidence for exact, immutable crates.io lockfile updates."""

import base64
import json
import re
import shutil
import subprocess
import tomllib
import urllib.request
from datetime import UTC, datetime

SOURCE = "registry+https://github.com/rust-lang/crates.io-index"
OID = re.compile(r"[0-9a-f]{40}")
CHECKSUM = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?")
MAX_CRATES = 8
MAX_LOCK_BYTES = 1024 * 1024


def git_blob_id(data):
    """Use Git's native object format for comparison with forge blob IDs."""
    git = shutil.which("git")
    if not git:
        raise ValueError("Git is unavailable for blob verification")
    try:
        result = subprocess.run(
            ["git", "hash-object", "--stdin", "--no-filters"],
            executable=git,
            input=data,
            capture_output=True,
            timeout=5,
            check=True,
        )
    except subprocess.SubprocessError as err:
        raise ValueError("Git could not verify the blob ID") from err
    return result.stdout.decode("ascii").strip()


def read_lock(contents, revision, expected_blob=None):
    """Load the entire root lockfile at an immutable revision."""
    if not OID.fullmatch(revision):
        raise ValueError("invalid lockfile revision")
    item = contents(revision)
    if item["type"] != "file" or item["encoding"] != "base64" or item["size"] > MAX_LOCK_BYTES:
        raise ValueError("unsupported Cargo.lock")
    if not isinstance(item["content"], str):
        raise ValueError("unsupported Cargo.lock content")
    raw = base64.b64decode("".join(item["content"].splitlines()), validate=True)
    if len(raw) != item["size"] or len(raw) > MAX_LOCK_BYTES:
        raise ValueError("incomplete Cargo.lock")
    blob = git_blob_id(raw)
    if blob != item["sha"] or (expected_blob is not None and blob != expected_blob):
        raise ValueError("Cargo.lock blob disagrees with the immutable comparison")
    try:
        return tomllib.loads(raw.decode())
    except RecursionError as err:
        raise ValueError("unsupported Cargo.lock nesting") from err


def changes(before, after):
    """Only paired crates.io version and checksum changes qualify in this first reader."""
    old, new = before["package"], after["package"]
    if not isinstance(old, list) or not isinstance(new, list) or len(old) != len(new):
        raise ValueError("unsupported package list")
    if before.keys() != after.keys() or any(
        before[k] != after[k] for k in before if k != "package"
    ):
        raise ValueError("unsupported lockfile shape")
    targets = []
    for left, right in zip(old, new, strict=True):
        if not isinstance(left, dict) or not isinstance(right, dict):
            raise ValueError("invalid package record")
        if left == right:
            continue
        same = {k: v for k, v in right.items() if k not in ("version", "checksum")}
        if same != {k: v for k, v in left.items() if k not in ("version", "checksum")}:
            raise ValueError("unverified package changes")
        name, version, checksum = right["name"], right["version"], right["checksum"]
        if (
            same.get("source") != SOURCE
            or not NAME.fullmatch(name)
            or not VERSION.fullmatch(version)
        ):
            raise ValueError("unsupported registry target")
        if (
            not CHECKSUM.fullmatch(checksum)
            or left["version"] == version
            or left["checksum"] == checksum
        ):
            raise ValueError("unverified target checksum")
        targets.append((name, version, checksum))
    if not 1 <= len(targets) <= MAX_CRATES:
        raise ValueError("unsupported number of crate updates")
    return targets


def published(name, version):
    """No forge credential is sent to the public registry."""
    if not NAME.fullmatch(name) or not VERSION.fullmatch(version):
        raise ValueError("unsupported registry target")
    return registry_json(f"https://crates.io/api/v1/crates/{name}/{version}", 65536)["version"]


def registry_json(url, limit):
    """Fetch bounded public release metadata, without credentials or redirects."""
    if not url.startswith(("https://crates.io/api/v1/crates/", "https://pypi.org/pypi/")):
        raise ValueError("unsupported registry")
    # Install only HTTPS transport. Redirect and local-file handlers are absent.
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Horistes (github.com/plurano/horistes)"},
    )
    with opener.open(request, timeout=5) as response:
        if response.status != 200:
            raise ValueError(f"registry returned HTTP {response.status}")
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("registry response exceeds byte limit")
    return json.loads(body)


def newest_publication(compare, contents, base, head, registry=published):
    """Every changed file and changed package must be covered by the evidence."""
    if not OID.fullmatch(base) or not OID.fullmatch(head):
        raise ValueError("invalid compare revision")
    comparison = compare(base, head)
    files = comparison["files"]
    if len(files) != 1 or (files[0]["filename"], files[0]["status"]) != ("Cargo.lock", "modified"):
        raise ValueError("release evidence only covers a root Cargo.lock update")
    targets = changes(
        read_lock(contents, comparison["merge_base_commit"]["sha"]),
        read_lock(contents, head, files[0]["sha"]),
    )
    stamps = []
    for name, version, checksum in targets:
        row = registry(name, version)
        if (row["crate"], row["num"], row["checksum"]) != (name, version, checksum) or row[
            "yanked"
        ] is not False:
            raise ValueError("registry identity, checksum or yank status disagrees")
        stamp = datetime.fromisoformat(row["created_at"])
        if stamp.tzinfo is None:
            raise ValueError("publication timestamp lacks a timezone")
        stamps.append(stamp.astimezone(UTC))
    return max(stamps)
