# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Identify a verified release candidate in the train pull request snapshot."""

from datetime import datetime, timedelta

# release-please reads commits and pull request bodies before it pushes. A merge or body
# edit during that window can be missing even when the new tip is the release commit's parent.
# Allow the full 15-minute release job timeout in merge-train-release.yml.
READ_MARGIN = timedelta(minutes=15)
PENDING_LABEL = "autorelease: pending"
# Only the fields the release checks read: the REST pull list carries two full repository
# objects per pull, about 480 kB for 20 pulls, and the forge cut that body short in 3 of 10
# reads. "open" keeps the order of the REST list: newest created first.
PULLS_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name target { oid } }
    candidate: pullRequests(states: [OPEN], labels: ["autorelease: pending"], first: 2) {
      nodes {
        number headRefOid baseRefOid isCrossRepository
        commits(last: 1) { nodes { commit {
          oid committedDate parents(first: 2) { nodes { oid } }
          author { user { login } }
          signature { isValid signer { login } }
        } } }
      }
    }
    updated: pullRequests(
      states: [MERGED], first: 100, orderBy: {field: UPDATED_AT, direction: DESC}
    ) { nodes { updatedAt lastEditedAt mergedAt mergeCommit { oid } } }
    closed: pullRequests(
      states: [MERGED], labels: ["autorelease: pending"], first: 100
    ) { nodes { ...release } }
    open: pullRequests(
      states: [OPEN], first: 100, orderBy: {field: CREATED_AT, direction: DESC}
    ) { nodes { ...release } }
  }
}
fragment release on PullRequest {
  number state title mergedAt baseRefName headRefName
  mergeCommit { oid }
  labels(first: 100) { nodes { name } }
}
"""


def current_train_head(candidate, base, slug):
    """Require one GitHub-signed app commit directly on the default branch tip."""
    commits = (candidate.get("commits") or {}).get("nodes") or []
    if len(commits) != 1 or not base or not slug:
        return False
    commit = (commits[0] or {}).get("commit") or {}
    signature = commit.get("signature") or {}
    author = (commit.get("author") or {}).get("user") or {}
    return (
        candidate.get("isCrossRepository") is False
        and candidate.get("baseRefOid") == base
        and bool(commit.get("oid"))
        and commit.get("oid") == candidate.get("headRefOid")
        and (commit.get("parents") or {}).get("nodes") == [{"oid": base}]
        and author.get("login") == f"{slug}[bot]"
        and signature.get("isValid") is True
        and (signature.get("signer") or {}).get("login") == "web-flow"
    )


def tip_merged_before(nodes, base, since):
    """Require every pull that merged the tip to predate the earliest possible read."""
    found_tip = False
    for node in nodes[:100]:
        oid = node["mergeCommit"]["oid"]
        if not isinstance(oid, str) or not oid:
            return False
        # The merge queue can create the commit well before it lands on the branch.
        merged = datetime.fromisoformat(node["mergedAt"])
        if oid == base:
            if merged >= since:
                return False
            found_tip = True
    return found_tip


def release_inputs_current(found, base, committed):
    """Check the tip merge and body edits against the same release read window."""
    nodes = (found.get("updated") or {}).get("nodes")
    try:
        since = datetime.fromisoformat(committed) - READ_MARGIN
        if not tip_merged_before(nodes, base, since):
            return False
        edits = [node["lastEditedAt"] for node in nodes[:100]]
        if any(edit and datetime.fromisoformat(edit) >= since for edit in edits):
            return False
        # A full page may hide an older pull whose edit is recent too.
        return len(edits) < 100 or datetime.fromisoformat(nodes[99]["updatedAt"]) < since
    except (KeyError, TypeError, ValueError):
        return False


def current_release(found, opened, config, slug, release_tag):
    """Reuse only an unambiguous single-root release. Otherwise let release-please decide."""
    packages = config.get("packages") or {}
    candidates = (found.get("candidate") or {}).get("nodes") or []
    if not isinstance(packages, dict) or set(packages) != {"."}:
        return None
    if len(candidates) != 1 or not candidates[0] or not isinstance(packages["."], dict):
        return None
    package = packages["."]
    component = package.get("component") or package.get("package-name")
    tip = found.get("defaultBranchRef") or {}
    base = (tip.get("target") or {}).get("oid")
    candidate = candidates[0]
    if not component or not current_train_head(candidate, base, slug):
        return None
    committed = candidate["commits"]["nodes"][0]["commit"].get("committedDate")
    if not release_inputs_current(found, base, committed):
        return None
    branch = tip.get("name")
    for pull in opened[:100]:
        if pull["number"] != candidate.get("number") or pull["base"]["ref"] != branch:
            continue
        if pull["head"]["ref"] != f"release-please--branches--{branch}--components--{component}":
            continue
        if release_tag(pull, config) and {"name": PENDING_LABEL} in pull["labels"]:
            return pull["number"]
    return None
