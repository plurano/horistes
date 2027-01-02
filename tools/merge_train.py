# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Merge train sweep: land or update one pull request in every repository of the app.

The step "Land or update one pull request in every repository of the app" of
.github/workflows/merge-train.yml runs this file from a checkout of the
workflow's own commit; the step before it writes train_rules.py into
RUNNER_TEMP. Review settling and the bot dependency exemption live in
tools/review_state.py. The header of the workflow describes what a run does.
"""

import base64
import contextlib
import functools
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import UserDict
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import NamedTuple

sys.path.insert(0, os.environ["RUNNER_TEMP"])
from cargo_release_age import git_blob_id, newest_publication, published
from release_workflows import MAX_RELEASES, check_hold_labels
from review_state import (
    is_bot_dependency,
    queue_notice,
    quota_review_only,
    review_evidence,
    review_incomplete,
    standing_change_request,
)
from train_holds import (
    SECURITY_HOLD_LABEL,
    SESSION_HOLD_LABEL,
    hold_entries,
    label_names,
    newest_event,
    older_events_wanted,
    own_hold,
)
from train_rules import (
    RED,
    REFRESH_LABEL,
    REGENERATE_HEADLINE,
    NoSignOffError,
    check_release_off,
    check_required_status,
    dependency_hold_target,
    drifted,
    has_red_code_scanning,
    head_since,
    in_flight,
    is_red,
    is_security,
    issues_to_close,
    lease_until,
    needs_publication,
    newest_suites,
    pull_query,
    refresh,
    release_or_reserved,
    required_status_hold,
    security_hold,
    serving_order,
    squash_message,
    superseded,
    updatable,
    verdict,
    write_hold,
    yield_to_lander,
    yield_to_write,
)

TIMEOUT = 30
# Characters of a refused request's body that its error keeps.
ERROR_TEXT = 500
SETTLE_ROUNDS = 3
SETTLE_SECONDS = 5
PULL_PAGE = 25
PULL_PAGE_MIN = 6
PULL_LIMIT = 100
# Page sizes of the pull query's check suites and label events; a full page may hide more.
SUITE_PAGE = 30
# Further suites of a head whose first page is full: pages of 100 for one head, and the time
# all heads of one repository share (record 0161).
SUITE_READ_PAGES = 5
SUITE_READ_SECONDS = 120
RETRY_HOLD_DAYS = 7
RETRY_READ_LIMIT = 5
RETRY_DEFERRED = object()
URGENT_LABEL = "merge-train: urgent"
COMPARE_FILE_LIMIT = 300
HOLD_EVENT_PAGE = 20
RUN_PAGE = 100
RUN_PAGES = 5
READY_BATCH_LIMIT = 100
CANCEL_STATUSES = ("queued", "pending", "waiting", "requested")
HOLD_LABELS = frozenset({SECURITY_HOLD_LABEL, SESSION_HOLD_LABEL})
KEPT_LABEL_NOTE = "hold kept: not proven that the train set the label"
KEPT_DRAFT_NOTE = "hold kept: not proven that the train made this a draft"
NO_CANCEL_RIGHT = "queued runs not cancelled: the installation has not accepted actions: write"
MORE_RUNS_NOTE = f"more runs than {RUN_PAGES} pages read on a held head"
CANCEL_BUDGET_NOTE = "run cancels stopped: the sweep budget is spent"
RELEASE_BUDGET_NOTE = "release waits: the sweep budget is spent"
RELEASE_RESERVE_NOTE = "release waits: the rest of the sweep budget is kept for run cancels"
NOT_HELD_NOTE = "runs kept: no longer an open held draft on this head"
QUEUE_UNREAD_NOTE = "released without the queue count"
RUNS_REFUSED_NOTE = "held draft runs not yet cancelled left alone"
# Refusals of run requests when Actions is off or not granted; others raise.
RUN_READ_REFUSALS = ("HTTP 403", "HTTP 404")
# Review states that block a session pull request whatever its checks do (record 0079).
REVIEW_BLOCKS = ("REVIEW_REQUIRED", "CHANGES_REQUESTED")
READ_ATTEMPTS = 3
READ_BACKOFF_SECONDS = 5
# Gateway answers a read tries again (decision record 0080); a write never is.
RETRY_CODES = (502, 503, 504)
SWEEP_SECONDS = 1500
# In this last part of the budget no optional read of a stale run starts, to leave time for the run
# cancels on held drafts that come after. When such cancels can come, the review reads leave this
# time free too, but never more than half of what is left (record 0138). A slow read that is already
# running can still use some.
CANCEL_RESERVE_SECONDS = 300
# Events whose old queued runs may leave the release count once they are proven to have no jobs.
# Measured on push and dynamic (code scanning) runs too: the forge can keep one queued for weeks.
# Other events, such as pull requests, always count: none was measured to stay queued like that.
STALE_EVENTS = ("workflow_dispatch", "push", "dynamic")
# Leave time for later repositories even when many foreign producers are slow to read.
PRODUCER_READ_SECONDS = 120
MAX_PAGES = 20
JWT_SECONDS = 540
REPOSITORY_NOT_FOUND = object()
MAX_REPOSITORY_ENTRIES = 50
MAX_REGENERATE_WORKFLOWS = 10
DEFAULT_REGENERATE_WORKFLOWS = (
    ".github/workflows/regenerate.yml .github/workflows/generated-files.yml"
)
ARTIFACT_PAGE = 100
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024
DEFAULT_PORTS = {"http": 80, "https": 443}
# NIST SP 800-57 Part 1: 112-bit security is 2048-bit RSA; OpenSSF Best Practices crypto_keylength.
MIN_KEY_BITS = 2048
# The cap bounds the input; the writer thread fills the pipe while openssl reads,
# so the pipe's capacity does not matter.
MAX_KEY_CHARS = 16384
# Metadata read lets repository tokens read collaborator permissions (ADR-0077).
WRITE_RIGHTS = {
    "metadata": "read",
    "actions": "read",
    "contents": "write",
    "pull_requests": "write",
    "workflows": "write",
    "checks": "read",
}
READ_RIGHTS = {
    "metadata": "read",
    "contents": "read",
    "pull_requests": "read",
    "checks": "read",
}
STATUS_RIGHTS = {"statuses": "read"}
ISSUE_RIGHTS = {"issues": "write"}
CLOSE_DAYS = 7
LIST_RIGHTS = {"metadata": "read"}
METHODS = ("SQUASH", "MERGE")
# The sweep's GraphQL documents; the rules module keeps only the pull query (ADR-0082).
MERGE_STATE = """
query MergeState($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      mergeStateStatus
    }
  }
}
"""
LANDER_LEASE = """
query LanderLease($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    landerLease: label(name: "merge-train: lander lease") { description }
  }
}
"""
# The app's own label can sit behind the label changes of another tool (record 0148).
OLDER_EVENT_PAGES = 5
OLDER_EVENT_PULLS = 20
HOLD_EVENTS = """
query HoldEvents($owner: String!, $name: String!, $number: Int!, $before: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      managed: timelineItems(
        itemTypes: [LABELED_EVENT, CONVERT_TO_DRAFT_EVENT], last: 100, before: $before
      ) {
        pageInfo { hasPreviousPage startCursor }
        nodes {
          __typename
          ... on LabeledEvent { createdAt actor { __typename login } label { name } }
          ... on ConvertToDraftEvent { createdAt actor { __typename login } }
        }
      }
    }
  }
}
"""
RETRY_HISTORY = """
query RetryHistory($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      headRefOid baseRefOid
      commits(last: 20) { nodes { commit { ...Attempt } } }
      timelineItems(last: 20, itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT]) {
        nodes { ... on HeadRefForcePushedEvent { beforeCommit { ...Attempt } } }
      }
    }
  }
}
fragment Attempt on Commit {
  oid
  checkSuites(first: 30) {
    nodes {
      databaseId conclusion createdAt app { slug }
      workflowRun { databaseId workflow { databaseId name } }
    }
  }
}
"""
COMMITS = """
query Commits($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      headRefOid
      commits(first: 100) {
        totalCount
        nodes { commit { message parents { totalCount } } }
      }
    }
  }
}
"""
# The newest merged pull requests and the issues each one closes, for the close step.
MERGED = """
query Merged($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: MERGED, first: 10, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number mergedAt
        mergedBy { login }
        mergeCommit { oid }
        closingIssuesReferences(first: 25) {
          nodes {
            number state
            repository { nameWithOwner }
            timelineItems(itemTypes: [REOPENED_EVENT], last: 5) {
              nodes { ... on ReopenedEvent { createdAt } }
            }
          }
        }
      }
    }
  }
}
"""
MERGE = """
mutation Merge($id: ID!, $oid: GitObjectID!, $method: PullRequestMergeMethod!,
         $headline: String, $body: String) {
  mergePullRequest(
    input: {pullRequestId: $id, expectedHeadOid: $oid, mergeMethod: $method,
            commitHeadline: $headline, commitBody: $body}
  ) {
    pullRequest { merged }
  }
}
"""
# A default branch with a merge queue refuses a direct merge; the queue lands it.
ENQUEUE = """
mutation Enqueue($id: ID!, $oid: GitObjectID!) {
  enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $oid}) {
    mergeQueueEntry { state }
  }
}
"""
QUEUE_ENTRY = """
query QueueEntry($id: ID!) {
  node(id: $id) {
    ... on PullRequest { isInMergeQueue mergeQueueEntry { id headCommit { oid } } }
  }
}
"""
QUEUE_THREADS = """
query QueueThreads($id: ID!) {
  node(id: $id) {
    ... on PullRequest {
      headRefOid
      reviewThreads(first: 100) { totalCount nodes { isResolved } }
    }
  }
}
"""
HEAD_SUITES = """
query HeadSuites($id: ID!, $after: String) {
  node(id: $id) {
    ... on PullRequest {
      commits(last: 1) {
        nodes {
          commit {
            oid
            checkSuites(first: 100, after: $after) {
              pageInfo { hasNextPage endCursor }
              nodes {
                databaseId conclusion createdAt app { slug }
                workflowRun { databaseId workflow { databaseId } }
              }
            }
          }
        }
      }
    }
  }
}
"""
QUEUE_COMMENTS = """
query QueueComments($id: ID!) {
  node(id: $id) {
    ... on PullRequest {
      comments(first: 100) { totalCount nodes { body author { login __typename } } }
    }
  }
}
"""
# Dequeue a pull request from the merge queue.
DEQUEUE = """
mutation Dequeue($id: ID!) {
  dequeuePullRequest(input: {id: $id}) {
    mergeQueueEntry { id }
  }
}
"""
ARM = """
mutation Arm($id: ID!, $oid: GitObjectID!, $method: PullRequestMergeMethod!,
         $headline: String, $body: String) {
  enablePullRequestAutoMerge(
    input: {pullRequestId: $id, expectedHeadOid: $oid, mergeMethod: $method,
            commitHeadline: $headline, commitBody: $body}
  ) {
    pullRequest { autoMergeRequest { enabledAt } }
  }
}
"""
DISARM = """
mutation Disarm($id: ID!) {
  disablePullRequestAutoMerge(input: {pullRequestId: $id}) {
    pullRequest { autoMergeRequest { enabledAt } }
  }
}
"""
DRAFT = """
mutation Draft($id: ID!) {
  convertPullRequestToDraft(input: {pullRequestId: $id}) {
    pullRequest { isDraft }
  }
}
"""
READY = """
mutation Ready($id: ID!) {
  markPullRequestReadyForReview(input: {pullRequestId: $id}) {
    pullRequest { isDraft }
  }
}
"""
COMMIT_MUTATION = """
mutation CreateCommit($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) {
    commit { oid }
  }
}
"""
# An answer to a write that does not say what the write did; None is a value of the forge.
WRITE_UNKNOWN = object()
ACCEPTABLE = ("UNSTABLE", "HAS_HOOKS")
NO_NEW_COMMITS = "There are no new commits on the base branch."
CONFLICT = "merge conflict between base and head"
MERGE_IN_PROGRESS = "Merge already in progress"
# Compared in lower case: the forge has written both "Pull request" and "Pull Request".
NOT_MERGEABLE = "pull request is not mergeable"
UNGRANTED = "The permissions requested are not granted"
SKIP_UNSIGNED = "skipped: dependency update without Signed-off-by, a person lands it"
SKIP_UNSIGNED_ASKED = (
    "skipped: dependency update without Signed-off-by, asked its update bot to recreate it"
)
SKIP_UNSIGNED_WOULD_ASK = (
    "would ask: dependency update without Signed-off-by, would ask its update bot to recreate it"
)
SKIP_UNSIGNED_WAITING = (
    "skipped: dependency update without Signed-off-by, waiting for its update bot to recreate it"
)
SKIP_UNSIGNED_STILL = (
    "skipped: dependency update still without Signed-off-by after its update bot "
    "recreated it; that bot's config adds none"
)
SKIP_UNSIGNED_LABELS_INCOMPLETE = (
    "skipped: dependency update without Signed-off-by, labels not fully read, no recreate asked"
)
HOLD_LABELS_INCOMPLETE = "labels not fully read"
SKIP_UNSIGNED_HEAD_MOVED = (
    "skipped: dependency update without Signed-off-by, head moved since the sweep read, "
    "no recreate asked"
)
FILES_REFUSED = "generated files refused: "
SKIP_UNSIGNED_BOT = "skipped: bot pull request without Signed-off-by, its producer signs it"
REGENERATION_REQUESTED_LABEL = "merge-train: regeneration requested"
REVIEW_BODY = "review body: "
QUEUE_MESSAGE = "The merge train removed this pull request from the queue. Reason: "
UNEXPECTED_SHAPE = f"{REVIEW_BODY}cannot read: the answer has an unexpected shape: "
# Pull requests whose review bodies one run reads in one repository (ADR-0070); more only
# when auto-merge is on for more of them (ADR-0138).
REVIEW_READS = 10
# Of these, the reads in serving order; the others change with each run (ADR-0138).
REVIEW_FIRST = 5
# Time for the review reads of one repository, and for holds after a refused one; later
# repositories need the sweep too (ADR-0138).
REVIEW_READ_SECONDS = 300
# advance arms at most one pull per sweep; a small allowance covers held candidates before it.
ARMING_READS = 3
# Distinct maintainer logins whose rights one pull request checks (ADR-0077).
ANSWER_RIGHTS = 5
# What the forge answers as the permission of an account. It writes maintain as write and
# triage as read.
COLLABORATOR_RIGHTS = ("admin", "write", "read", "none")
# Association only orders the permission reads; it never decides an answer, because an
# organisation member with private membership can show as CONTRIBUTOR (ADR-0077).
ANSWER_ASSOCIATION_RANK = {
    "OWNER": 0,
    "MEMBER": 0,
    "COLLABORATOR": 0,
    "CONTRIBUTOR": 1,
}
# Any other or missing association ranks after every listed one.
ANSWER_UNRANKED = max(ANSWER_ASSOCIATION_RANK.values()) + 1
REVIEW_BODIES = """
query ReviewBodies($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      headRefOid
      author { login }
      reviews(first: 100) {
        totalCount
        nodes {
          databaseId state body submittedAt updatedAt url authorAssociation
          author { login __typename } commit { oid }
        }
      }
      comments(first: 100) {
        totalCount
        nodes { body createdAt updatedAt url authorAssociation author { login __typename } }
      }
      commits(first: 100) {
        totalCount
        nodes { commit { message committedDate } }
      }
      headChecks: commits(last: 1) {
        totalCount
        nodes {
          commit {
            oid
            coderabbit: checkSuites(first: 5, filterBy: {appId: 347564}) {
              totalCount
              nodes {
                app { slug databaseId }
                checkRuns(first: 5, filterBy: {checkName: "CodeRabbit"}) {
                  totalCount
                  nodes { name status conclusion summary }
                }
              }
            }
            sourcery: checkSuites(first: 5, filterBy: {appId: 48477}) {
              totalCount
              nodes {
                app { slug databaseId }
                checkRuns(first: 5, filterBy: {checkName: "Sourcery review"}) {
                  totalCount
                  nodes { name status conclusion summary }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""
# The kind of each value that REVIEW_BODIES asks for, and whether it may be null. The readers
# skip what they do not know, so a value of another kind could hide a finding. A null that is
# allowed here clears nothing: the readers then see no answer, no review of the head or no check.
REVIEW_FIELD_KINDS = {
    **dict.fromkeys(("headRefOid", "login", "__typename", "body", "state", "oid"), (str, False)),
    **dict.fromkeys(("message", "slug", "name", "status"), (str, False)),
    **dict.fromkeys(("submittedAt", "createdAt", "updatedAt", "committedDate"), (str, True)),
    **dict.fromkeys(("url", "authorAssociation", "conclusion", "summary"), (str, True)),
    "databaseId": (int, False),
    "totalCount": (int, True),
}
# The apps of the check suites; without one, a failed check could pass as one of another app.
REVIEW_OBJECTS_NEEDED = frozenset({"app"})
REVIEW_QUERY_DEPTH = 12
_CODERABBIT_COUNTS = re.compile(
    r"(?:Nitpick|Outside diff range|Duplicate|Additional) comments(?::\s*|\s+\()(\d+)"
)
# Sections and group labels of a CodeRabbit body whose findings have review threads, plus
# failed pre-merge checks. Any other one holds the pull request (decision record 0138).
_CODERABBIT_HEADINGS = frozenset({"review comments", "actionable comments", "inline comments"})
_CODERABBIT_LABELS = frozenset({"", "critical", "major", "minor", "trivial", "failed"})
_CODERABBIT_GROUPS = frozenset(
    {
        "",
        "architecture context",
        "autofix",
        "commits",
        "files ignored due to path filters",
        "files selected for processing",
        "files skipped from review as they are similar to previous changes",
        "files with no reviewable changes",
        "pre-merge checks",
        "prompt for ai agents",
        "prompt for all review comments with ai agents",
        "prompt to fix all issues",
        "prompt to fix issue",
        "prompt to fix issues",
        "prompt to fix review comments",
        "review info",
        "run configuration",
        "suggested fix",
    }
)
# One attribute with its value. The search goes on after the value, so text in it is no attribute.
_ATTRIBUTE = re.compile(
    r"""(?<![^\s"'<>/=])([^\s"'<>/=]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>]+))""", re.A
)
# The tag grammar of CommonMark, without "<" and ">" in a value. A tag that does not fit is
# unreadable, never shorter.
_TAG_ATTRIBUTES = r"""(?:\s+[a-z_:][\w.:-]*(?:\s*=\s*(?:[^\s"'=<>`]+|"[^<>"]*"|'[^<>']*'))?)*\s*"""
_SUMMARY_TAG = re.compile(rf"<(/?)summary{_TAG_ATTRIBUTES}>", re.I | re.A)
_SUMMARY_START = re.compile(r"</?summary(?=[\s/>])", re.I | re.A)
_TAG = re.compile(rf"</?[a-z][a-z0-9-]*{_TAG_ATTRIBUTES}/?>", re.I | re.A)
# Emoji and blanks before a title. An ASCII sign stays in the title, because it can open a
# comment, code or a link that hides the end of the <summary>. U+2139 is a letter in Unicode.
_LEADING_SIGNS = re.compile(r"(?:(?=[^\x00-\x7f])\W|[ \u2139])*")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_SOURCERY_MARKERS = re.compile(
    r"high level feedback|## Overall Comments|security issue|"
    r"Needs a human reviewer|Approval pending",
    re.I,
)
_SOURCERY_LINKED_MET = re.compile(r"(\d{1,6})\s{1,8}of\s{1,8}(\d{1,6})\s{1,8}met", re.I)
_SOURCERY_CLEAN_OPENERS = (
    "Hey - I've found",
    "Hey - I've reviewed your changes",
    "### Sourcery assessment",
)
_UNCHECKED_BOX = re.compile(r"^- \[ \] ", re.M)
_BODY_REVIEW_STATES = frozenset({"COMMENTED", "CHANGES_REQUESTED", "APPROVED"})


class RefusedError(Exception):
    """A forge call that failed or was refused."""

    unsigned_bots = ()
    section = ()


class UnreadError(RefusedError):
    """A transient forge read failure that persisted through the last attempt."""


class ReadTimeOverError(RefusedError):
    """A read that its time cut, or that failed and has no time left for another attempt."""


class UnsignedBotError(RefusedError):
    """A pull request whose commits carry no sign-off; the train skips it."""

    def __init__(self, message, note=SKIP_UNSIGNED):
        """Record the refusal message and the user-facing skip note."""
        super().__init__(message)
        self.note = note


class MergeInProgressError(RefusedError):
    """The forge answered that it is already merging the pull request."""


class UngrantedError(RefusedError):
    """The installation has not accepted one or more requested token permissions."""


class InvalidSettingError(Exception):
    """A setting outside its allowed values."""


class GraphQLDocumentError(Exception):
    """A train GraphQL document is invalid."""


def check_session_hold_hours(raw, error_cls=ValueError):
    """Maximum hold per update, whole hours from 1 to 48."""
    if not re.fullmatch(r"[0-9]{1,2}", raw) or not 1 <= int(raw) <= 48:
        raise error_cls(f"session_hold_hours is {raw!r}, not a whole number from 1 to 48")
    return int(raw)


def check_ready_batch(raw, error_cls=ValueError):
    """Maximum held drafts readied per repository per sweep, whole number from 1 to 100."""
    if not re.fullmatch(r"[0-9]{1,3}", raw) or not 1 <= int(raw) <= READY_BATCH_LIMIT:
        # Bounded per repository per sweep like session_hold_hours (ADR-0106);
        # anything outside 1..100 stops before any forge request (exit 3).
        raise error_cls(f"ready_batch is {raw!r}, not a whole number from 1 to {READY_BATCH_LIMIT}")
    return int(raw)


def session_candidate(pull, default_branch, conf, replaced=frozenset()):
    """An open, unheld, unsuperseded session branch whose checks have not gone red."""
    author = pull.get("author") or {}
    labels = label_names(pull)
    return (
        isinstance(author, dict)
        and author.get("login") in conf["session_authors"]
        and pull.get("state", "OPEN") == "OPEN"
        and not pull["isDraft"]
        and not pull["isCrossRepository"]
        and pull["baseRefName"] == default_branch
        and not pull["headRefName"].startswith(conf["dependency"])
        and not labels & conf["hold"]
        and "superseded" not in labels
        and pull["number"] not in replaced
        and not is_red(pull)
    )


def runs_pending(pull):
    """Whether the newest run of a workflow on the head commit has not finished yet.

    Only suites of workflow runs count: an app suite that never runs stays open forever.
    A full page of suites counts as pending unless read_full_suites read the pages after it:
    a running suite may sit past it.
    """
    nodes = pull["latest"]["nodes"]
    connection = nodes[-1]["commit"]["checkSuites"] if nodes else {"nodes": []}
    suites = connection["nodes"]
    if len(suites) >= SUITE_PAGE and connection.get("complete") is not True:
        return True
    return any(
        suite.get("workflowRun") and suite["conclusion"] is None
        for suite in newest_suites(suites).values()
    )


def session_waiting(pull, default_branch, conf, replaced=frozenset()):
    """A session PR ready to land, behind, or blocked only by pending checks (record 0079)."""
    if not session_candidate(pull, default_branch, conf, replaced):
        return False
    if pull.get("reviewDecision") in REVIEW_BLOCKS:
        return False
    state = pull["mergeStateStatus"]
    if state in conf["accept"]:
        return required_status_hold(pull, conf) is None
    return state == "BEHIND" or (state == "BLOCKED" and runs_pending(pull))


def session_hold_expired(pull, conf, now):
    """The earliest session label event bounds this update's hold across later runs.

    Events come oldest first. A full page without the event cannot prove the hold is
    within the bound, so the update counts as expired and is released.
    """
    nodes = (pull.get("holds") or {}).get("nodes", [])
    stamps = [
        datetime.fromisoformat(event["createdAt"])
        for event in nodes
        if event and (event.get("label") or {}).get("name") == SESSION_HOLD_LABEL
    ]
    if not stamps:
        return len(nodes) >= HOLD_EVENT_PAGE
    return now - min(stamps) >= conf["session_hold"]


def readable_rule_types(rules):
    """Both linear_history and the session hold need a list of named rules."""
    nodes = rules.get("nodes") if isinstance(rules, dict) else None
    return isinstance(nodes, list) and all(
        isinstance(node, dict)
        and isinstance(node.get("type"), str)
        and re.fullmatch(r"[A-Z][A-Z0-9_]*", node["type"])
        for node in nodes
    )


def rule_strict(rule):
    """Whether one rule requires a fresh head, or None for an incomplete rule."""
    match rule:
        case {"type": str(kind), "parameters": None | dict() as params}:
            if kind != "REQUIRED_STATUS_CHECKS":
                return False
            strict = (params or {}).get("strictRequiredStatusChecksPolicy")
            return strict if isinstance(strict, bool) else None
    return None


def default_branch_strict(env, repo, conf):
    """Whether the default branch requires an up-to-date head, or None if unknown (ADR-0155)."""
    ref = repo["defaultBranchRef"]
    name = ref.get("name")
    if not isinstance(name, str) or not name:
        return None
    pulls = repo["pullRequests"]["nodes"]
    if any(p["baseRefName"] == name and p["mergeStateStatus"] == "BEHIND" for p in pulls):
        return True
    match ref.get("rules"):
        case {"pageInfo": {"hasNextPage": False}, "nodes": list(nodes)} if len(nodes) <= 50:
            policies = [rule_strict(rule) for rule in nodes]
        case _:
            return None
    if True in policies:
        return True
    if not all(policy is False for policy in policies):
        return None

    branch = urllib.parse.quote(name, safe="")
    url = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/branches/{branch}"
    deadline = time.monotonic() + TIMEOUT
    if (started := conf.get("sweep_started")) is not None:
        deadline = min(deadline, started + SWEEP_SECONDS)
    try:
        answer = call(url, env["TRAIN_TOKEN"], "GET", redirect=False, deadline=deadline)
        if time.monotonic() >= deadline:
            raise ReadTimeOverError(f"GET {url}: branch read deadline spent")
        match answer:
            case {"protection": {"enabled": False}}:
                return False
            case {"protection": {"enabled": True}}:
                raise RefusedError(f"GET {url}: classic protection may require a fresh head")
            case _:
                raise RefusedError(f"GET {url}: expected a boolean protection.enabled")
    except RefusedError as err:
        conf.setdefault("section_notes", []).append(
            f"note: base freshness unreadable: {refusal_line(err)}"
        )
        return None


def session_hold(env, repo, rows, conf, now):
    """Why updates wait, updates to hold and release, and whether the base demands freshness."""
    default_branch = repo["defaultBranchRef"]["name"]
    replaced = superseded(repo["pullRequests"]["nodes"])
    sessions = [pull for pull, _ in rows if session_waiting(pull, default_branch, conf, replaced)]
    marked = [
        pull
        for pull, _ in rows
        if SESSION_HOLD_LABEL in label_names(pull) and own_hold(pull, conf, SESSION_HOLD_LABEL)
    ]
    unread = repo["pullRequests"]["pageInfo"]["hasNextPage"] and bool(conf["session_authors"])
    if not (sessions or unread or marked):
        return None, [], [], None
    # The second plan after the older events uses the answer of the first (record 0155).
    if "baseStrict" not in repo:
        repo["baseStrict"] = default_branch_strict(env, repo, conf)
    strict = repo["baseStrict"]
    if strict is False:
        return None, [], marked, strict
    if sessions:
        why = f"session pull request #{sessions[0]['number']} waits"
    elif unread:
        # A waiting session may sit past the pages read: hold, still bounded per update.
        why = "a session pull request past the pages read may wait"
    else:
        return None, [], marked, strict
    release = [
        pull for pull in marked if is_security(pull, conf) or session_hold_expired(pull, conf, now)
    ]
    hold = [
        pull
        for pull, _ in rows
        if dependency_hold_target(pull, default_branch, conf, SESSION_HOLD_LABEL)
        and not session_hold_expired(pull, conf, now)
    ]
    return why, hold, release, strict


def write_key(write_end, key):
    """Write an app key to the write end of an os.pipe and close it."""
    try:
        pipe = os.fdopen(write_end, "w")
    except OSError:
        os.close(write_end)
        return
    try:
        pipe.write(key)
    except OSError:
        # BrokenPipeError when openssl exits without reading all of it ends the write.
        # Handled in caller: openssl's exit status reports the short key.
        pass
    finally:
        with contextlib.suppress(OSError):
            pipe.close()


@contextlib.contextmanager
def key_pipe(key):
    """Stream a key into an os.pipe and yield the read end file descriptor.

    Exactly one writer thread per call runs daemonized while openssl reads.
    The writer thread fills the pipe while openssl reads, so the pipe's capacity
    does not matter.
    """
    read_end, write_end = os.pipe()
    writer = threading.Thread(
        target=write_key,
        args=(write_end, key),
        daemon=True,
    )
    try:
        writer.start()
    except RuntimeError as err:
        os.close(read_end)
        os.close(write_end)
        raise OSError(0, f"failed to start key writer thread: {err}") from err
    try:
        yield read_end
    finally:
        os.close(read_end)
        writer.join(TIMEOUT)


def os_failure(err):
    """Format an OSError as its exception type and description."""
    return (
        f"{type(err).__name__}: {err.strerror}" if err.strerror else f"{type(err).__name__}: {err}"
    )


def key_bits(key):
    """The bit length of an RSA private key, read through a pipe via openssl pkey."""
    openssl = shutil.which("openssl")
    if not openssl:
        raise InvalidSettingError("openssl is not on the runner: the app key cannot be verified")
    try:
        with key_pipe(key) as read_end:
            done = subprocess.run(
                ["openssl", "pkey", "-in", f"/dev/fd/{read_end}", "-noout", "-text_pub"],
                executable=openssl,
                capture_output=True,
                pass_fds=(read_end,),
                timeout=TIMEOUT,
                check=False,
                text=True,
            )
    except subprocess.TimeoutExpired as err:
        raise InvalidSettingError(
            f"openssl timed out after {TIMEOUT} seconds reading the app key; "
            f"at least {MIN_KEY_BITS} bits are required"
        ) from err
    except OSError as err:
        failure = os_failure(err)
        raise InvalidSettingError(
            f"openssl failed reading the app key ({failure}); "
            f"at least {MIN_KEY_BITS} bits are required"
        ) from err
    if done.returncode != 0 or not done.stdout:
        return None
    lines = done.stdout.splitlines()
    if not any(line.startswith("Modulus:") for line in lines) or any(
        "PSS parameter" in line for line in lines
    ):
        raise InvalidSettingError(
            f"the app key must be an RSA key (PKCS#1 v1.5, RS256); "
            f"at least {MIN_KEY_BITS} bits are required"
        )
    match = re.search(r"Public-Key:\s*\((\d+)\s*bit\)", done.stdout)
    return int(match.group(1)) if match else None


def check_app_key(key):
    """Refuse an app key that is empty, too long, unreadable, not RSA or under MIN_KEY_BITS."""
    if "PRIVATE KEY-----" not in key:
        raise InvalidSettingError(
            "the app key is empty or no PEM key: the caller passes no secret, "
            "or the job runs outside the environment that holds it"
        )
    if len(key) > MAX_KEY_CHARS:
        raise InvalidSettingError(
            f"the app key is longer than {MAX_KEY_CHARS} characters: "
            f"at most {MAX_KEY_CHARS} are allowed"
        )
    bits = key_bits(key)
    if bits is None:
        raise InvalidSettingError(
            f"the app key could not be read by openssl; at least {MIN_KEY_BITS} bits are required"
        )
    if bits < MIN_KEY_BITS:
        raise InvalidSettingError(
            f"the app key has {bits} bits; at least {MIN_KEY_BITS} are required"
        )


def check_regenerate_label(raw, error_cls=InvalidSettingError):
    """The label that asks the update bot to recreate an unsigned dependency update."""
    if "," in raw or "\n" in raw:
        raise error_cls(f"regenerate_label is {raw!r}, must not contain a comma or newline")
    if len(raw) > 50:
        raise error_cls(f"regenerate_label is {len(raw)} characters, at most 50 are allowed")
    return raw


def check_regenerate_workflows(raw):
    """Validate full producer paths, counting duplicate entries toward the limit."""
    paths = raw.split(maxsplit=MAX_REGENERATE_WORKFLOWS)
    if len(paths) > MAX_REGENERATE_WORKFLOWS:
        raise InvalidSettingError(
            f"regenerate_workflows accepts at most {MAX_REGENERATE_WORKFLOWS} entries"
        )
    for path in paths:
        if not re.fullmatch(r"\.github/workflows/[A-Za-z0-9._-]+\.ya?ml", path):
            raise InvalidSettingError(f"regenerate_workflows has invalid path {path!r}")
    return frozenset(paths)


def check_onboarding_branches(raw):
    """Exact head names of update-bot onboarding pull requests."""
    return tuple(name for name in raw.split() if name)


def check_review_bots(value):
    """Allow only comma-separated forge logins, normalizing optional bot suffixes."""
    names = value.split(",")
    if len(names) > 100:
        raise InvalidSettingError("review_bots has more than 100 logins")
    logins = set()
    for name in names[:100]:
        login = name.strip()
        if not login:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?", login):
            raise InvalidSettingError(f"review_bots has invalid login {login!r}")
        logins.add(login.lower().removesuffix("[bot]"))
    return frozenset(logins)


def repository_setting(raw, setting="release_off"):
    """Count entries before deduplication. Only a hold list accepts an explicit empty read."""
    entries = raw.split()
    if setting == "held_repositories" and entries == ["none"]:
        return frozenset()
    if len(entries) > MAX_REPOSITORY_ENTRIES:
        raise InvalidSettingError(
            f"{setting} accepts at most {MAX_REPOSITORY_ENTRIES} entries, "
            f"extra entry {entries[MAX_REPOSITORY_ENTRIES]!r}"
        )
    return check_release_off(raw, InvalidSettingError, setting)


def checked_train_modes(env):
    """Validate the sweep mode, merge method, states and minimum age."""
    switch = env["TRAIN_SWITCH"]
    method = env["TRAIN_MERGE_METHOD"].upper()
    accept = env["TRAIN_ACCEPT_STATES"].upper().split()
    age = env["TRAIN_MIN_AGE_DAYS"]
    if switch not in ("on", "off"):
        raise InvalidSettingError(f"switch is {switch!r}, not on or off")
    if method not in METHODS:
        raise InvalidSettingError(f"merge_method is {method!r}, not one of {', '.join(METHODS)}")
    if any(state not in ACCEPTABLE for state in accept):
        raise InvalidSettingError(f"accept_states holds {accept}, allowed: {', '.join(ACCEPTABLE)}")
    if not age.isdigit() or int(age) > 30:
        raise InvalidSettingError(f"min_age_days is {age!r}, not a whole number from 0 to 30")
    return switch, method, accept, age


def settings(env):
    """The inputs of the workflow, each checked against an allow-list."""
    switch, method, accept, age = checked_train_modes(env)
    if not env.get("TRAIN_APP_CLIENT_ID", "").strip():
        raise InvalidSettingError("app_client_id is empty")
    check_app_key(env.get("TRAIN_APP_KEY", ""))
    hold = check_hold_labels(env["TRAIN_HOLD_LABELS"], InvalidSettingError)
    review = check_hold_labels(
        env.get("TRAIN_REVIEW_LABELS", "ai-review-open,ai-review-pending"),
        InvalidSettingError,
        "review_labels",
    )
    required_status = check_required_status(
        env.get("TRAIN_REQUIRED_STATUS", ""), InvalidSettingError
    )
    hours = check_session_hold_hours(env.get("TRAIN_SESSION_HOLD_HOURS", "4"), InvalidSettingError)
    ready_batch = check_ready_batch(env.get("TRAIN_READY_BATCH", "1"), InvalidSettingError)
    return {
        "switch": switch,
        "method": method,
        "accept": frozenset(("CLEAN", *accept)),
        "min_age": timedelta(days=int(age)),
        "release_age_repositories": check_release_off(
            env.get("TRAIN_RELEASE_AGE_REPOSITORIES", ""), InvalidSettingError
        ),
        "hold": frozenset(name for name in hold.split(",") if name),
        "review_labels": frozenset(name for name in review.split(",") if name),
        "dependency": tuple(env["TRAIN_DEPENDENCY_BRANCHES"].split()),
        "person": tuple(env["TRAIN_PERSON_BRANCHES"].split()),
        "release_off": repository_setting(env["TRAIN_RELEASE_OFF"]),
        "held_repositories": repository_setting(
            env.get("TRAIN_HELD_REPOSITORIES", ""), "held_repositories"
        ),
        "security": frozenset(name for name in env["TRAIN_SECURITY_LABELS"].split(",") if name),
        "client_id": env["TRAIN_APP_CLIENT_ID"].strip(),
        "required_status": required_status,
        "review_bots": check_review_bots(env.get("TRAIN_REVIEW_BOTS", "")),
        "session_authors": frozenset(
            name.strip() for name in env.get("TRAIN_SESSION_AUTHORS", "").split(",") if name.strip()
        ),
        "session_hold": timedelta(hours=hours),
        "ready_batch": ready_batch,
        "regenerate": check_regenerate_label(
            env.get("TRAIN_REGENERATE_LABEL", "rebase"), InvalidSettingError
        ),
        "regenerate_workflows": check_regenerate_workflows(
            env.get("TRAIN_REGENERATE_WORKFLOWS", DEFAULT_REGENERATE_WORKFLOWS)
        ),
        "onboarding": check_onboarding_branches(
            env.get("TRAIN_ONBOARDING_BRANCHES", "renovate/configure")
        ),
    }


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """An HTTP redirect handler that does not follow redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TimedReader(io.RawIOBase):
    """The bytes of one answer; each wait for the socket ends at the deadline.

    Status line, headers, chunk sizes and body all come through here.
    """

    def __init__(self, sock, raw, deadline):
        super().__init__()
        self.sock, self.raw, self.deadline = sock, raw, deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        timeout = attempt_timeout(self.deadline)
        if timeout is None:
            raise TimeoutError("read deadline reached before the end of the answer")
        self.sock.settimeout(timeout)
        return self.raw.readinto(buffer)

    def close(self):
        self.raw.close()
        super().close()


class TimedResponse(http.client.HTTPResponse):
    """An HTTP answer that is read up to a deadline."""

    def __init__(self, deadline, sock, *args, **options):
        super().__init__(sock, *args, **options)
        self.fp = io.BufferedReader(TimedReader(sock, self.fp.detach(), deadline))

    def begin(self):
        """Read the status line and the headers; a refusal counts from its status line.

        When its headers fail, it goes on as an answer without headers and text. The version
        is set only after a complete status line of a known version (issue 318).
        """
        try:
            super().begin()
        except (OSError, http.client.HTTPException):
            if not isinstance(self.version, int) or self.status < 400:
                raise
            self.headers = self.msg = http.client.HTTPMessage()
            self.chunked, self.chunk_left = False, None
            self.length, self.will_close = 0, True


def timed_connection(kind, deadline, host, *, timeout, **options):
    """A connection of this kind; a redirect gets only the time that is left."""
    timeout = attempt_timeout(deadline)
    if timeout is None:
        raise TimeoutError("read deadline reached before the connection")
    connection = kind(host, timeout=timeout, **options)
    connection.response_class = partial(TimedResponse, deadline)
    return connection


class TimedHTTP(urllib.request.HTTPHandler):
    """Open http addresses with a deadline."""

    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def http_open(self, req):
        return self.do_open(
            partial(timed_connection, http.client.HTTPConnection, self.deadline), req
        )


class TimedHTTPS(urllib.request.HTTPSHandler):
    """Open https addresses with a deadline; certificates are checked as by default."""

    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, req):
        kind = http.client.HTTPSConnection
        return self.do_open(partial(timed_connection, kind, self.deadline), req)


class Redirect(dict):
    """The unfollowed redirect of a request; a type no JSON answer can have."""


def error_text(err, deadline=None):
    """At most ERROR_TEXT characters of a refused request's body, or why it could not be read."""
    try:
        content = read_body(err, deadline, 4 * ERROR_TEXT)
    except (OSError, http.client.HTTPException) as failure:
        return f"(body unreadable: {failure!r})"
    else:
        return content.decode(errors="replace")[:ERROR_TEXT]


def transient(err):
    """Retry gateway failures, connection errors, timeouts and cut bodies (record 0080)."""
    cause = err.__cause__
    if isinstance(cause, urllib.error.HTTPError):
        return cause.code in RETRY_CODES
    if isinstance(cause, urllib.error.URLError):
        cause = cause.reason
    return isinstance(cause, (ConnectionError, TimeoutError, http.client.IncompleteRead))


def attempt_timeout(deadline):
    """Socket wait for the next attempt, or None once a deadline is reached."""
    if deadline is None:
        return TIMEOUT
    remaining = deadline - time.monotonic()
    return min(TIMEOUT, remaining) if remaining > 0 else None


def retry_timeout(deadline, err):
    """Sleep before a GET retry and return the next timeout, or raise UnreadError."""
    if deadline is not None and time.monotonic() + READ_BACKOFF_SECONDS >= deadline:
        raise UnreadError(str(err)) from err.__cause__
    time.sleep(READ_BACKOFF_SECONDS)
    timeout = attempt_timeout(deadline)
    if timeout is None:
        raise UnreadError(str(err)) from err.__cause__
    return timeout


def call(url, token=None, method="POST", body=None, raw=False, redirect=True, *, deadline=None):
    """One request to the forge; a GET is tried again after a gateway error or a dropped
    connection, at most READ_ATTEMPTS times. Any other method runs once (record 0080)."""
    timeout = attempt_timeout(deadline)
    if timeout is None:
        # The cause makes it a passing failure, which is what read_in_time asks for.
        spent = TimeoutError("read deadline spent")
        raise RefusedError(f"{method} {url}: {spent}") from spent
    retries = READ_ATTEMPTS - 1 if method == "GET" else 0
    for _ in range(retries):
        try:
            return request_once(url, token, method, body, raw, redirect, timeout, deadline)
        except RefusedError as err:
            if not transient(err):
                raise
            timeout = retry_timeout(deadline, err)
    try:
        return request_once(url, token, method, body, raw, redirect, timeout, deadline)
    except RefusedError as err:
        if method == "GET" and transient(err):
            raise UnreadError(str(err)) from err.__cause__
        raise


def read_body(answer, deadline=None, limit=None):
    """The body, up to the limit; a further piece after the deadline times out.

    Without a limit it is one byte over the artifact cap, so the caller can see an excess.

    The socket timeout bounds each wait, not their sum, so the clock is checked between the
    pieces read1 returns; TimedReader ends the waits inside one piece. A body that is
    complete after its first piece is used even after the deadline.
    """
    if limit is None:
        limit = MAX_ARTIFACT_BYTES + 1
    if deadline is None:
        return answer.read(limit)
    content = bytearray()
    while len(content) < limit:
        part = answer.read1(min(READ_CHUNK_BYTES, limit - len(content)))
        if not part:
            break
        if content and time.monotonic() >= deadline:
            raise TimeoutError("read deadline reached before the end of the body")
        content += part
    return bytes(content)


def request_once(url, token, method, body, raw, redirect, timeout=TIMEOUT, deadline=None):
    """One request to the forge; the parsed answer, or RefusedError with what it said."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    timed = () if deadline is None else (TimedHTTP(deadline), TimedHTTPS(deadline))
    forge_opener = (
        urllib.request.build_opener(*timed)
        if redirect
        else urllib.request.build_opener(NoRedirect, *timed)
    )
    try:
        with forge_opener.open(request, timeout=timeout) as answer:
            content = read_body(answer, deadline)
            if len(content) > MAX_ARTIFACT_BYTES:
                raise RefusedError(f"{method} {url}: response exceeds {MAX_ARTIFACT_BYTES} bytes")
            # read(amt) returns a short body without error if the peer closes early.
            length = answer.headers.get("Content-Length", "")
            if length.isdigit() and len(content) != int(length):
                # The cause makes a cut body transient: a read is tried again, a write is not.
                cut = http.client.IncompleteRead(content, int(length) - len(content))
                message = f"{method} {url}: body cut: {len(content)} of {length} bytes"
                raise RefusedError(message) from cut
            if raw:
                return content
    except urllib.error.HTTPError as err:
        try:
            if not redirect and err.code in (301, 302, 303, 307, 308):
                loc = err.headers.get("Location")
                return Redirect(location=urllib.parse.urljoin(url, loc) if loc else "")
            message = f"{method} {url}: HTTP {err.code} {error_text(err, deadline)}"
            raise RefusedError(message) from err
        finally:
            err.close()
    except (OSError, http.client.HTTPException) as err:
        # URLError, timeouts and dropped connections (RemoteDisconnected) refuse this call only.
        # A malformed status line may read "HTTP 403": callers look for that text (issue 318).
        garbled = isinstance(err, http.client.BadStatusLine) and not isinstance(err, OSError)
        detail = "malformed status line" if garbled else err
        raise RefusedError(f"{method} {url}: {type(err).__name__}: {detail}") from err
    with refuse_garbled(f"{method} {url}"):
        text = content.decode()
        return json.loads(text) if text else {}


def graphql_name(query):
    """Every train document declares its operation before the variables or selection."""
    operation = re.match(r"\s*(?:query|mutation)\s+([A-Za-z_]\w*)\b", query)
    if operation is None:
        raise GraphQLDocumentError("anonymous GraphQL operation")
    return operation[1]


def graphql(env, query, variables, *, deadline=None):
    prefix = f"graphql {graphql_name(query)}: "
    try:
        answer = call(
            env["GITHUB_GRAPHQL_URL"],
            env["TRAIN_TOKEN"],
            body={"query": query, "variables": variables},
            deadline=deadline,
        )
    except RefusedError as err:
        err.args = (prefix + str(err),)
        raise
    if not isinstance(answer, dict):
        raise RefusedError(f"{prefix}GraphQL: the answer is not a JSON object")
    errors = answer.get("errors")
    if errors is not None and (
        not isinstance(errors, list) or not all(isinstance(error, dict) for error in errors)
    ):
        raise RefusedError(f"{prefix}GraphQL: malformed error list: {json.dumps(errors)[:500]}")
    if errors and all(
        error.get("type") == "UNPROCESSABLE" and error.get("message") == MERGE_IN_PROGRESS
        for error in errors
    ):
        raise MergeInProgressError(f"{prefix}GraphQL: {json.dumps(errors)[:500]}")
    if errors or "data" not in answer:
        raise RefusedError(f"{prefix}GraphQL: {json.dumps(errors)[:500]}")
    return answer["data"]


def written(answer, *keys):
    """The value under keys in the answer to a write, or WRITE_UNKNOWN when it is not there."""
    for key in keys:
        if not isinstance(answer, dict) or key not in answer:
            return WRITE_UNKNOWN
        answer = answer[key]
    return answer


def write_state(env, query, pull):
    """The answer to a write that sets the state of one pull."""
    return graphql(env, query, {"id": pull["id"]})


def pull_page_budget_message(query):
    return f"graphql {graphql_name(query)}: sweep budget of {SWEEP_SECONDS} s spent before the read"


def add_refusal_context(err, context):
    """Insert context, if any, after the operation name; the exception and cause stay."""
    if not context:
        return
    message = str(err)
    if message.startswith("graphql "):
        operation, _, reason = message.partition(": ")
        err.args = (f"{operation}: {context}: {reason}",)
    else:
        err.args = (f"{context}: {message}",)


@contextlib.contextmanager
def read_in_time(deadline):
    """Raise ReadTimeOverError when a passing failure leaves no time to repeat the read.

    transient names the passing failures; a read that the deadline cut is one of them. Every
    other refusal, such as HTTP 403 or an error in a complete GraphQL answer, stays what it
    is at any time.
    """
    try:
        yield
    except RefusedError as err:
        if deadline is None or not transient(err):
            raise
        if time.monotonic() + READ_BACKOFF_SECONDS < deadline:
            raise
        raise ReadTimeOverError(str(err)) from err


def read_graphql(env, query, variables, *, started=None, deadline=None):
    """A GraphQL read; a gateway error, a dropped connection or a cut body is tried again,
    at most READ_ATTEMPTS times (record 0080). Mutations go through graphql and run once.
    A deadline ends a running answer too; started only stops the next attempt."""
    for attempt in range(1, READ_ATTEMPTS + 1):
        try:
            with read_in_time(deadline):
                return graphql(env, query, variables, deadline=deadline)
        except RefusedError as err:
            if not transient(err):
                raise
            if attempt == READ_ATTEMPTS:
                raise UnreadError(str(err)) from err.__cause__
            time.sleep(READ_BACKOFF_SECONDS)
            if started is not None and over_budget(started):
                raise ReadTimeOverError(f"{pull_page_budget_message(query)} after {err}") from err


@contextlib.contextmanager
def refuse_garbled(what):
    """Refuse a complete answer that cannot be decoded as UTF-8 JSON.

    request_once decodes every answer here, so each caller gets a refusal that names the request.
    """
    try:
        yield
    except (ValueError, RecursionError) as err:
        raise RefusedError(f"{what}: the answer is not valid JSON: {err}") from err


UNUSABLE = "an answer the train cannot use"
LIBRARY = os.path.dirname(os.__file__) + os.sep


@contextlib.contextmanager
def refuse_unusable(what):
    """Refuse what an answer of another shape does to the code that reads it.

    One such answer must not end the sweep and lose the report of the writes before it. The
    refusal names the last place outside the Python library, because a defect of the train
    ends here too.
    """
    try:
        yield
    except (AttributeError, LookupError, RecursionError, TypeError, ValueError) as err:
        frames = traceback.extract_tb(err.__traceback__)
        place = [f for f in frames if not f.filename.startswith((LIBRARY, "<frozen"))][-1]
        where = f"{place.name}, {os.path.basename(place.filename)} line {place.lineno}"
        raise RefusedError(f"{what}: {type(err).__name__}: {err} ({where})") from err


def read_page_data(env, query, variables, started):
    """One pull page answer; `started` is None for a page that can still be split."""
    name = f"graphql {graphql_name(query)}"
    if started is None:
        data = graphql(env, query, variables)
    else:
        data = read_graphql(env, query, variables, started=started)
    if not isinstance(data, dict):
        raise RefusedError(f"{name}: data must be an object")
    return data


@dataclass
class PullPageReader:
    """Page size and first split reason for one repository, including settle reads; no page
    or split request starts once the sweep budget from started is spent. `answered` is set
    once the forge served a page."""

    started: float
    size: int = PULL_PAGE
    split_reason: str = ""
    answered: bool = False

    def split_note(self):
        if self.split_reason:
            return f"Split open pull request page to {self.size} after {self.split_reason}"
        return ""

    def read(self, env, query, variables, remaining):
        size = min(self.size, remaining)
        for _ in range(size.bit_length()):
            variables["first"] = size
            where = f"page size {size}, cursor {variables['after'] or 'start'}"
            if over_budget(self.started):
                raise RefusedError(f"{pull_page_budget_message(query)} ({where})")
            try:
                smallest = size <= PULL_PAGE_MIN
                data = read_page_data(env, query, variables, self.started if smallest else None)
                return data.get("repository")
            except RefusedError as err:
                if size <= PULL_PAGE_MIN or not transient(err):
                    add_refusal_context(err, where)
                    raise
                if not self.split_reason:
                    self.split_reason = str(err).splitlines()[0]
                size = self.size = max(PULL_PAGE_MIN, size // 2)
        raise AssertionError("halving must reach the minimum page size")


def check_pull_row(node, where):
    """Refuse a row without the fields the train reads before it serves the repository."""
    if not isinstance(node, dict):
        raise RefusedError(f"{where} must be an object")
    number = node.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        raise RefusedError(f"{where}.number must be a positive integer")
    # Any text passes: an unknown state is reported for its pull request and never lands.
    state = node.get("mergeStateStatus")
    if not isinstance(state, str) or not state:
        raise RefusedError(f"{where}.mergeStateStatus must be a nonempty string")
    if not isinstance(node.get("isDraft"), bool):
        raise RefusedError(f"{where}.isDraft must be a boolean")


def check_pull_page(connection, size, cursors, where):
    """Judge one page against the whole paging contract (record 0126) before its rows are used.

    Return its rows and the cursor of the next page, None after the last page. `cursors`
    holds the cursors already used in this pass.
    """
    if not isinstance(connection, dict):
        raise RefusedError(f"{where} must be an object")
    nodes = connection.get("nodes")
    if not isinstance(nodes, list):
        raise RefusedError(f"{where}.nodes must be a list")
    if len(nodes) > size:
        raise RefusedError(f"{where}.nodes holds {len(nodes)} rows, more than requested")
    for index, node in enumerate(nodes):
        check_pull_row(node, f"{where}.nodes[{index}]")
    if len({node["number"] for node in nodes}) != len(nodes):
        raise RefusedError(f"{where}.nodes names one pull request twice")
    return nodes, next_pull_cursor(connection.get("pageInfo"), nodes, cursors, where)


def next_pull_cursor(page, nodes, cursors, where):
    """The unused cursor of the page that follows, or None after the last page."""
    if not isinstance(page, dict):
        raise RefusedError(f"{where}.pageInfo must be an object")
    if not isinstance(page.get("hasNextPage"), bool):
        raise RefusedError(f"{where}.pageInfo.hasNextPage must be a boolean")
    if not page["hasNextPage"]:
        return None
    if not nodes:
        raise RefusedError(f"{where}.nodes is empty although a further page follows")
    cursor = page.get("endCursor")
    if not isinstance(cursor, str) or not cursor or cursor in cursors:
        raise RefusedError(f"{where}.pageInfo.endCursor must be new nonempty text")
    return cursor


def pull_pages(env, conf, reader):
    """Judge each page as it arrives and read at most PULL_LIMIT rows, oldest first.

    The list can shift between two reads, so a pull may come on two pages. Both rows are kept:
    a supersession that only one of them names still counts. For the rest, see latest_rows.
    An outage after the first answer is a refusal: a fault in that answer must not turn green.
    """
    owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
    variables = {"owner": owner, "name": name, "after": None}
    if conf.get("required_status"):
        variables["status"] = conf["required_status"]
    query = pull_query(conf)
    pulls = []
    cursors = set()
    for _ in range(PULL_LIMIT):
        with refuse_unread() if reader.answered else contextlib.nullcontext():
            repo = reader.read(env, query, variables, PULL_LIMIT - len(pulls))
        reader.answered = True
        connection = repo.get("pullRequests") if isinstance(repo, dict) else None
        where = (
            f"graphql {graphql_name(query)}: page size {variables['first']}, "
            f"cursor {variables['after'] or 'start'}: {owner}/{name}.pullRequests"
        )
        nodes, cursor = check_pull_page(connection, variables["first"], cursors, where)
        pulls += nodes
        if cursor is None or len(pulls) == PULL_LIMIT:
            break
        cursors.add(cursor)
        variables["after"] = cursor
    connection["nodes"] = pulls
    ref = repo.get("defaultBranchRef")
    if isinstance(ref, dict) and not readable_rule_types(ref.get("rules")):
        ref["rules"] = None
    return repo


def latest_rows(pulls):
    """One row for each pull request, the one read last, at the place of the first.

    A pull request on two pages can have changed between the reads (record 0138). The row read
    last says whether it is armed, queued or a draft now. An older row would hide that, and a
    write for what it says can be refused or come a second time.
    """
    return list({pull["number"]: pull for pull in pulls}.values())


def head_suites(env, pull, deadline):
    """Every check suite of the pull request's head, or a refusal when one page is missing."""
    where = f"#{pull['number']} check suites"
    variables = {"id": pull["id"], "after": None}
    suites, cursors = [], set()
    for _ in range(SUITE_READ_PAGES):
        data = read_graphql(env, HEAD_SUITES, variables, deadline=deadline)
        with refuse_unusable(where):
            (node,) = data["node"]["commits"]["nodes"]
            if node["commit"]["oid"] != pull["headRefOid"]:
                raise RefusedError(f"{where}: head changed while reading")
            page = node["commit"]["checkSuites"]
            newest_suites(page["nodes"])
            suites += page["nodes"]
            cursor = next_pull_cursor(page["pageInfo"], page["nodes"], cursors, where)
        if cursor is None:
            return suites
        cursors.add(cursor)
        variables["after"] = cursor
    raise RefusedError(f"{where}: more than {len(suites)}, not all read")


def full_suite_page(pull):
    """The check suite connection of a head whose first page is full, else None.

    An answer of another shape is left to the code that judges the head.
    """
    try:
        connection = pull["latest"]["nodes"][-1]["commit"]["checkSuites"]
        return connection if len(connection["nodes"]) >= SUITE_PAGE else None
    except (AttributeError, LookupError, TypeError):
        return None


def request_refused(err):
    """True for an HTTP error or a rate limit: the next head would get the same answer.

    GraphQL reports a rate limit in an answer with status 200: as an error of a type that
    starts with RATE_LIMIT, or with the words "secondary rate limit" in its message. Any other
    error in an answer may concern only the head asked for.
    """
    limited = '"RATE_LIMIT' in str(err) or "secondary rate limit" in str(err)
    return limited or isinstance(err.__cause__, urllib.error.HTTPError)


def read_full_suites(env, pulls):
    """Replace a full first page of check suites by all suites of that head (record 0161).

    A head whose pages cannot all be read keeps its first page and the reason. It counts as
    pending and not as red, and suite_page_hold gives the reason where the train would land
    or arm it. A failed code-scanning check on the first page still counts as failed.
    After a passing failure no further head is read: an outage must not use up the sweep.
    The same goes for a refusal that is not about the head, see request_refused.
    Drafts are left out, the train does not judge their checks.
    """
    deadline = time.monotonic() + SUITE_READ_SECONDS
    outage = ""
    for pull in pulls:
        connection = None if pull["isDraft"] else full_suite_page(pull)
        if connection is None:
            continue
        connection["unread"] = outage
        if outage:
            continue
        try:
            connection["nodes"] = head_suites(env, pull, deadline)
            connection["complete"] = True
        except (UnreadError, ReadTimeOverError) as err:
            connection["unread"] = outage = refusal_line(err)
        except RefusedError as err:
            connection["unread"] = refusal_line(err)
            outage = connection["unread"] if request_refused(err) else ""


def suite_page_hold(pull):
    """Why the train failed to read all check suites of this head, or None.

    A draft gets None: nothing past its first page is asked for.
    """
    unread = (full_suite_page(pull) or {}).get("unread")
    if not unread:
        return None
    return f"cannot read check suites past the first {SUITE_PAGE}: {unread}"


def arming_hold(pull):
    """A red code-scanning check or an unread check suite, or None when the head may be armed."""
    return has_red_code_scanning(pull) or suite_page_hold(pull)


def fetch(env, conf, reader):
    """The repository and its open pull requests, re-read while a merge state is UNKNOWN."""
    for attempt in range(SETTLE_ROUNDS):
        repo = pull_pages(env, conf, reader)
        pulls = repo["pullRequests"]["nodes"]
        if all(pull["mergeStateStatus"] != "UNKNOWN" or pull["isDraft"] for pull in pulls):
            break
        if attempt + 1 < SETTLE_ROUNDS:
            time.sleep(SETTLE_SECONDS)
    read_full_suites(env, repo["pullRequests"]["nodes"])
    return repo


def pull_commits(env, number):
    """The head commit oid and non-merge commit messages of one pull request, oldest first."""
    owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
    data = read_graphql(env, COMMITS, {"owner": owner, "name": name, "number": number})
    pull = data["repository"]["pullRequest"]
    commits = pull["commits"]
    if commits["totalCount"] > 100:
        raise RefusedError(f"#{number}: more than 100 commits, cannot read every sign-off")
    messages = [
        node["commit"]["message"]
        for node in commits["nodes"]
        if node["commit"]["parents"]["totalCount"] == 1
    ]
    return pull["headRefOid"], messages


def pull_merge_state(env, number, deadline=None):
    """The live mergeStateStatus of one pull request."""
    owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
    data = read_graphql(
        env, MERGE_STATE, {"owner": owner, "name": name, "number": number}, deadline=deadline
    )
    pr = (data.get("repository") or {}).get("pullRequest") or {}
    return pr.get("mergeStateStatus")


def is_bot(pull):
    """True when the pull request author is a bot account."""
    author = pull.get("author") if isinstance(pull, dict) else None
    return isinstance(author, dict) and author.get("__typename") == "Bot"


def add_pull_labels(pull, *names):
    """Record labels on the in-memory pull request after a successful write."""
    labels = pull.setdefault("labels", {"nodes": []})
    nodes = labels["nodes"]
    present = {item["name"] for item in nodes}
    added = 0
    for name in names:
        if name not in present:
            nodes.append({"name": name})
            present.add(name)
            added += 1
    total = labels.get("totalCount")
    if added and isinstance(total, int):
        labels["totalCount"] = total + added


def labels_complete(pull):
    """Whether the pull request's label connection was read without truncation."""
    labels = pull.get("labels")
    if not isinstance(labels, dict):
        return False
    total = labels.get("totalCount")
    nodes = labels.get("nodes")
    if isinstance(total, bool) or not isinstance(total, int):
        return False
    if not isinstance(nodes, list):
        return False
    return total == len(nodes)


def _ask_update_bot_recreate(env, pull, regen, guard):
    """Post the recreate and guard labels once and record them on the in-memory pull."""
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    url = f"{api}/issues/{pull['number']}/labels"
    try:
        call(url, env["TRAIN_TOKEN"], "POST", {"labels": [regen, guard]})
    except RefusedError as err:
        msg = f"#{pull['number']}: could not ask the update bot to recreate it"
        raise RefusedError(f"{msg}: {err}") from err
    add_pull_labels(pull, regen, guard)


def unsigned_update_note(env, conf, pull, read_head):
    """The skip note for an unsigned dependency update; may ask the update bot once."""
    head = pull["headRefName"]
    if head in conf["onboarding"] or not is_bot_dependency(pull, conf) or not conf["regenerate"]:
        return SKIP_UNSIGNED
    names = set(label_names(pull))
    guard = REGENERATION_REQUESTED_LABEL
    regen = conf["regenerate"]
    if guard not in names:
        if not labels_complete(pull):
            return SKIP_UNSIGNED_LABELS_INCOMPLETE
        if read_head != pull["headRefOid"]:
            return SKIP_UNSIGNED_HEAD_MOVED
        if conf["switch"] != "on":
            return SKIP_UNSIGNED_WOULD_ASK
        _ask_update_bot_recreate(env, pull, regen, guard)
        return SKIP_UNSIGNED_ASKED
    if regen in names:
        return SKIP_UNSIGNED_WAITING
    return SKIP_UNSIGNED_STILL


def dependency_unsigned_note(env, conf, pull):
    """The skip note for an unsigned dependency head, or None when signed or not a dependency."""
    if not pull["headRefName"].startswith(conf["dependency"]):
        return None
    read_head, messages = pull_commits(env, pull["number"])
    try:
        squash_message(pull["title"], pull["number"], messages)
    except NoSignOffError:
        return unsigned_update_note(env, conf, pull, read_head)
    except ValueError as err:
        raise RefusedError(f"#{pull['number']}: {err}") from err
    return None


def dry_note_unsigned_dependencies(env, conf, repo, rows, notes):
    """When `switch` is off, report what the train would ask without forge writes."""
    for pull, reason in rows:
        if reason != "land":
            continue
        note = suite_page_hold(pull) or dependency_unsigned_note(env, conf, pull)
        if note:
            notes[pull["number"]] = note
    behind = [
        (pull, reason)
        for pull, reason in rows
        if reason == "behind" and pull["headRefName"].startswith(conf["dependency"])
    ]
    for pull, arming in updatable(repo, behind, notes, conf)[:PULL_LIMIT]:
        if not arming:
            continue
        note = dependency_unsigned_note(env, conf, pull)
        if note:
            notes[pull["number"]] = note


def signed_message(env, conf, pull):
    """The headline and body for a signed pull request; raises when unsigned or invalid."""
    read_head, messages = pull_commits(env, pull["number"])
    try:
        return squash_message(pull["title"], pull["number"], messages)
    except NoSignOffError as err:
        if pull["headRefName"].startswith(conf["dependency"]):
            note = unsigned_update_note(env, conf, pull, read_head)
            raise UnsignedBotError(f"#{pull['number']}: {err}", note) from err
        if is_bot(pull):
            raise UnsignedBotError(f"#{pull['number']}: {err}", SKIP_UNSIGNED_BOT) from err
        raise RefusedError(f"#{pull['number']}: {err}") from err
    except ValueError as err:
        raise RefusedError(f"#{pull['number']}: {err}") from err


def commit_variables(env, conf, pull):
    """Variables for MERGE and ARM; headline and body when squashing."""
    headline, body = signed_message(env, conf, pull)
    base = {"id": pull["id"], "oid": pull["headRefOid"], "method": conf["method"]}
    if conf["method"] != "SQUASH":
        return base
    return {**base, "headline": headline, "body": body}


def moved_state(env, conf, pull, err):
    """The note for a merge or enqueue the forge refused as not mergeable after a move.

    Between the read and the merge another pull request can land and leave this one
    BEHIND. The live state is read once more: still at an accepted state, the refusal
    stands; otherwise the next run serves it from its new state (record 0080).
    """
    if NOT_MERGEABLE not in str(err).lower():
        return None
    state = pull_merge_state(env, pull["number"])
    if state in conf["accept"]:
        return None
    return f"not landed: the merge state moved to {state}"


def enqueue(env, conf, pull):
    """Add a signed pull request to the merge queue; a moved one is a note (record 0080)."""
    signed_message(env, conf, pull)
    try:
        data = graphql(env, ENQUEUE, {"id": pull["id"], "oid": pull["headRefOid"]})
    except RefusedError as err:
        moved = moved_state(env, conf, pull, err)
        if moved:
            return moved
        raise
    if not data["enqueuePullRequest"]["mergeQueueEntry"]:
        raise RefusedError(f"#{pull['number']}: no merge queue entry")
    return "queued"


def land(env, conf, pull, queue):
    if queue:
        return enqueue(env, conf, pull)
    try:
        data = graphql(env, MERGE, commit_variables(env, conf, pull))
    except MergeInProgressError:
        # The forge is already merging it; the next run reads the result.
        return "merge in flight"
    except RefusedError as err:
        moved = moved_state(env, conf, pull, err)
        if moved:
            return moved
        raise
    if not data["mergePullRequest"]["pullRequest"]["merged"]:
        raise RefusedError(f"#{pull['number']}: the forge did not report it merged")
    return "landed"


def disarm(env, pull):
    """Take auto-merge off; the pull then reads as unarmed for the rest of the sweep.

    Refused unless the answer says that auto-merge is off now (record 0138).
    """
    answer = write_state(env, DISARM, pull)
    armed = written(answer, "disablePullRequestAutoMerge", "pullRequest", "autoMergeRequest")
    if armed is not None:
        raise RefusedError(f"#{pull['number']}: the forge did not report auto-merge off")
    pull["autoMergeRequest"] = None


def arm(env, conf, pull):
    data = graphql(env, ARM, commit_variables(env, conf, pull))
    if not data["enablePullRequestAutoMerge"]["pullRequest"]["autoMergeRequest"]:
        raise RefusedError(f"#{pull['number']}: the forge returned no auto-merge request")


def draft(env, pull):
    """Make it a draft; refused unless the answer says that it is one now (record 0138)."""
    answer = write_state(env, DRAFT, pull)
    if written(answer, "convertPullRequestToDraft", "pullRequest", "isDraft") is not True:
        raise RefusedError(f"#{pull['number']}: the forge did not report it a draft")


def mark_ready(env, pull):
    """Take the draft state off; refused unless the answer says so (record 0138)."""
    answer = write_state(env, READY, pull)
    if written(answer, "markPullRequestReadyForReview", "pullRequest", "isDraft") is not False:
        raise RefusedError(f"#{pull['number']}: the forge did not report it ready for review")


UPDATED_NOTE = "updated from the default branch"
CURRENT_NOTE = "already up to date with the default branch"


def update(env, pull):
    """Merge the default branch into the head branch; what the forge did, None on a conflict."""
    url = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/pulls/{pull['number']}"
    body = {"expected_head_sha": pull["headRefOid"]}
    try:
        call(f"{url}/update-branch", env["TRAIN_TOKEN"], "PUT", body)
    except RefusedError as err:
        if NO_NEW_COMMITS in str(err):
            return CURRENT_NOTE
        if CONFLICT in str(err):
            return None
        raise
    return UPDATED_NOTE


def prepare_update(env, conf, pull, notes, arming):
    """Arm or disarm before updating; False when an unsigned bot leaves the next row eligible."""
    if arming:
        try:
            arm(env, conf, pull)
        except UnsignedBotError as err:
            notes[pull["number"]] = err.note
            return False
        notes.wrote(pull["number"], "armed")
        return True
    if needs_publication(pull, conf):
        return True
    if (conf.get("required_status") or conf.get("review_bots")) and pull["autoMergeRequest"]:
        disarm(env, pull)
        notes.wrote(pull["number"], "disarmed")
    return True


def advance(env, conf, repo, rows, notes, check_retry=None):
    """Update the first pull request `updatable` names, arming it first where it says.

    While `required_status` or `review_bots` is set an armed pull request is disarmed
    before its update: auto-merge would otherwise land the new head before the train
    reads its status or listed review (decision records 0076 and 0092).
    An incomplete label read keeps the pull request idle whether or not it is armed:
    an unread label may be a hold, and a disarm earlier in the sweep clears the armed state.
    """
    for pull, arming in updatable(repo, rows, notes, conf)[:PULL_LIMIT]:
        if arming and (cause := arming_hold(pull)):
            notes[pull["number"]] = f"not armed: {cause}"
            continue
        if not labels_complete(pull):
            if not notes.changed(pull["number"]):
                notes[pull["number"]] = HOLD_LABELS_INCOMPLETE
            continue
        hold = check_retry(pull) if check_retry is not None else None
        if hold is RETRY_DEFERRED:
            notes[pull["number"]] = "retry history deferred: read budget spent this sweep"
            return
        if hold:
            notes[pull["number"]] = hold
            continue
        if arming and late_review_hold(env, conf, pull, notes, arming=True):
            continue
        if not prepare_update(env, conf, pull, notes, arming):
            continue
        done = update(env, pull)
        if done is None:
            notes[pull["number"]] = "conflicts with the default branch"
            continue
        if needs_publication(pull, conf):
            done = f"{done}, release evidence will be checked again"
        if done.startswith(UPDATED_NOTE):
            notes.wrote(pull["number"], done)
        else:
            notes[pull["number"]] = done
        return


def read_job_page(env, run_id, deadline=None):
    """First page of job evidence, including the total across all pages."""
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    url = f"{api}/actions/runs/{run_id}/jobs?per_page=100"
    return call(url, env["TRAIN_TOKEN"], "GET", deadline=deadline)


def run_jobs(env, run_id):
    """The jobs of one workflow run with their steps, at most 100."""
    return read_job_page(env, run_id)["jobs"]


def toggle_refresh(env, pull):
    """Add REFRESH_LABEL and remove it: two events that carry the pull request as it is now."""
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    url = f"{api}/issues/{pull['number']}/labels"
    call(url, env["TRAIN_TOKEN"], "POST", {"labels": [REFRESH_LABEL]})
    name = urllib.parse.quote(REFRESH_LABEL, safe="")
    try:
        call(f"{url}/{name}", env["TRAIN_TOKEN"], "DELETE")
    except RefusedError as err:
        if "HTTP 404" not in str(err):
            add_refusal_context(err, f"PR {pull['number']} labelled {REFRESH_LABEL}")
            raise


class DependencyHolds(NamedTuple):
    """The planned holds of one repository, and what their writes have changed so far."""

    rows: list
    additions: list
    removals: list
    remaining: dict
    drafts: set
    changes: dict
    drafted: set
    unread: bool


def older_events(env, conf, number, wanted):
    """The newest event for each entry of wanted, read backwards over a few pages.

    An entry that is not among the events read is left out. An unreadable event is an error.
    """
    owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
    variables = {"owner": owner, "name": name, "number": number, "before": None}
    found = []
    for _ in range(OLDER_EVENT_PAGES):
        if budget_spent(conf.get("sweep_started")):
            raise ReadTimeOverError("the time of the sweep is over")
        data = read_graphql(env, HOLD_EVENTS, dict(variables), started=conf.get("sweep_started"))
        managed = data["repository"]["pullRequest"]["managed"]
        newest = {label: newest_event(managed["nodes"], label) for label in wanted}
        if not all(readable for readable, _ in newest.values()):
            raise ValueError("an event cannot be read")
        found += [node for _, node in newest.values() if node]
        wanted = [label for label in wanted if newest[label][1] is None]
        cursor = managed["pageInfo"]["startCursor"]
        more = managed["pageInfo"]["hasPreviousPage"] is True and isinstance(cursor, str)
        if not wanted or not more or cursor == variables["before"]:
            break
        variables["before"] = cursor
    return found


def complete_hold_events(env, conf, pulls):
    """Look further back for who set a hold and report whether any pull request was looked up.

    The read is newer than the pull query and replaces its events: a person may have set a label
    again in between. An entry it does not find is not proven, and after a failed read none is.
    note_kept_holds reports such a read for the pull requests the sweep plans holds for.
    """
    looked = False
    for pull in [pull for pull in pulls if older_events_wanted(pull, conf)][:OLDER_EVENT_PULLS]:
        try:
            found = older_events(env, conf, pull["number"], hold_entries(pull))
        except (RefusedError, AttributeError, KeyError, TypeError, ValueError) as err:
            pull["olderUnread"] = f"older events unread: {err}"
            found = None
        pull["managed"] = {"nodes": found}
        looked = True
    return looked


def dependency_holds(rows, additions, removals, unread=False):
    """The plan of these additions and removals, before its first write."""
    remaining = {pull["number"]: set(label_names(pull)) for pull, _ in rows}
    drafts = {pull["number"] for pull, _ in rows if pull["isDraft"]}
    return DependencyHolds(rows, additions, removals, remaining, drafts, {}, set(), unread)


def plan_dependency_holds(repo, rows, conf, now):
    """Plan the security hold from the list alone; nothing under an invalid lease.

    plan_session_hold adds the session hold after the drafts of this plan are written, as it
    may have to wait for a read (record 0155).
    """
    if repo["defaultBranchRef"] is None or not lease_is_valid(repo, now):
        return dependency_holds([], [], [])
    default_branch = repo["defaultBranchRef"]["name"]
    fix, hold, release = security_hold(rows, default_branch, conf)
    additions = [
        (pull, SECURITY_HOLD_LABEL, f"held as a draft: security update #{fix['number']} is open")
        for pull in hold
    ]
    removals = [(pull, SECURITY_HOLD_LABEL, "released from the security hold") for pull in release]
    unread = repo["pullRequests"]["pageInfo"]["hasNextPage"]
    return dependency_holds(rows, additions, removals, unread)


def extend_hold_plan(plan, revised):
    """Keep the first plan's writes and return only the additions the older events justify.

    A refused label leaves no confirmed write, so compare planned holds by number and label.
    The full plan still determines which updates may land and which holds may be released.
    """
    planned = {(pull["number"], label) for pull, label, _ in plan.additions}
    extra = [
        (pull, label, note)
        for pull, label, note in revised.additions
        if (pull["number"], label) not in planned
    ]
    plan.additions.extend(extra)
    plan.removals[:] = revised.removals
    return plan._replace(additions=extra)


def plan_session_hold(env, repo, conf, now, plan):
    """Add the session hold to the plan and return its additions, after at most one branch read."""
    if not plan.rows:
        return []
    why, hold, release, strict = session_hold(env, repo, plan.rows, conf, now)
    hours = conf["session_hold"] // timedelta(hours=1)
    additions = [
        (pull, SESSION_HOLD_LABEL, f"held as a draft: {why} (bound {hours} h)") for pull in hold
    ]
    plan.additions.extend(additions)
    plan.removals.extend(
        (
            pull,
            SESSION_HOLD_LABEL,
            "released from the session hold: "
            + session_release_reason(pull, why, conf, now, strict),
        )
        for pull in release
    )
    return additions


def session_release_reason(pull, why, conf, now, strict):
    """Why the session hold lets go of a labelled update."""
    if strict is False:
        return "the base takes branches that are behind"
    if is_security(pull, conf):
        return "a security update is exempt"
    if why is not None and session_hold_expired(pull, conf, now):
        return f"held {conf['session_hold'] // timedelta(hours=1)} h, the bound"
    return "no session pull request waits"


def read_runs(env, params):
    """One page of the repository's workflow runs that match the query parameters."""
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    query = urllib.parse.urlencode({**params, "per_page": RUN_PAGE})
    return call(f"{api}/actions/runs?{query}", env["TRAIN_TOKEN"], "GET")


def run_read_refused(err):
    """Whether the forge refused a run request because Actions is not open to the token."""
    return any(code in str(err) for code in RUN_READ_REFUSALS)


def cancel_guard(env, run_id, run, group, started):
    """Recheck the live run and, for a queue group, the pull request that owned it."""
    if group is None:
        if run.get("status") not in CANCEL_STATUSES or run.get("run_attempt") != 1:
            return "skipped"
        return None
    if not group.matches(run) or run.get("id") != run_id:
        return "skipped"
    if budget_spent(started):
        return "stopped"
    if not group.removed(env, started):
        return "kept"
    return None


def cancel_run(env, run_id, started, *, group=None):
    """Cancel a waiting draft run or an active run of a removed queue group.

    The sweep budget is checked before the status read and before the cancel. The status is
    read again just before the cancel. HTTP 409 means it ended in between. A draft run
    keeps its later attempts. A group run stays if its group is back in the queue.
    """
    if budget_spent(started):
        return "stopped"
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    try:
        run = call(f"{api}/actions/runs/{run_id}", env["TRAIN_TOKEN"], "GET")
    except RefusedError as err:
        # The run list answered, so a 404 here is a run deleted since, not Actions refused.
        if "HTTP 404" not in str(err):
            raise
        return "skipped"
    if not isinstance(run, dict):
        raise RefusedError(f"GET {api}/actions/runs/{run_id}: the answer is not a run")
    if keep := cancel_guard(env, run_id, run, group, started):
        return keep
    if budget_spent(started):
        return "stopped"
    try:
        call(f"{api}/actions/runs/{run_id}/cancel", env["TRAIN_TOKEN"], "POST")
    except RefusedError as err:
        if "HTTP 409" not in str(err):
            raise
        return "skipped"
    return "cancelled"


def budget_spent(started):
    """Whether a sweep that records its start has run past SWEEP_SECONDS."""
    return started is not None and over_budget(started)


def dispatch_integer(value):
    """JSON booleans cannot prove a run attempt, run ID or job count."""
    return isinstance(value, int) and not isinstance(value, bool)


def run_times(run):
    """When the run was created and last updated; None unless both are times with a zone."""
    try:
        times = [datetime.fromisoformat(run.get(name)) for name in ("created_at", "updated_at")]
    except (TypeError, ValueError):
        return None
    return times if all(moment.tzinfo for moment in times) else None


def stale_dispatch(run, now):
    """Only probe unchanged first attempts of STALE_EVENTS after six hours in the queue."""
    if not isinstance(run, dict):
        return False
    if run.get("event") not in STALE_EVENTS or run.get("status") != "queued":
        return False
    if not dispatch_integer(run.get("run_attempt")) or run["run_attempt"] != 1:
        return False
    if not dispatch_integer(run.get("id")) or run["id"] <= 0:
        return False
    times = run_times(run)
    return times is not None and times[0] <= times[1] < now - timedelta(hours=6)


def unusable_listing(run):
    """Name a listed queued run of STALE_EVENTS that cannot be judged; empty when it can.

    A re-run is silent: it counts because somebody started it again, whatever its times say.
    """
    if not isinstance(run, dict) or run.get("status") != "queued":
        return ""
    event, attempt, run_id = (run.get(name) for name in ("event", "run_attempt", "id"))
    if event not in STALE_EVENTS or (dispatch_integer(attempt) and attempt > 1):
        return ""
    if not dispatch_integer(run_id) or run_id <= 0:
        # The value is not repeated: it is no number, so it could be any text.
        return f"a listed queued run ({event}) still counts, not verified: its run ID is unusable"
    times = run_times(run)
    if dispatch_integer(attempt) and attempt == 1 and times and times[0] <= times[1]:
        return ""
    return (
        f"queued run {run_id} ({event}) still counts, not verified: "
        "its attempt or times in the run list are unusable"
    )


def dispatch_deadline(started):
    """From when no optional read of a stale run starts; None for a sweep without a start."""
    return None if started is None else started + SWEEP_SECONDS - CANCEL_RESERVE_SECONDS


def unchanged_dispatch(env, run_id, deadline=None):
    """Whether a fresh read still shows the run as stale; an unusable answer is refused.

    A re-run keeps the run's id, so an empty jobs page can belong to an attempt newer than the
    one listed.
    """
    url = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    run = call(url, env["TRAIN_TOKEN"], "GET", deadline=deadline)
    if not isinstance(run, dict) or not dispatch_integer(run.get("id")) or run["id"] != run_id:
        raise RefusedError(f"run {run_id}: the answer is not this run")
    named = all(isinstance(run.get(name), str) and run[name] for name in ("event", "status"))
    attempt, times = run.get("run_attempt"), run_times(run)
    if (
        not named
        or not dispatch_integer(attempt)
        or attempt < 1
        or not times
        or times[0] > times[1]
    ):
        raise RefusedError(f"run {run_id}: the event, status, attempt or times are unusable")
    return stale_dispatch(run, datetime.now(UTC))


def dispatch_without_jobs(env, run_id, deadline=None):
    """Whether the run has no jobs; missing or inconsistent evidence is refused."""
    result = read_job_page(env, run_id, deadline)
    count, jobs = (
        (result.get("total_count"), result.get("jobs"))
        if isinstance(result, dict)
        else (None, None)
    )
    if not dispatch_integer(count) or not isinstance(jobs, list) or count < len(jobs):
        raise RefusedError(f"jobs of run {run_id}: the count or the list is unusable")
    if count and not jobs:
        raise RefusedError(f"jobs of run {run_id}: the count is {count}, the list is empty")
    return count == 0


@dataclass
class ReleaseQueue:
    """Queued runs one repository's releases compete with; count None when releases must wait."""

    count: int | None
    note: str = ""
    stale: list[tuple[int, str]] = dataclass_field(default_factory=list)  # run ID and event
    evidence: list[str] = dataclass_field(default_factory=list)


def read_release_queue(env, started):
    """Count the queued runs and list the stale runs whose jobs were not read yet."""
    if budget_spent(started):
        return ReleaseQueue(None, RELEASE_BUDGET_NOTE)
    try:
        answer = read_runs(env, {"status": "queued"})
    except RefusedError as err:
        if not run_read_refused(err):
            raise
        return ReleaseQueue(0, f"{QUEUE_UNREAD_NOTE}: {str(err).splitlines()[0]}")
    runs = answer.get("workflow_runs") or []
    total = answer.get("total_count")
    known = dispatch_integer(total) and total >= len(runs)
    count = total if known else len(runs)
    listed = list(runs)[:RUN_PAGE]
    unusable = list(dict.fromkeys(note for run in listed if (note := unusable_listing(run))))
    if not known and len(runs) >= RUN_PAGE:
        # Later pages may hold more runs than the page shows, so no run leaves the count.
        return ReleaseQueue(count, evidence=unusable)
    now = datetime.now(UTC)
    # Keyed by ID: a run listed twice must not leave the count twice.
    stale = {run["id"]: run["event"] for run in listed if stale_dispatch(run, now)}
    return ReleaseQueue(count, stale=sorted(stale.items()), evidence=unusable)


def check_dispatch(env, queue, stale, deadline=None):
    """Take one stale run out of the count when its jobs page proves it empty.

    The run is read again after its jobs, so a re-run since the listing still counts. Both reads
    are optional evidence: a refused, failed or unusable answer leaves the run counted and
    names it, and the sweep goes on.
    """
    run_id, event = stale
    name = f"stale queued run {run_id} ({event})"
    try:
        if dispatch_without_jobs(env, run_id, deadline) and unchanged_dispatch(
            env, run_id, deadline
        ):
            queue.count -= 1
            queue.evidence.append(f"{name} has no jobs")
    except RefusedError as err:
        queue.evidence.append(f"{name} still counts, not verified: {err}")


def release_wait(env, queue, started, readied, batch):
    """Why the next release waits this sweep; empty when it goes ahead.

    Jobs are read one run at a time, only while the batch is full and the stale runs left
    could still open a slot. A release with a free slot therefore needs no jobs read. No read
    starts in the last CANCEL_RESERVE_SECONDS of the budget, and a running one ends then.
    """
    if queue.count is None:
        return queue.note
    deadline = dispatch_deadline(started)
    for stale in list(queue.stale):
        if not 0 < queue.count + readied + 1 - batch <= len(queue.stale):
            break
        if budget_spent(started):
            return RELEASE_BUDGET_NOTE
        if deadline is not None and time.monotonic() >= deadline:
            return RELEASE_RESERVE_NOTE
        queue.stale.remove(stale)
        check_dispatch(env, queue, stale, deadline)
    if readied >= max(0, batch - queue.count):
        return f"release waits: ready batch full ({readied} of {batch}, {queue.count} runs queued)"
    return ""


def remove_release_label(env, number, label, readied):
    """Remove one label; a refusal names a READY that this release already completed."""
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    name = urllib.parse.quote(label, safe="")
    try:
        call(f"{api}/issues/{number}/labels/{name}", env["TRAIN_TOKEN"], "DELETE")
    except RefusedError as err:
        if "HTTP 404" in str(err):
            return
        if readied:
            add_refusal_context(err, f"PR {number} marked ready")
        raise


def _ensure_release_queue(env, queue, started, notes):
    """Load the repository's queued-run state on the first draft release that needs it."""
    if queue is not None:
        return queue
    loaded = read_release_queue(env, started)
    notes.extend(loaded.evidence)
    loaded.evidence = notes
    return loaded


def _draft_release_wait(env, queue, notes, started, readied, batch):
    """(queue, wait reason, new stale-run evidence) before one READY write."""
    reported = len(notes)
    queue = _ensure_release_queue(env, queue, started, notes)
    wait = release_wait(env, queue, started, readied, batch)
    # Checked again before every READY write: the reads or earlier writes may spend it.
    if not wait and budget_spent(started):
        wait = RELEASE_BUDGET_NOTE
    return queue, wait, notes[reported:]


def note_step(changes, number, start, *steps):
    """Replace what one hold noted since start with its newest steps the forge confirmed."""
    changes.setdefault(number, [])[start:] = steps


def apply_hold_removals(env, removals, remaining, drafts, changes, conf):
    """Release holds within the repository's ready_batch budget.

    The evidence on stale runs also goes to conf["dispatch_notes"]: a refusal can come before the
    evidence is in the notes of the pull request, and one() then names it in that refusal.
    """
    conf = conf or {}
    batch, started = conf.get("ready_batch", 1), conf.get("sweep_started")
    queue, notes, readied = None, conf.get("dispatch_notes", []), 0
    for pull, label, note in removals[: PULL_LIMIT * 2]:
        number, evidence, uncounted = pull["number"], [], []
        start = len(changes.get(number, ()))
        would_ready = number in drafts and not (remaining[number] - {label}) & HOLD_LABELS
        if would_ready:
            if not own_hold(pull, conf):
                changes.setdefault(number, []).append(KEPT_DRAFT_NOTE)
                continue
            queue, wait, evidence = _draft_release_wait(env, queue, notes, started, readied, batch)
            if wait:
                changes.setdefault(number, []).extend([wait, *evidence])
                continue
            mark_ready(env, pull)
            drafts.remove(number)
            readied += 1
            uncounted = [queue.note] if queue.note else []
            note_step(changes, number, start, "marked ready")
        remaining[number].discard(label)
        remove_release_label(env, number, label, would_ready)
        note_step(changes, number, start, *uncounted, note, *evidence)


def head_runs(env, sha, started):
    """Up to RUN_PAGES pages of runs on one head SHA; (runs, last page full, stopped)."""
    runs = []
    for page in range(1, RUN_PAGES + 1):
        if budget_spent(started):
            return runs, False, True
        answer = read_runs(env, {"head_sha": sha, "page": page})
        batch = (answer.get("workflow_runs") or [])[:RUN_PAGE]
        runs.extend(batch)
        if len(batch) < RUN_PAGE:
            return runs, False, False
    return runs, True, False


def waiting_runs(runs, sha, branch):
    """Ids of the first-attempt runs on this head SHA and branch that have not started, each once.

    A later attempt is a re-run someone asked for, so it stays. A run created while the pages
    are read shifts later runs onto the next page, so a run can be listed twice; one created
    after its page was read is found by the next sweep.
    """
    return list(
        dict.fromkeys(
            run["id"]
            for run in runs
            if run.get("id") is not None
            and (run.get("head_sha"), run.get("head_branch")) == (sha, branch)
            and run.get("status") in CANCEL_STATUSES
            and run.get("run_attempt") == 1
        )
    )


def train_branch(env, head, prefixes):
    """Whether a REST head is a dependency branch in this repository, the only kind the train holds.

    A person who may label pull requests can put a hold label on any draft; the label alone
    does not make a pull request the train's to cancel runs on.
    """
    own = (head.get("repo") or {}).get("full_name") or ""
    ref = head.get("ref") or ""
    return own.casefold() == env["GITHUB_REPOSITORY"].casefold() and ref.startswith(prefixes)


def held_draft_head(env, number, prefixes):
    """Re-read one pull request; its (head SHA, branch) while an open held draft, else None."""
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    try:
        pull = call(f"{api}/pulls/{number}", env["TRAIN_TOKEN"], "GET")
    except RefusedError as err:
        # A pull request deleted since it was listed is no held draft; other refusals raise.
        if "HTTP 404" not in str(err):
            raise
        return None
    if not isinstance(pull, dict):
        raise RefusedError(f"GET {api}/pulls/{number}: the answer is not a pull request")
    labels = {label.get("name") for label in pull.get("labels") or []}
    if pull.get("state") != "open" or pull.get("draft") is not True or not labels & HOLD_LABELS:
        return None
    head = pull.get("head") or {}
    if not train_branch(env, head, prefixes):
        return None
    return head.get("sha"), head.get("ref")


def held_check(env, key, numbers, conf):
    """Re-read every pull request on one head; (NOT_HELD_NOTE or "", stopped)."""
    for number in numbers:
        if budget_spent(conf.get("sweep_started")):
            return "", True
        if held_draft_head(env, number, conf.get("dependency", ())) != key:
            return NOT_HELD_NOTE, False
    return "", False


def cancel_note(counts, kept):
    """The note for one held head: runs cancelled or left, then why the rest were kept."""
    cancelled, skipped = counts["cancelled"], counts["skipped"]
    parts = []
    if cancelled or skipped:
        parts.append(f"cancelled {cancelled} queued runs on the held draft")
        if skipped:
            parts[0] += f" ({skipped} started or ended first)"
    if kept:
        parts.append(kept)
    return "; ".join(parts)


def refused_note(err):
    """The note for the runs an Actions refusal leaves alone."""
    return f"{RUNS_REFUSED_NOTE}: {str(err).splitlines()[0]}"


def cancel_pull_runs(env, key, numbers, run_ids, conf, counts):
    """Cancel one held head's runs, re-reading its pull requests before each; (note, stop).

    stop is "budget" or "refused" when the sweep's cancels end on this head, else "". counts
    is the caller's, so a refusal that raises keeps the runs already cancelled. A person may
    ready, close or push a pull request between two cancels; the forge still leaves a gap
    between the last re-read and the cancel it allows.
    """
    kept, stop = "", ""
    for run_id in run_ids:
        kept, spent = held_check(env, key, numbers, conf)
        if kept:
            break
        try:
            outcome = "stopped" if spent else cancel_run(env, run_id, conf.get("sweep_started"))
        except RefusedError as err:
            # Only the Actions calls; a refused pull request re-read is not an Actions refusal.
            if not run_read_refused(err):
                raise
            kept, stop = refused_note(err), "refused"
            break
        if outcome == "stopped":
            stop = "budget"
            break
        counts[outcome] += 1
    return cancel_note(counts, kept), stop


def cancel_head_runs(env, key, numbers, notes, conf):
    """Cancel the not-started runs on one held head; (last page full, stop)."""
    try:
        runs, full, spent = head_runs(env, key[0], conf.get("sweep_started"))
    except RefusedError as err:
        if not run_read_refused(err):
            raise
        add_notes(notes, numbers, refused_note(err))
        return False, "refused"
    run_ids = waiting_runs(runs, *key)
    if spent or not run_ids:
        return full, "budget" if spent else ""
    note, stop = NO_CANCEL_RIGHT, ""
    # Fail closed: a setting without the minted right is a token without actions: write.
    if conf.get("actions_write", False):
        counts = {"cancelled": 0, "skipped": 0}
        try:
            note, stop = cancel_pull_runs(env, key, numbers, run_ids, conf, counts)
        except Exception:
            # The forge confirmed these cancels. An answer the train cannot use gets here as
            # another error and turns into a refusal further out.
            add_notes(notes, numbers, cancel_note(counts, ""))
            raise
    add_notes(notes, numbers, note)
    return full, stop


class Notes(UserDict):
    """The note of each pull request: what the forge confirmed, then the newest verdict.

    A plain assignment replaces the verdict only. What wrote() and add() recorded stays in
    front of it, so no later step can take a confirmed write out of the report (record 0138).
    """

    def __init__(self, *args):
        """Start with these verdicts, and no write."""
        self.kept, self.writes = {}, {}
        super().__init__(*args)

    def __getitem__(self, number):
        """The whole note, as the report shows it."""
        verdict = self.data[number]
        return "; ".join([*self.kept.get(number, ()), *([verdict] if verdict else ())])

    def wrote(self, number, step):
        """Record a write the forge confirmed; the verdict before it is over."""
        self.kept.setdefault(number, []).append(step)
        self.writes.setdefault(number, []).append(step)
        self.data[number] = ""

    def add(self, number, note):
        """Record a note beside the verdict; both stay."""
        before = self.data.get(number)
        self.kept.setdefault(number, []).extend([before, note] if before else [note])
        self.data[number] = ""

    def verdict(self, number):
        """The newest verdict alone, empty when a write or an added note came after it."""
        return self.data.get(number, "")

    def changed(self, number):
        """Whether wrote() recorded a step for this pull request."""
        return number in self.writes


def add_notes(notes, numbers, note):
    """Add one note, when there is one, to each pull request on a head."""
    for number in numbers if note else ():
        notes.add(number, note)


def cancel_held_draft_runs(env, held_drafts, notes, conf):
    """Cancel queued, pending, waiting and requested runs on every held draft's head.

    An Actions refusal or a spent sweep budget ends the cancels; a refusal is noted on the
    head it answered, after the runs already cancelled there.
    """
    if not held_drafts:
        return
    conf = conf or {}
    by_head = {}
    for pull in held_drafts:
        by_head.setdefault((pull["headRefOid"], pull["headRefName"]), []).append(pull["number"])
    first = held_drafts[0]["number"]
    truncated, stop = False, ""
    for key, numbers in by_head.items():
        full, stop = cancel_head_runs(env, key, numbers, notes, conf)
        truncated = truncated or full
        if stop:
            break
    for note, on in ((MORE_RUNS_NOTE, truncated), (CANCEL_BUDGET_NOTE, stop == "budget")):
        if on:
            notes.add(first, note)


def labelled_items(env, label, started):
    """Open issues and pull requests with one label, every page up to MAX_PAGES of PULL_LIMIT.

    Issues carrying a hold label must not push held drafts off the first page; a spent sweep
    budget stops before the next page and keeps those read.
    """
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    items = []
    for page in range(1, MAX_PAGES + 1):
        if budget_spent(started):
            break
        query = urllib.parse.urlencode(
            {"state": "open", "labels": label, "per_page": PULL_LIMIT, "page": page}
        )
        batch = call(f"{api}/issues?{query}", env["TRAIN_TOKEN"], "GET")
        items += batch
        if len(batch) < PULL_LIMIT:
            break
    return items


def held_past_window(env, rows, conf):
    """Open held drafts past the oldest PULL_LIMIT pull requests, found by hold label."""
    started = conf.get("sweep_started")
    listed = {pull["number"] for pull, _ in rows}
    found = set()
    for label in sorted(HOLD_LABELS):
        found |= {
            item["number"]
            for item in labelled_items(env, label, started)
            if "pull_request" in item and item.get("number") not in listed
        }
    held = []
    for number in sorted(found):
        if budget_spent(started):
            break
        head = held_draft_head(env, number, conf.get("dependency", ()))
        if head is not None:
            held.append({"number": number, "headRefOid": head[0], "headRefName": head[1]})
    return held


def apply_hold_additions(env, plan, conf, refused, *, started=None):
    """Label and draft each held update; the refusals go into refused.

    After one, the others are tried until the time of the holds is over (record 0138).
    """
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    if started is None:
        started = review_reads_started(conf.get("sweep_started"))
    for pull, label, note in plan.additions:
        if refused and over_budget(started):
            break
        number = pull["number"]
        start = len(plan.changes.get(number, ()))
        with keep_refusal(refused):
            # A labelled update a person readied, or whose draft write failed, is drafted again.
            if label not in plan.remaining[number]:
                url = f"{api}/issues/{number}/labels"
                call(url, env["TRAIN_TOKEN"], "POST", {"labels": [label]})
                plan.remaining[number].add(label)
                note_step(plan.changes, number, start, f"labelled {label}")
            if number not in plan.drafts:
                draft(env, pull)
                plan.drafts.add(number)
                plan.drafted.add(number)
            note_step(plan.changes, number, start, note)


def note_hold_changes(plan, notes):
    """Put what the hold steps did into the notes, in place of the verdict.

    A release that waits says so there too; moved_something counts no such text as a change.
    """
    for number, messages in plan.changes.items():
        notes.wrote(number, "; ".join(messages))


def note_kept_holds(plan, notes, conf):
    """Note every hold label not proven to be the train's, and every failed read of older events."""
    for pull, _ in plan.rows[:PULL_LIMIT]:
        kept = [
            label
            for label in sorted(label_names(pull) & HOLD_LABELS)[:2]
            if not own_hold(pull, conf, label)
        ]
        number = pull["number"]
        if kept and notes.get(number) in (None, "draft"):
            notes[number] = KEPT_LABEL_NOTE
        elif kept and KEPT_LABEL_NOTE not in notes[number]:
            notes.add(number, KEPT_LABEL_NOTE)
        if pull.get("olderUnread"):
            notes.add(number, pull["olderUnread"])


def apply_dependency_holds(env, plan, notes, conf):
    """Release holds and cancel runs on held drafts, after apply_hold_additions.

    Only the last remaining hold may ready a draft. The first refusal ends the releases; the
    runs are still cancelled, and then it is raised (record 0138).
    """
    remaining, drafts, changes = plan.remaining, plan.drafts, plan.changes
    refused = []
    with keep_refusal(refused):
        apply_hold_removals(env, plan.removals, remaining, drafts, changes, conf)
    note_hold_changes(plan, notes)
    note_kept_holds(plan, notes, conf)
    with keep_refusal(refused):
        cancel_planned_draft_runs(env, plan, notes, conf)
    if refused:
        raise refused[0]


def planned_held_drafts(plan, conf):
    """The drafts the plan still holds, as far as they are the train's."""
    # Only same-repository dependency branches are the train's: a hold label alone is not.
    return [
        pull
        for pull, _ in plan.rows
        if pull["number"] in plan.drafts
        and plan.remaining[pull["number"]] & HOLD_LABELS
        and pull["headRefName"].startswith(conf.get("dependency", ()))
        and pull.get("isCrossRepository") is False
    ]


def cancels_can_come(plan, conf):
    """Whether the cancel step can find runs on held drafts, and the token may cancel them."""
    if not conf.get("actions_write", False):
        return False
    return plan.unread or bool(planned_held_drafts(plan, conf))


def cancel_planned_draft_runs(env, plan, notes, conf):
    """Cancel runs on the drafts the plan still holds; releases and lands nothing."""
    held_drafts = planned_held_drafts(plan, conf)
    if plan.unread:
        held_drafts += held_past_window(env, plan.rows, conf)
    cancel_held_draft_runs(env, held_drafts, notes, conf)


def bot_identity(env, conf, token):
    """The app's bot login and numeric id; the user lookup carries an installation token.

    Unauthenticated, it would share the runner address's 60 calls an hour.
    """
    app = call(f"{env['GITHUB_API_URL']}/app", app_jwt(env, conf), "GET")
    login = f"{app['slug']}[bot]"
    user = call(f"{env['GITHUB_API_URL']}/users/{login}", token, "GET")
    return login, str(user["id"])


def allowlist_paths(env, default_branch):
    """The paths declared in .github/generated-files on the default branch, or None."""
    url = (
        f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/"
        f"contents/.github/generated-files?ref={default_branch}"
    )
    try:
        data = call(url, env["TRAIN_TOKEN"], "GET")
    except RefusedError as err:
        if "HTTP 404" in str(err):
            return None
        raise
    if not isinstance(data, dict) or "content" not in data:
        return None
    raw = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
    lines = [line.split("#", 1)[0].strip() for line in raw.splitlines()]
    return frozenset(p for p in lines if p)


def artifact_producer(env, run_id, artifact_id, *, deadline=None):
    """Read the producing workflow path and run link.

    Treat a YAML file name as complete. Otherwise strip only the last @ref.
    Refs containing @ or ending in .yml or .yaml fail closed against the allowlist.
    """
    prefix = f"artifact {artifact_id}: "
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        raise RefusedError(f"{prefix}no run id")
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
    url = f"{api}/actions/runs/{run_id}"
    try:
        run = call(url, env["TRAIN_TOKEN"], "GET", deadline=deadline)
    except RefusedError as err:
        err.args = (prefix + str(err),)
        raise
    path = run.get("path") if isinstance(run, dict) else None
    if not isinstance(path, str) or not path:
        raise RefusedError(f"{prefix}GET {url}: no string path")
    if not path.endswith((".yml", ".yaml")):
        path = path.rsplit("@", 1)[0]
    return path, run.get("html_url")


@dataclass
class ProducerReadBudget:
    """Elapsed producer read time across the candidate pulls of one repository."""

    spent: float = 0.0


def read_artifact_producer(env, conf, art):
    """Check both budgets before a run read and charge even a failed attempt."""
    artifact_id = art["id"]
    run_id = (art.get("workflow_run") or {}).get("id")
    if budget_spent(conf.get("sweep_started")):
        raise RefusedError(
            f"sweep budget of {SWEEP_SECONDS} s spent before the producer read "
            f"of artifact {artifact_id}"
        )
    budget = conf.get("producer_reads")
    if budget is None:
        return artifact_producer(env, run_id, artifact_id)
    if budget.spent >= PRODUCER_READ_SECONDS:
        raise RefusedError(
            f"artifact {artifact_id}: repository producer read budget of "
            f"{PRODUCER_READ_SECONDS} s spent"
        )
    started = time.monotonic()
    deadline = started + (PRODUCER_READ_SECONDS - budget.spent)
    try:
        return artifact_producer(env, run_id, artifact_id, deadline=deadline)
    finally:
        budget.spent += time.monotonic() - started


def split_address(url):
    """The parsed address, or None when it has no host or a request could not send it as written."""
    if not isinstance(url, str) or not url.isascii() or not url.isprintable() or " " in url:
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
        _ = parsed.port
    except ValueError:
        return None
    return parsed if parsed.hostname else None


def origin(parsed):
    """Scheme, lower-case host and effective port of a parsed address."""
    port = DEFAULT_PORTS.get(parsed.scheme) if parsed.port is None else parsed.port
    return parsed.scheme, parsed.hostname, port


def readable_download_url(env, url):
    """Whether the train token may go to this address: on the API origin, without userinfo."""
    api = split_address(env["GITHUB_API_URL"])
    parsed = split_address(url)
    if api is None or parsed is None or api.scheme not in DEFAULT_PORTS or "@" in parsed.netloc:
        return False
    return origin(parsed) == origin(api)


def readable_artifact(env, art):
    """Check the fields selection and download read; all but id and address may be null."""
    if not isinstance(art, dict):
        return False
    art_id = art.get("id")
    run = art.get("workflow_run")
    created = art.get("created_at")
    expired = art.get("expired")
    return (
        isinstance(art_id, int)
        and not isinstance(art_id, bool)
        and (run is None or isinstance(run, dict))
        and (created is None or isinstance(created, str))
        and (expired is None or isinstance(expired, bool))
        and readable_download_url(env, art.get("archive_download_url"))
    )


def artifact_list(env, conf, head_sha):
    """Read one page of named artifacts, refusing unreadable lists on this pull."""
    if budget_spent(conf.get("sweep_started")):
        raise RefusedError(f"sweep budget of {SWEEP_SECONDS} s spent before the artifact list read")
    url = (
        f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/"
        f"actions/artifacts?name=regenerated-{head_sha}&per_page={ARTIFACT_PAGE}"
    )
    answer = call(url, env["TRAIN_TOKEN"], "GET")
    if not isinstance(answer, dict) or not isinstance(answer.get("artifacts"), list):
        raise RefusedError(f"GET {url}: no artifacts list")
    if not all(readable_artifact(env, art) for art in answer["artifacts"][:ARTIFACT_PAGE]):
        raise RefusedError(f"GET {url}: malformed artifact entry")
    return answer["artifacts"]


def find_artifact(env, conf, pull):
    """Select the newest matching artifact from an allowed workflow before downloading."""
    head_sha = pull["headRefOid"]
    head_branch = pull["headRefName"]
    artifacts = artifact_list(env, conf, head_sha)
    matching = []
    for art in artifacts[:ARTIFACT_PAGE]:
        if art.get("expired"):
            continue
        run = art.get("workflow_run") or {}
        if run.get("head_sha") == head_sha and run.get("head_branch") == head_branch:
            matching.append(art)
    if not matching:
        return None
    matching.sort(key=lambda a: (a.get("created_at") or "", a.get("id") or 0), reverse=True)
    refusal = ""
    for art in matching[:ARTIFACT_PAGE]:
        run = art["workflow_run"]
        path, html_url = read_artifact_producer(env, conf, art)
        if path in conf["regenerate_workflows"]:
            return {**art, "workflow_run": {**run, "html_url": html_url}}
        if not refusal:
            refusal = f"artifact {art['id']} from unapproved workflow {path}"
    raise RefusedError(refusal)


@contextlib.contextmanager
def refuse_unreadable_download(step, url):
    """Name the step, never the address, in each refusal of this download request.

    A listed address may be longer than the note, and a storage address is signed.
    """
    try:
        yield
    except RefusedError as err:
        err.args = (f"{step}: {str(err).removeprefix(f'GET {url}: ')}",)
        raise
    except (ValueError, RecursionError) as err:
        raise RefusedError(f"{step}: unreadable download answer: {err}") from err


def download_artifact(env, art):
    """Download the artifact zip without sending Authorization to the storage URL."""
    url = art["archive_download_url"]
    step = f"artifact {art['id']} download"
    with refuse_unreadable_download(step, url):
        redirect = call(url, env["TRAIN_TOKEN"], "GET", redirect=False)
    if not isinstance(redirect, Redirect) or not redirect["location"]:
        raise RefusedError(f"{step}: expected 302 redirect to storage URL")
    storage_url = redirect["location"]
    storage = split_address(storage_url)
    if storage is None:
        raise RefusedError(f"{step}: unreadable storage URL")
    expected_scheme = urllib.parse.urlsplit(env["GITHUB_API_URL"]).scheme
    if storage.scheme != expected_scheme:
        raise RefusedError(f"{step}: storage URL scheme {storage.scheme!r} != {expected_scheme!r}")
    # A host label the resolver cannot encode raises ValueError only when the request starts.
    with refuse_unreadable_download(f"artifact {art['id']} storage", storage_url):
        return call(storage_url, None, "GET", raw=True)


def check_zip_members(repo, num, zf):
    """Validate zip members against zip bombs and duplicates; return file member names."""
    namelist = zf.namelist()
    if len(namelist) != len(set(namelist)):
        raise RefusedError(f"{repo} #{num}: duplicate zip member names")
    file_members = set()
    total_size = 0
    for info in zf.infolist():
        if info.file_size < 0 or info.file_size > MAX_ARTIFACT_BYTES:
            raise RefusedError(
                f"{repo} #{num}: zip member {info.filename} exceeds {MAX_ARTIFACT_BYTES} bytes"
            )
        total_size += info.file_size
        if total_size > MAX_ARTIFACT_BYTES:
            raise RefusedError(f"{repo} #{num}: zip total size exceeds {MAX_ARTIFACT_BYTES} bytes")
        if info.filename.endswith("/"):
            if info.file_size > 0:
                raise RefusedError(f"{repo} #{num}: directory entry {info.filename!r} has size > 0")
        else:
            file_members.add(info.filename)
    return file_members


def check_safe_path(repo, num, p, allowlist):
    """Ensure path has no parent traversal, leading slash, backslash, and is allowlisted."""
    if "\\" in p or p.startswith("/") or ".." in p or p not in allowlist:
        raise RefusedError(f"{repo} #{num}: path {p!r} not allowed")


def check_manifest_entry(repo, num, entry, allowlist, seen_paths):
    """Validate one manifest file entry schema and allowlist path."""
    if not isinstance(entry, dict):
        raise RefusedError(f"{repo} #{num}: manifest files entry is not a dict")
    p, size, sha = entry.get("path"), entry.get("bytes"), entry.get("sha256")
    if not isinstance(p, str) or not isinstance(sha, str):
        raise RefusedError(f"{repo} #{num}: invalid manifest entry types")
    if type(size) is not int or size < 0:
        raise RefusedError(f"{repo} #{num}: invalid manifest entry types")
    if p in seen_paths:
        raise RefusedError(f"{repo} #{num}: duplicate path {p!r} in manifest files")
    seen_paths.add(p)
    check_safe_path(repo, num, p, allowlist)
    return p, size, sha


def read_manifest(repo, num, head, zf):
    """Read and validate top-level manifest.json from the zip archive."""
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except Exception as err:
        raise RefusedError(f"{repo} #{num}: invalid manifest.json: {err}") from err
    if not isinstance(manifest, dict):
        raise RefusedError(f"{repo} #{num}: manifest.json root is not a dict")
    if manifest.get("schema") != "horistes.generated-files.v1":
        raise RefusedError(f"{repo} #{num}: unexpected manifest schema {manifest.get('schema')!r}")
    if manifest.get("head") != head:
        raise RefusedError(f"{repo} #{num}: manifest head {manifest.get('head')} != {head}")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise RefusedError(f"{repo} #{num}: manifest files is not a list")
    return manifest, files


def read_member(repo, num, zf, member):
    """Read one file member; a damaged, encrypted or unknown compression refuses the artifact."""
    try:
        return zf.read(member)
    except Exception as err:
        raise RefusedError(f"{repo} #{num}: unreadable member {member!r}: {err}") from err


def extract_manifest_files(repo, num, zf, files, names, allowlist):
    """Validate and extract file members declared in manifest.json."""
    expected = {"manifest.json"}
    file_bytes = {}
    seen_paths = set()
    for entry in files:
        p, size, sha = check_manifest_entry(repo, num, entry, allowlist, seen_paths)
        member = f"files/{p}"
        if member not in names:
            raise RefusedError(f"{repo} #{num}: member {member!r} missing from artifact")
        expected.add(member)
        content = read_member(repo, num, zf, member)
        if len(content) != size:
            raise RefusedError(f"{repo} #{num}: {p} size {len(content)} != {size}")
        if hashlib.sha256(content).hexdigest() != sha:
            raise RefusedError(f"{repo} #{num}: {p} sha256 mismatch")
        file_bytes[p] = content
    if names != expected:
        extra = sorted(names - expected)
        raise RefusedError(f"{repo} #{num}: artifact contains unexpected members: {extra}")
    return file_bytes


def validate_artifact(env, pull, data, allowlist):
    """Validate zip content and manifest, returning (manifest, file_bytes_by_path)."""
    repo = env["GITHUB_REPOSITORY"]
    num = pull["number"]
    head = pull["headRefOid"]
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as err:
        raise RefusedError(f"{repo} #{num}: bad zip archive: {err}") from err
    names = check_zip_members(repo, num, zf)
    if "manifest.json" not in names:
        raise RefusedError(f"{repo} #{num}: manifest.json missing from artifact")
    manifest, files = read_manifest(repo, num, head, zf)
    file_bytes = extract_manifest_files(repo, num, zf, files, names, allowlist)
    return manifest, file_bytes


def contents_at(env, path, revision):
    """Read one repository file at a caller-selected immutable commit."""
    url = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/contents/{path}?ref={revision}"
    return call(url, env["TRAIN_TOKEN"], "GET")


def filter_changed_files(env, pull, file_bytes):
    """Files from the artifact whose content differs from headRefOid."""
    changed = {}
    for path, data in file_bytes.items():
        try:
            head_file = contents_at(env, path, pull["headRefOid"])
        except RefusedError as err:
            if "HTTP 404" in str(err):
                head_file = None
            else:
                raise
        try:
            blob_sha = git_blob_id(data)
        except (OSError, ValueError) as err:
            raise RefusedError(f"cannot verify the Git blob for {path}: {err}") from err
        if head_file and head_file.get("sha") == blob_sha:
            continue
        changed[path] = data
    return changed


def bot_slug(conf):
    """The app slug without the bot user's suffix."""
    return conf["bot_login"].removesuffix("[bot]")


def regenerate_message(conf, pull, art):
    """The wrapped regenerate body with an app-slug sign-off and the bot's email."""
    run = art.get("workflow_run") or {}
    run_ref = run.get("html_url") or run.get("id") or "unknown"
    bot_login = conf["bot_login"]
    bot_id = conf["bot_id"]
    trailer = f"Signed-off-by: {bot_slug(conf)} <{bot_id}+{bot_login}@users.noreply.github.com>"
    paragraph = (
        f"Regenerated by the dependency update's own workflow run {run_ref}, "
        f"artifact regenerated-{pull['headRefOid']}."
    )
    wrapped = textwrap.fill(paragraph, width=72, break_long_words=False, break_on_hyphens=False)
    return f"{wrapped}\n\n{trailer}"


def commit_generated_files(env, conf, pull, art, changed):
    """Commit changed generated files to the pull request branch via createCommitOnBranch."""
    additions = [
        {"path": path, "contents": base64.b64encode(data).decode("ascii")}
        for path, data in sorted(changed.items())
    ]
    variables = {
        "input": {
            "branch": {
                "repositoryNameWithOwner": env["GITHUB_REPOSITORY"],
                "branchName": pull["headRefName"],
            },
            "expectedHeadOid": pull["headRefOid"],
            "fileChanges": {"additions": additions},
            "message": {
                "headline": REGENERATE_HEADLINE,
                "body": regenerate_message(conf, pull, art),
            },
        }
    }
    data = graphql(env, COMMIT_MUTATION, variables)
    if not data.get("createCommitOnBranch", {}).get("commit", {}).get("oid"):
        raise RefusedError(f"#{pull['number']}: createCommitOnBranch returned no commit")


def is_candidate(pull, default_branch, conf):
    """Whether a pull request is a candidate for generated file regeneration."""
    if pull["mergeStateStatus"] == "BEHIND":
        # The update tool rebases a behind head next and drops a commit on it (record 0066).
        return False
    if not pull["headRefName"].startswith(conf["dependency"]):
        return False
    if pull["isDraft"] or pull["isCrossRepository"]:
        return False
    if pull["baseRefName"] != default_branch:
        return False
    labels = label_names(pull)
    holds = labels & (conf["hold"] | HOLD_LABELS)
    review = conf["review_labels"] - HOLD_LABELS
    if not labels_complete(pull) or not holds.issubset(review):
        # An unread label may be a hold.
        return False
    # The verdict reports only the first hold and can hide a release (record 0158).
    return not release_or_reserved(pull, labels, conf)


def regenerate(env, conf, repo, rows, notes, held):
    """Commit regenerated files for one candidate dependency update, or None.

    Security updates go first, then the head that has waited longest: a head the
    update tool or the train pushed since is served after one never served.
    """
    if repo["defaultBranchRef"] is None:
        # An empty repository has no default branch and no pull requests.
        return None
    default_branch = repo["defaultBranchRef"]["name"]
    # Holds added this sweep are absent from the listed labels. Keep all rows for the armed wait.
    candidates = [
        pull
        for pull, _ in rows
        if pull["number"] not in held and is_candidate(pull, default_branch, conf)
    ]
    candidates.sort(key=head_since)
    candidates = [pull for pull, _ in serving_order([(pull, None) for pull in candidates], conf)]
    if not candidates:
        return None
    allowlist = allowlist_paths(env, default_branch)
    if allowlist is None:
        return None
    for pull in candidates:
        armed = [
            other
            for other, reason in rows
            if other["number"] != pull["number"]
            and other["baseRefName"] == default_branch
            and not is_security(other, conf)
            and not (reason == "merge state BLOCKED" and is_red(other))
            and other.get("autoMergeRequest")
            and reason != "behind"
        ]
        if armed:
            notes[pull["number"]] = f"regenerate waits: #{armed[0]['number']} is armed"
            continue
        try:
            art = find_artifact(env, conf, pull)
            if not art:
                continue
            data = download_artifact(env, art)
            _, file_bytes = validate_artifact(env, pull, data, allowlist)
            changed = filter_changed_files(env, pull, file_bytes)
        except RefusedError as err:
            notes[pull["number"]] = f"{FILES_REFUSED}{err}"[:200]
            continue
        if not changed:
            continue
        state = pull_merge_state(env, pull["number"])
        if state == "BEHIND":
            notes[pull["number"]] = "behind since the read: not regenerated"
            continue
        if state in (None, "UNKNOWN"):
            notes[pull["number"]] = f"merge state {state or 'missing'}: not regenerated"
            return f"#{pull['number']} merge state {state or 'missing'}: regenerate waits"
        commit_generated_files(env, conf, pull, art, changed)
        notes.wrote(pull["number"], "generated files committed")
        return f"committed generated files to #{pull['number']}"
    return None


def re_arm_after_review(env, conf, pull, notes):
    """Read reviews before disarming and re-arming a drifted headline; unread stays armed."""
    if late_review_hold(env, conf, pull, notes, arming=True):
        # The forge confirmed the disarm of the late hold in the listed state.
        return None if pull.get("autoMergeRequest") else f"disarmed #{pull['number']}"
    disarm(env, pull)
    notes.wrote(pull["number"], "disarmed: title changed after arming")
    try:
        arm(env, conf, pull)
    except UnsignedBotError as err:
        notes[pull["number"]] = err.note
        return f"disarmed #{pull['number']}: its commits carry no Signed-off-by"
    notes.wrote(pull["number"], "re-armed: title changed after arming")
    return f"re-armed #{pull['number']}"


def auto_merge_hold(pull, reason, conf):
    """Return the auto-merge hold reason, including for an incomplete label read."""
    if needs_publication(pull, conf):
        return "the train verifies release evidence on the exact head before merging"
    cause = (reason if reason.startswith(REVIEW_BODY) else None) or required_status_hold(pull, conf)
    if cause:
        return cause
    label = min(label_names(pull) & (conf["hold"] | HOLD_LABELS), default=None)
    if label is not None:
        return f"labelled {label}"
    return None if labels_complete(pull) else HOLD_LABELS_INCOMPLETE


def re_arm_drifted(env, conf, served, held, notes):
    """Refresh a drifted squash headline on an armed pull request without a hold.

    With required_status or review_bots, disarm for direct landing by the train.
    Otherwise read reviews again before disarming and re-arming; a held review or
    lack of sign-off ends the run disarmed, so later steps do not read it as armed.
    """
    for pull, reason in served[:PULL_LIMIT]:
        if auto_merge_hold(pull, reason, conf):
            continue
        if pull["number"] in held or not drifted(pull, conf):
            continue
        if cause := arming_hold(pull):
            notes[pull["number"]] = f"not re-armed: {cause}"
            continue
        if conf.get("required_status") or conf.get("review_bots"):
            disarm(env, pull)
            notes.wrote(
                pull["number"], "disarmed: title changed after arming, the train lands it directly"
            )
            return f"disarmed #{pull['number']}"
        outcome = re_arm_after_review(env, conf, pull, notes)
        if outcome:
            return outcome
    return None


def dequeue(env, pull):
    """Take the entry out of the queue; the pull then reads as not queued.

    Refused unless the answer names the entry that was taken out (record 0138).
    """
    answer = write_state(env, DEQUEUE, pull)
    entry = written(answer, "dequeuePullRequest", "mergeQueueEntry", "id")
    if not isinstance(entry, str) or not entry:
        raise RefusedError(f"#{pull['number']}: the forge did not report its queue entry removed")
    pull["isInMergeQueue"] = False
    return entry


def queue_entry(env, pull_id, started):
    """Read the entry before removal and again immediately before each cancel."""
    deadline = started + SWEEP_SECONDS if started is not None else None
    data = read_graphql(env, QUEUE_ENTRY, {"id": pull_id}, deadline=deadline)
    queued = written(data, "node", "isInMergeQueue")
    entry = written(data, "node", "mergeQueueEntry")
    if queued is False and entry is None:
        return None, None
    ident, sha = written(entry, "id"), written(entry, "headCommit", "oid")
    if queued is not True or not isinstance(ident, str) or not ident:
        raise RefusedError("cannot read the queue entry")
    return ident, sha if isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha) else None


class QueueGroup(NamedTuple):
    """The removed entry owns runs only on its queue branch and exact group commit."""

    pull_id: str
    prefix: str
    sha: str

    def matches(self, run):
        """Check both the listing and the live run before cancelling."""
        return (
            run.get("event") == "merge_group"
            and run.get("head_sha") == self.sha
            and run.get("status") in ("queued", "in_progress")
            and isinstance(run.get("head_branch"), str)
            and re.fullmatch(re.escape(self.prefix) + "[0-9a-f]{40}", run["head_branch"])
            and dispatch_integer(run.get("id"))
            and run["id"] > 0
        )

    def removed(self, env, started):
        """An unbuilt replacement cannot prove that the old commit is unused."""
        entry, sha = queue_entry(env, self.pull_id, started)
        return entry is None or (sha is not None and sha != self.sha)


def cancel_group_runs(env, conf, group, notes, number):
    """Cancel active runs from one bounded page. A refusal leaves the removal in place."""
    if not conf.get("actions_write"):
        notes.add(number, NO_CANCEL_RIGHT)
        return
    started = conf.get("sweep_started")
    if budget_spent(started):
        notes.add(number, CANCEL_BUDGET_NOTE)
        return
    page = read_runs(env, {"head_sha": group.sha, "event": "merge_group", "page": 1})
    runs = page["workflow_runs"][:RUN_PAGE]
    if len(runs) == RUN_PAGE or page.get("total_count", 0) > RUN_PAGE:
        notes.add(number, "only the first page of queue runs was read")
    ids = dict.fromkeys(run["id"] for run in runs if group.matches(run))
    for run_id in ids:
        outcome = cancel_run(env, run_id, started, group=group)
        if outcome == "cancelled":
            notes.add(number, f"cancelled queue run {run_id}")
        if outcome in ("stopped", "kept"):
            notes.add(number, CANCEL_BUDGET_NOTE if outcome == "stopped" else "group queued again")
            break


def queue_comment(reason, head, slug):
    """Keep a reason on one line without markup, mentions, closing words or notice lines."""
    digest = hashlib.sha256(reason.encode()).hexdigest()[:16]
    marker = f"<!-- merge-train-dequeue {slug} {head} {digest} -->"
    plain = re.sub(r"[^a-zA-Z0-9 :.,/-]", " ", reason)
    plain = re.sub(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b", " ", plain)
    text = " ".join(plain.split())
    text = re.sub(r"(?i)\b(?:pullrequestreview-|review )(?=[0-9])", "review ID ", text)
    text = re.sub(r"(?i)(?:review )?limit reached", "capacity exhausted", text)[:240]
    return marker, f"{QUEUE_MESSAGE}{text}\n{marker}"


def queue_comment_seen(data, slug, marker):
    """Only the app's own comment counts. A partial read cannot prove absence."""
    comments = written(data, "node", "comments")
    if _connection_hold(comments, "comments") or "totalCount" not in comments:
        raise RefusedError("cannot read all comments")
    seen = False
    for comment in comments["nodes"][:100]:
        author, body = comment.get("author"), comment.get("body")
        if not isinstance(body, str) or not isinstance(author, dict):
            raise RefusedError("cannot read comment or author")
        login, kind = author.get("login"), author.get("__typename")
        if not isinstance(login, str) or not isinstance(kind, str):
            raise RefusedError("cannot read comment author")
        if kind == "Bot" and login.removesuffix("[bot]") == slug and marker in body:
            seen = True
    return seen


def comment_removal(env, conf, pull, reason):
    """Read the pull request comments after removal, then post once per head and reason."""
    slug = bot_slug(conf)
    head = pull["headRefOid"]
    if not re.fullmatch("[0-9a-f]{40}", head) or not re.fullmatch("[a-zA-Z0-9-]+", slug):
        raise RefusedError("cannot read the pull request head or train login")
    marker, body = queue_comment(reason, head, slug)
    data = read_graphql(env, QUEUE_COMMENTS, {"id": pull["id"]})
    if not queue_comment_seen(data, slug, marker):
        api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}"
        call(f"{api}/issues/{pull['number']}/comments", env["TRAIN_TOKEN"], "POST", {"body": body})


def remove_entry(env, conf, pull, reason, notes):
    """Remove once. Only confirmed removals get a comment and group cleanup."""
    number = pull["number"]
    try:
        entry, sha = queue_entry(env, pull["id"], conf.get("sweep_started"))
    except RefusedError as err:
        entry, sha = None, None
        notes.add(number, f"queue read refused: {refusal_line(err)}")
    removed = dequeue(env, pull)
    notes.wrote(number, f"dequeued: {reason}")
    try:
        with refuse_unusable(UNUSABLE):
            if sha and removed == entry:
                prefix = f"gh-readonly-queue/{pull['baseRefName']}/pr-{number}-"
                group = QueueGroup(pull["id"], prefix, sha)
                cancel_group_runs(env, conf, group, notes, number)
            else:
                notes.add(number, "group commit unknown, no runs cancelled")
    except RefusedError as err:
        notes.add(number, f"queue runs left: {refusal_line(err)}")
    try:
        with refuse_unusable(UNUSABLE):
            comment_removal(env, conf, pull, reason)
    except RefusedError as err:
        notes.add(number, f"queue comment skipped: {refusal_line(err)}")


@contextlib.contextmanager
def keep_refusal(refused):
    """Keep the refusal of one write in refused, so that the holds after it are still tried."""
    try:
        with refuse_unusable(UNUSABLE):
            yield
    except RefusedError as err:
        refused.append(err)


def disarm_red_scanning(env, rows, notes, conf):
    """Disarm or dequeue a held pull request (decision records 0068, 0070, 0076 and 0122).

    Returns the refusals. After one, the others are tried until the time of the holds is over.
    """
    refused, started = [], review_reads_started(conf.get("sweep_started"))
    for pull, reason in rows:
        if refused and over_budget(started):
            break
        if pull.get("isInMergeQueue"):
            status_hold = required_status_hold(pull, conf)
            if needs_publication(pull, conf) and reason.startswith("dependency release "):
                status_hold = reason
            if status_hold:
                with keep_refusal(refused):
                    remove_entry(env, conf, pull, status_hold, notes)
        if not pull.get("autoMergeRequest"):
            continue
        cause = has_red_code_scanning(pull) or auto_merge_hold(pull, reason, conf)
        if cause:
            with keep_refusal(refused):
                disarm(env, pull)
                notes.wrote(pull["number"], f"disarmed: {cause}")
    return refused


def _strip_html_comments(text):
    """Text without its closed <!-- --> comments, in one pass over the text.

    The result equals re.sub(r"<!--.*?-->", "", text, flags=re.S): an opener with no
    closer after it stays, with the rest of the text. The regular expression rescans
    the rest of the text at every such opener, quadratic on a bot's body.
    """
    out, pos = [], 0
    for _ in range(text.count("<!--") + 1):
        start = text.find("<!--", pos)
        end = -1 if start < 0 else text.find("-->", start + 4)
        if end < 0:
            break
        out.append(text[pos:start])
        pos = end + 3
    out.append(text[pos:])
    return "".join(out)


def _summaries(text):
    """The content of each closed <summary> element, in one pass over the text.

    The tag may have attributes and letters of any case.
    """
    out, start = [], None
    for tag in _SUMMARY_TAG.finditer(text):
        if start is None and not tag[1]:
            start = tag.end()
        elif start is not None and tag[1]:
            out.append(text[start : tag.start()])
            start = None
    return out


def _has_review_info(body):
    """Whether a <summary> element holds "Review info", ASCII letters in any case.

    Same answer as the expression <summary>(?:(?!</summary>).)*?Review info.*?</summary>
    for ASCII text, in one pass; a non-ASCII letter that only re.I folds reads as no
    match, which holds the pull request.
    """
    return any("review info" in text for text in _summaries(body.translate(_ASCII_LOWER)))


def _fence_mark(line):
    """The code fence a line starts with as (character, length, text after it), or None."""
    text = line.lstrip(" ")
    mark = text[:1]
    if mark not in ("`", "~") or len(line) - len(text) > 3:
        return None
    rest = text.lstrip(mark)
    length = len(text) - len(rest)
    return (mark, length, rest.strip(" \t")) if length >= 3 else None


def _outside_fences(body):
    """The lines outside fenced code, one line for each fence, or None for hidden lines.

    A fence that never closes hides what follows. A comment that goes on in the next line
    can hide the start or the end of a fence.
    """
    out, opened = [], None
    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        mark = _fence_mark(line)
        if opened:
            if mark and mark[0] == opened[0] and mark[1] >= opened[1] and not mark[2]:
                opened = None
        elif mark and not (mark[0] == "`" and "`" in mark[2]):
            opened = mark
            out.append("fenced code")
        elif line.rfind("<!--") > line.rfind("-->"):
            return None
        else:
            out.append(line)
    return None if opened else out


def _heading(line):
    """The lower-case title of a Markdown heading line, or None."""
    text = line.lstrip(" ")
    title = text.lstrip("#")
    if not 1 <= len(text) - len(title) <= 6 or title[:1] not in (" ", "\t"):
        return None
    return title.strip().rstrip("#").rstrip().lower()


def _summary_labels(summary):
    """The lower-case alt values of the tags in a <summary>."""
    return {
        (found[2] or found[3] or found[4] or "").strip().lower()
        for tag in _TAG.findall(summary)
        for found in _ATTRIBUTE.finditer(tag)
        if found[1].lower() == "alt"
    }


def _group_title(summary):
    """The lower-case text of a <summary> without tags, leading signs, count and (Beta).

    A tag that _TAG cannot read and an ASCII sign before the text stay in the title, so no
    known title matches.
    """
    text = " ".join(_TAG.sub(" ", summary).replace("&nbsp;", " ").split())
    title = text[_LEADING_SIGNS.match(text).end() :].lower().removesuffix(" (beta)")
    return title.rstrip("0123456789():· ")


def _unknown_section(body):
    """Whether a CodeRabbit body has a section or group the train does not know.

    Such a section can hold findings without a review thread, so it holds the pull
    request. The body still has its HTML comments, since a comment mark in an attribute
    hides nothing from a reader. What can hide a section holds the pull request too: a
    code fence that never closes, a comment of several lines, a <summary> tag without its
    partner, and in a <summary> a comment, a code fence, an ASCII sign before the title or
    a tag the train cannot read, such as one with "<" or ">" in an attribute.
    """
    lines = _outside_fences(body)
    if lines is None:
        return True
    text = "\n".join(lines)
    tags = _SUMMARY_TAG.findall(text)
    pairs = len(tags) // 2
    if len(_SUMMARY_START.findall(text)) != len(tags) or tags != ["", "/"] * pairs:
        return True
    headings = {_heading(line) for line in lines} - {None}
    summaries = _summaries(text)
    labels = {label for summary in summaries for label in _summary_labels(summary)}
    groups = {_group_title(text) for text in summaries}
    return not (
        headings <= _CODERABBIT_HEADINGS
        and labels <= _CODERABBIT_LABELS
        and groups <= _CODERABBIT_GROUPS
    )


def _coderabbit_finding(posted):
    """Whether a CodeRabbit review carries a finding, from its body with its comments.

    What stands in a closed code fence is an example: a count, a caution mark, a comment or
    a mark of a clean review. Lines that hide each other make the section unknown. A body
    of comments alone is clean when none of them holds one of these.
    """
    shown = "\n".join(_outside_fences(posted) or ())
    clean = _strip_html_comments(shown)
    for text in (shown, clean):
        if any(int(n) > 0 for n in _CODERABBIT_COUNTS.findall(text)) or "[!CAUTION]" in text:
            return True
    if _unknown_section(posted):
        return True
    if not clean.strip():
        return False
    return "Actionable comments posted:" not in clean and not _has_review_info(clean)


def _sourcery_finding(body):
    """Whether a non-empty comment-stripped Sourcery review body carries a finding."""
    if _SOURCERY_MARKERS.search(body):
        return True
    if any(int(m.group(1)) < int(m.group(2)) for m in _SOURCERY_LINKED_MET.finditer(body)):
        return True
    return not any(opener in body for opener in _SOURCERY_CLEAN_OPENERS)


def _codacy_finding(body):
    """Whether a comment-stripped Codacy review body carries a finding."""
    return "No blocking issues noticed" not in body or bool(_UNCHECKED_BOX.search(body))


def _bot_body_has_finding(login, raw_body):
    """Whether the body of a formal bot review carries a finding."""
    if login == "coderabbitai":
        return _coderabbit_finding(raw_body or "")
    body = _strip_html_comments(raw_body or "").strip()
    if login == "codacy-production":
        return _codacy_finding(body)
    if not body:
        return False
    if login == "sourcery-ai":
        return _sourcery_finding(body)
    return True


def _answer_texts(pr_author, detail):
    """Issue comments and review bodies by the PR author, plus all PR commit messages."""
    comments = (detail.get("comments") or {}).get("nodes") or []
    reviews = (detail.get("reviews") or {}).get("nodes") or []
    commits = (detail.get("commits") or {}).get("nodes") or []
    texts = [
        node.get("body") or ""
        for node in comments
        if (node.get("author") or {}).get("login") == pr_author
    ]
    texts += [
        node.get("body") or ""
        for node in reviews
        if (node.get("author") or {}).get("login") == pr_author
    ]
    texts += [(node.get("commit") or {}).get("message") or "" for node in commits]
    return texts


@functools.lru_cache(maxsize=512)
def _named_reviews(text):
    """The review ids a text names as pullrequestreview-<id> or review <id>.

    Every finding asks every text, so each text is searched once.
    """
    named = re.finditer(r"\b(?:pullrequestreview-|review\s+)([0-9]+)\b", text, re.I)
    return frozenset(match[1] for match in named)


def _is_review_answered(review_id, texts):
    """Whether any text names pullrequestreview-<id> or review <id>."""
    return any(str(review_id) in _named_reviews(text) for text in texts)


def _mark_start(text):
    """Where the first HTML tag, code fence or strike mark of a reply starts, or its end.

    A web address between < and > is none, and neither is a mark in plain code: between two
    single backticks on one line, without a | inside, where the first one starts the line or
    follows a blank. A link can take a backtick into its address or title, and a table can end
    code at a |. So every mark counts, in code too, from the first backtick, [ or open web
    address on that is no part of such code or address. A backtick or [ that a backslash
    escapes is passed over.
    """
    code = r"(?<![^ \n])`[^`\n|]+`(?!`)"
    plain = rf"[^`\\<~\[]|\\[\\`\[]?|<https?://[^\s<>]*>|<(?![a-z/!?])|{code}"
    clear = re.match(rf"(?:{plain})*+", text, re.I).end()
    mark = re.compile(r"```|~|<(?!https?://)[a-z/!?]", re.I).search(text, clear)
    return mark.start() if mark else len(text)


# How a line of a reply may start to count as plain text: after a heading, list marks or a task
# box, a letter, a digit, _, any character outside ASCII or one of the forms listed here. An
# empty line passes too. No other start does, whatever the forge makes of it.
_PLAIN_LINE = re.compile(
    r"""[ ]{0,3}+(?:
        (?:\#{1,6}[ ]{1,4})?+
        (?:(?:[*+-]|\d{1,9}[.)])(?:[ ]{1,4}|\t))*+(?:\[[ x]\]\s+)?+
        (?:\w|[^\x00-\x7f]|[("'@`./]|\\(?!>)|-{1,2}>[ ]|\*{1,3}[^\s*]
           |<https?://|\[[^\[\]\\\n]*\](?!:))
        |\Z)""",
    re.X | re.I,
)


def _own_words(body):
    """The paragraphs of a reply that are plain text and not a copy of the train's notice.

    Every line of such a paragraph starts in a way that _PLAIN_LINE lists. One other line, such
    as a quotation, a footnote or a line indented like code, and the whole paragraph goes: a
    quotation can run on in the next line without a mark. The forge skips one byte order mark at
    the start, so it is skipped here too. The notice names a review and a head, and somebody may
    copy it without a mark. An HTML tag, a code fence or a strike mark can reach over any number
    of paragraphs, and its line can be the head of a table: nothing counts from the line of
    the first one on (_mark_start).
    """
    lines = body.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    mark = _mark_start(lines)
    end = mark if mark == len(lines) else lines.rfind("\n", 0, mark) + 1
    parts = re.split(r"\n(?:[ \t]*\n)+", lines[:end])
    notice = QUEUE_MESSAGE.strip()
    return "\n\n".join(
        part
        for part in parts
        if all(map(_PLAIN_LINE.match, part.split("\n"))) and notice not in " ".join(part.split())
    )


@functools.lru_cache(maxsize=512)
def _answered_at_head(body, head):
    """The review ids that the own words of one reply name beside the whole head commit.

    Only here "review ID <id>" counts too, the form of the train's notice (ADR-0160). Every
    finding asks every reply, so each reply is parsed once.
    """
    words = _own_words(body)
    if not head or not re.search(rf"\b{re.escape(head)}\b", words, re.I):
        return frozenset()
    by_id = re.finditer(r"\breview\s+ID\s+([0-9]+)\b", words, re.I)
    return _named_reviews(words) | {match[1] for match in by_id}


def _is_answer(review_id, body, head):
    """Whether the own words of one reply name the review and the whole head commit."""
    return str(review_id) in _answered_at_head(body, head)


def _author_answers_by_id(pr_author, detail, review_id):
    """Whether the author, a person, answers this review in a reply that names the head."""
    head = detail.get("headRefOid")
    return any(
        _is_answer(review_id, node.get("body") or "", head)
        for kind in ("comments", "reviews")
        for node in (detail.get(kind) or {}).get("nodes") or []
        if (author := node.get("author") or {}).get("login") == pr_author
        and author.get("__typename") == "User"
    )


def _answer_candidates(pr_author, detail, review_id, head=None):
    """Human non-author logins and associations whose comments or reviews name this review.

    With a head, the same comment or review must name that commit too, outside quotations.
    """

    def names_review(body):
        if head is not None:
            return _is_answer(review_id, body, head)
        by_id = _is_answer(review_id, body, detail.get("headRefOid"))
        return by_id or _is_review_answered(review_id, [body])

    nodes = [
        node
        for kind in ("comments", "reviews")
        for node in (detail.get(kind) or {}).get("nodes") or []
    ]
    return [
        (author["login"], node.get("authorAssociation"))
        for node in nodes
        if (author := node.get("author") or {}).get("login")
        and author.get("__typename") != "Bot"
        and author["login"] != pr_author
        and names_review(node.get("body") or "")
    ]


def _ranked_logins(candidates):
    """Distinct logins ordered by best association, with first-seen ties kept stable."""
    ranks = {}
    for answers in candidates:
        for login, association in answers:
            rank = ANSWER_ASSOCIATION_RANK.get(association, ANSWER_UNRANKED)
            ranks[login] = min(ranks.get(login, ANSWER_UNRANKED), rank)
    return sorted(ranks, key=ranks.get)


def _candidate_findings(candidates, remaining, candidate):
    """Still-unanswered findings named by this candidate's comments or reviews."""
    return [
        finding
        for finding, answers in candidates
        if finding in remaining and any(login == candidate for login, _ in answers)
    ]


def _certain_findings(candidates, remaining, unread):
    """Still-unanswered findings that no login with an unread right has answered."""
    return [
        finding
        for finding, answers in candidates
        if finding in remaining and not any(login in unread for login, _ in answers)
    ]


def _granted(right, login):
    """Whether this login can write; a refused read names the login."""
    try:
        return right(login)
    except ReadTimeOverError:
        raise
    except RefusedError as err:
        raise RefusedError(f"cannot read the right of {login}: {err}") from err


def _maintainer_unanswered(pr_author, detail, unanswered, right, head=None):
    """Remaining findings after at most ANSWER_RIGHTS globally ordered permission reads.

    When the time ends, the findings that no further read could clear remain. Without one
    the end of the time raises.
    """
    candidates = [
        (finding, _answer_candidates(pr_author, detail, finding[1], head)) for finding in unanswered
    ]
    allowed = _ranked_logins(answers for _, answers in candidates)[:ANSWER_RIGHTS]
    remaining = set(unanswered)
    for position, candidate in enumerate(allowed):
        pending = _candidate_findings(candidates, remaining, candidate)
        if not pending:
            continue
        try:
            granted = _granted(right, candidate)
        except ReadTimeOverError:
            if certain := _certain_findings(candidates, remaining, set(allowed[position:])):
                return certain
            raise
        if granted:
            remaining.difference_update(pending)
    return [finding for finding in unanswered if finding in remaining]


def _contributor_unanswered(pr_author, detail, unanswered, right):
    """Remaining findings of an outside contributor's pull request after maintainer replies.

    An author who can write answers alone, so the replies of others release nothing there
    and their rights are not read (ADR-0160). When the time ends at the author's right, the
    findings that none of the accounts to be read has answered remain. Without one the end of
    the time raises.
    """
    head = detail.get("headRefOid")
    if not pr_author or not head:
        return unanswered
    candidates = [(f, _answer_candidates(pr_author, detail, f[1], head)) for f in unanswered]
    allowed = _ranked_logins(answers for _, answers in candidates)[:ANSWER_RIGHTS]
    unnamed = _certain_findings(candidates, set(unanswered), set(allowed))
    if unnamed == unanswered:
        return unanswered
    try:
        if _granted(right, pr_author):
            return unanswered
    except ReadTimeOverError:
        if unnamed:
            return unnamed
        raise
    return _maintainer_unanswered(pr_author, detail, unanswered, right, head)


def _connection_hold(conn, kind):
    """Validate one bounded connection, including counts and node shapes."""
    unread = f"{REVIEW_BODY}cannot read {kind}"
    if not isinstance(conn, dict) or not isinstance(conn.get("nodes"), list):
        return unread
    count = conn.get("totalCount", len(conn["nodes"]))
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return unread
    if count > 100 or len(conn["nodes"]) > 100:
        return f"{REVIEW_BODY}more than 100 {kind}, cannot read every answer"
    if count != len(conn["nodes"]):
        return unread
    if any(not isinstance(node, dict) for node in conn["nodes"][:100]):
        return unread
    return None


def asked_fields(query):
    """The names a GraphQL query asks for below each name; None for a plain value."""
    # Arguments go, and so does the field behind an alias: the answer uses the alias.
    words = re.findall(r"\w+|[{}]", re.sub(r"\([^()]*\)|:\s*\w+", "", query))
    top, name = {}, ""
    stack = [top]
    for word in words:
        if word == "{":
            stack.append({})
            stack[-2][name] = stack[-1]
        elif word == "}":
            stack.pop()
        else:
            name = word
            stack[-1][name] = None
    return top["ReviewBodies"]


def _wrong_value(name, value, asked):
    """Whether one value is of another kind than the query asks for."""
    if asked is None:
        kind, nullable = REVIEW_FIELD_KINDS[name]
        return not nullable if value is None else type(value) is not kind
    if value is None:
        return name in REVIEW_OBJECTS_NEEDED
    return not isinstance(value, dict)


def unexpected_value(detail):
    """The path of the first missing value, or value of a wrong kind, in a review answer."""
    asked = asked_fields(REVIEW_BODIES)["repository"]["pullRequest"]
    level = [("", detail, asked)]
    for _ in range(REVIEW_QUERY_DEPTH):
        below = []
        for path, value, fields in level:
            for name, inner in fields.items():
                here, found = f"{path}{name}", value.get(name)
                if name not in value or name == "nodes" and not isinstance(found, list | None):
                    return here
                found = (found or []) if name == "nodes" else [found]
                if any(_wrong_value(name, item, inner) for item in found):
                    return here
                below += [(f"{here}.", item, inner) for item in found if inner and item is not None]
        level = below
    return "too many levels" if level else None


def _review_connection_hold(detail):
    """Refuse unreadable or truncated connections before either review reader uses them."""
    if not isinstance(detail, dict):
        return f"{REVIEW_BODY}cannot read pull request"
    for kind in ("reviews", "comments", "commits"):
        if hold := _connection_hold(detail.get(kind), kind):
            return hold
    return None


def _head_review_hold(detail, review_bots):
    """An explicit reviewer allow-list requires at least one readable completed head review."""
    if not review_bots:
        return None
    evidence = review_evidence(detail)
    if any(
        login in review_bots and when is not None and on_head
        for login, when, on_head in evidence[:200]
    ):
        return None
    names = ", ".join(sorted(review_bots))
    head = str(detail.get("headRefOid") or "")[:7]
    return f"{REVIEW_BODY}review incomplete: no completed review by {names} on head {head}"


def _change_request_hold(reviews):
    """The hold for a person's change request without a later approval of that person."""
    request = standing_change_request([r for r in reviews if r.get("submittedAt")])
    if not request:
        return None
    return f"{REVIEW_BODY}change request by {request['author']['login']} stands"


class QueueLimit(str):
    """A review hold with only limit notices and no unanswered finding."""


def _queued_body_hold(pull, detail, right):
    """Check people's change requests and findings, also when a limit notice ends the review."""
    notice = queue_notice(detail)
    if notice.reason and not notice.limit_only:
        return REVIEW_BODY + notice.reason
    if not notice.reason:
        return _unanswered_body_hold(pull, detail, right)
    reviews = [r for r in detail["reviews"]["nodes"][:100] if not quota_review_only(r)]
    findings = {**detail, "reviews": {"nodes": reviews}}
    if hold := _unanswered_body_hold(pull, findings, right):
        return hold
    return QueueLimit(REVIEW_BODY + notice.reason)


def review_body_hold(pull, detail, right=None, review_bots=frozenset()):
    """Why a pull request waits for an incomplete review or unanswered body finding, or None."""
    if connection_hold := _review_connection_hold(detail):
        return connection_hold
    head = detail.get("headRefOid") or pull.get("headRefOid")
    if detail.get("headRefOid") and pull.get("headRefOid") != detail["headRefOid"]:
        return f"{REVIEW_BODY}head moved while reading reviews"
    detail_with_author = {**detail, "author": pull.get("author"), "headRefOid": head}
    if head_hold := _head_review_hold(detail_with_author, review_bots):
        return head_hold
    if pull.get("isInMergeQueue") and detail.get("headRefOid"):
        return _queued_body_hold(pull, detail_with_author, right)
    incomplete = review_incomplete(detail_with_author)
    if incomplete:
        return f"{REVIEW_BODY}{incomplete}"
    return _unanswered_body_hold(pull, detail_with_author, right)


def _bot_findings(detail):
    """The login and review id of every bot review whose body holds a finding."""
    findings = []
    for review in detail["reviews"]["nodes"][:100]:
        author = review.get("author") or {}
        if author.get("__typename") != "Bot" or review.get("state") not in _BODY_REVIEW_STATES:
            continue
        login = (author.get("login") or "").removesuffix("[bot]")
        review_id = review.get("databaseId")
        if _bot_body_has_finding(login, review.get("body")):
            findings.append((login, review_id))
    return findings


def _without_answer(pr_author, detail, findings):
    """The findings that neither the author nor a commit message answers."""
    texts = _answer_texts(pr_author, detail)
    return [
        (login, review_id)
        for login, review_id in findings
        if not _is_review_answered(review_id, texts)
        and not _author_answers_by_id(pr_author, detail, review_id)
    ]


def _unanswered_body_hold(pull, detail, right):
    """The hold for a person's change request on any head, or for a finding without an answer."""
    author_field = pull.get("author")
    pr_author = (author_field.get("login") or "") if isinstance(author_field, dict) else ""
    if hold := _change_request_hold(detail["reviews"]["nodes"][:100]):
        return hold
    findings = _bot_findings(detail)
    if not findings:
        return None
    unanswered = _without_answer(pr_author, detail, findings)
    if unanswered and right is not None:
        try:
            if is_bot(pull):
                unanswered = _maintainer_unanswered(pr_author, detail, unanswered, right)
            else:
                unanswered = _contributor_unanswered(pr_author, detail, unanswered, right)
        except ReadTimeOverError:
            raise
        except RefusedError as err:
            return f"{REVIEW_BODY}{err}"[:200]
    if not unanswered:
        return None
    login, review_id = unanswered[0]
    reason = (
        f"{REVIEW_BODY}{login} review {review_id} has findings "
        f"without a reply naming pullrequestreview-{review_id}"
    )
    if len(unanswered) > 1:
        return f"{reason} (and {len(unanswered) - 1} more)"
    return reason


def pull_review_bodies(env, number, deadline=None):
    """The reviews, issue comments, and commits of one pull request for body-hold checks."""
    owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
    asked = {"owner": owner, "name": name, "number": number}
    query = f"graphql {graphql_name(REVIEW_BODIES)}"
    data = read_graphql(env, REVIEW_BODIES, asked, deadline=deadline)
    if not isinstance(data, dict):
        raise RefusedError(f"{query}: data must be an object")
    found = data
    for field in ("repository", "pullRequest"):
        found = found.get(field)
        if found is None:
            return None
        if not isinstance(found, dict):
            raise RefusedError(f"{query}: {field} must be an object")
    return found


def collaborator_right(env, login, deadline=None):
    """Whether the collaborator has write or admin permission; a missing user does not.

    An answer without one of the forge's four values proves no right and no lack of one.
    """
    user = urllib.parse.quote(login, safe="")
    url = (
        f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/collaborators/{user}/permission"
    )
    try:
        with read_in_time(deadline):
            answer = call(url, env["TRAIN_TOKEN"], "GET", deadline=deadline)
    except RefusedError as err:
        if "HTTP 404" in str(err):
            return False
        raise
    if not isinstance(answer, dict):
        raise RefusedError(f"GET {url}: the answer is not a JSON object")
    if answer.get("permission") not in COLLABORATOR_RIGHTS:
        raise RefusedError("the answer holds no known permission")
    return answer["permission"] in ("admin", "write")


def read_review_hold(env, pull, review_bots=frozenset(), started=None):
    """The review-body hold of one pull request, or None; a failed read holds it.

    A read that the end of its time cut raises: the pull request was not reached.
    The reads of rights end at the same time; a finding that none of them could clear holds.
    """
    deadline = None if started is None else started + SWEEP_SECONDS
    try:
        detail = pull_review_bodies(env, pull["number"], deadline)
    except ReadTimeOverError:
        raise
    except RefusedError as err:
        return f"{REVIEW_BODY}cannot read: {err}"[:200]
    if not detail:
        return f"{REVIEW_BODY}cannot read: the forge returned no pull request"
    try:
        if hold := _review_connection_hold(detail):
            return hold
        if wrong := unexpected_value(detail):
            return f"{UNEXPECTED_SHAPE}{wrong}"
        return review_body_hold(
            pull,
            detail,
            right=lambda login: collaborator_right(env, login, deadline),
            review_bots=review_bots,
        )
    except (AttributeError, LookupError, TypeError, ValueError, re.error) as err:
        return f"{UNEXPECTED_SHAPE}{type(err).__name__}: {err}"[:200]


def forge_may_merge(pull):
    """Whether the forge can merge the pull request without the train: armed or queued."""
    return bool(pull.get("autoMergeRequest") or pull.get("isInMergeQueue"))


def review_body_eligible(pull, reason, conf):
    """Whether the train reads the review bodies of a pull request in this verdict."""
    served = reason in ("land", "behind", "red") or forge_may_merge(pull)
    return served and not is_bot_dependency(pull, conf)


def review_read_picks(env, eligible):
    """The pull requests whose review bodies this run reads.

    The first REVIEW_FIRST go in serving order. When more are eligible than REVIEW_READS,
    every other one that is queued or has auto-merge on is read too: unread, it stays so,
    and the forge can merge it. The run's own number and attempt pick among the rest, up to
    REVIEW_READS in all and at least one, so that no pull request can keep a later one unread
    in every run. One of these goes before those the forge can merge, which could use up the
    time.
    """
    first, later = eligible[:REVIEW_FIRST], eligible[REVIEW_FIRST:PULL_LIMIT]
    if len(eligible) > REVIEW_READS:
        run = f"{env['GITHUB_RUN_ID']} {env['GITHUB_RUN_ATTEMPT']}"
        later.sort(key=lambda pull: hashlib.sha256(f"{run} {pull['number']}".encode()).digest())
        armed = [pull for pull in later if forge_may_merge(pull)]
        others = [pull for pull in later if not forge_may_merge(pull)]
        drawn = others[: max(1, REVIEW_READS - REVIEW_FIRST - len(armed))]
        later = drawn[:1] + armed + drawn[1:]
    return first + later


def review_reads_started(sweep_started, reserve=0):
    """A start from which SWEEP_SECONDS end the review reads of one repository.

    They end after REVIEW_READ_SECONDS, or reserve seconds before the sweep when that is earlier.
    The reserve is at most half of the time left, so the reads have time in a late run too.
    """
    now = time.monotonic()
    share = now + REVIEW_READ_SECONDS - SWEEP_SECONDS
    if sweep_started is None:
        return share
    left = max(0, sweep_started + SWEEP_SECONDS - now)
    return min(share, sweep_started - min(reserve, left / 2))


def _queue_check_hold(pull, conf):
    """Require a landing state, every check suite read, no red check and no unfinished run.

    UNKNOWN passes here: the forge still computes that state, so _queue_entry_hold reads it again.
    """
    state = pull.get("mergeStateStatus")
    if state != "UNKNOWN" and state not in conf.get("accept", ()):
        return f"merge state {state} prevents landing"
    try:
        if unread := suite_page_hold(pull):
            return unread
        if not pull["latest"]["nodes"] or is_red(pull) or runs_pending(pull):
            return "head checks are not green"
    except (AttributeError, LookupError, TypeError):
        return "cannot read head checks"
    return None


def _queue_thread_hold(env, pull, started):
    """A partial or failed thread read cannot prove that all threads are resolved.

    A read that the deadline ends raises ReadTimeOverError: it is not reached, not failed.
    """
    try:
        data = read_graphql(
            env, QUEUE_THREADS, {"id": pull["id"]}, deadline=started + SWEEP_SECONDS
        )
    except ReadTimeOverError:
        raise
    except RefusedError as err:
        return f"cannot read review threads: {err}"
    threads = written(data, "node", "reviewThreads")
    if written(data, "node", "headRefOid") != pull["headRefOid"]:
        return "head changed while reading review threads"
    if _connection_hold(threads, "threads") or "totalCount" not in threads:
        return "cannot read all review threads"
    if any(thread.get("isResolved") is not True for thread in threads["nodes"][:100]):
        return "unresolved review thread"
    return None


def _queue_state_again(env, conf, pull, started):
    """The cause and the note after a second read of a merge state listed as UNKNOWN.

    Only a settled state outside accept is a cause. No answer leaves the state undecided.
    """
    undecided = "; merge state undecided"
    try:
        with refuse_unusable(UNUSABLE):
            state = pull_merge_state(env, pull["number"], deadline=started + SWEEP_SECONDS)
            if state is not None and not (isinstance(state, str) and state):
                raise TypeError("the merge state is no name")
    except ReadTimeOverError:
        return None, f"{undecided}, not read again in time"
    except RefusedError as err:
        return None, f"{undecided}, cannot read it again: {refusal_line(err)}"
    if state in (None, "UNKNOWN"):
        return None, undecided
    return (None if state in conf["accept"] else f"merge state {state} prevents landing"), ""


def _queue_entry_hold(env, conf, pull, started):
    """Why a queue entry with a limit-only hold comes out, or None, and what stayed open.

    When the time ends before the threads are read, the entry stays as one not reached.
    """
    cause, note = _queue_check_hold(pull, conf), ""
    if not cause and pull["mergeStateStatus"] == "UNKNOWN":
        cause, note = _queue_state_again(env, conf, pull, started)
    try:
        return cause or _queue_thread_hold(env, pull, started), note
    except ReadTimeOverError:
        return None, f"{note}; review threads not read in time"


def _apply_review_hold(env, conf, pull, hold, notes, refused, started):
    """Keep a queue entry with a limit-only hold unless a check or thread stands against it."""
    number = pull["number"]
    keep, unread = False, ""
    if isinstance(hold, QueueLimit):
        cause, unread = _queue_entry_hold(env, conf, pull, started)
        keep = not cause
        if cause:
            hold = REVIEW_BODY + cause
    if pull.get("isInMergeQueue") and not keep:
        with keep_refusal(refused):
            remove_entry(env, conf, pull, hold, notes)
    if pull.get("autoMergeRequest"):
        with keep_refusal(refused):
            disarm(env, pull)
            notes.wrote(number, f"disarmed: {hold}")
    if keep:
        note = f"left in the queue: {hold.removeprefix(REVIEW_BODY)}{unread}"
        if notes.changed(number):
            notes.add(number, note)
        return note
    return hold


def read_review_holds(env, conf, picks, notes, refused, reserve=0):
    """The review-body hold, or None, of each pull request read before the time is up.

    With notes, turn auto-merge off and remove held queue entries except those covered
    by ADR-0157 before the next read. The reads leave the last reserve
    seconds of the sweep free, or half of the time left when that is less.
    """
    holds = {}
    bots = conf.get("review_bots", frozenset())
    started = review_reads_started(conf.get("sweep_started"), reserve)
    for pull in picks:
        if over_budget(started):
            break
        number = pull["number"]
        try:
            hold = holds[number] = read_review_hold(env, pull, bots, started)
        except ReadTimeOverError:
            break
        if not hold or notes is None:
            continue
        holds[number] = _apply_review_hold(env, conf, pull, hold, notes, refused, started)
    return holds


def hold_review_bodies(env, conf, rows, notes, refused, plan=None):
    """Replace verdict reasons with the review-body holds of the pull requests read.

    review_read_picks chooses them; the forge just made each one in plan.drafted a draft, so
    it needs no read. When run cancels can come after the reads, these leave
    CANCEL_RESERVE_SECONDS of the sweep for them, or half of the time left when that is less;
    else they can use the whole sweep.
    An eligible pull request that is not chosen is neither queued nor has auto-merge on; it
    is held unread and read in a later run. One that the time did not reach is held too, and
    stays queued or armed as in a repository the sweep did not reach.
    """
    drafted = plan.drafted if plan else ()
    reserve = CANCEL_RESERVE_SECONDS if plan and cancels_can_come(plan, conf) else 0
    eligible = [
        pull
        for pull, reason in serving_order(rows, conf)[:PULL_LIMIT]
        if pull["number"] not in drafted and review_body_eligible(pull, reason, conf)
    ]
    picks = review_read_picks(env, eligible)
    holds = read_review_holds(env, conf, picks, notes, refused, reserve)
    conf["review_reads"] = len(holds)
    unread = dict.fromkeys(
        (pull["number"] for pull in eligible),
        f"{REVIEW_BODY}not read: more than {REVIEW_READS} pull requests to read in one run",
    )
    late = f"{REVIEW_BODY}not read: the time to read reviews in this run was over"
    unread.update({pull["number"]: late for pull in picks})
    return [
        (pull, (holds if pull["number"] in holds else unread).get(pull["number"]) or reason)
        for pull, reason in rows[:PULL_LIMIT]
    ]


def write_planned_holds(env, conf, verdicts, notes, plan, *, live, replan, plan_session):
    """Write the holds of the list, then those that wait for a read; return the refusals.

    A read can take long enough for the forge to merge an armed update ahead of a security
    fix, so the security drafts go first. plan_session may read the default branch; its
    drafts come next. The older events come last, and what they add is planned again.
    """
    refused = disarm_red_scanning(env, verdicts, notes, conf) if live else []
    started = review_reads_started(conf.get("sweep_started")) if live else None

    def hold(additions):
        if live and additions:
            planned = plan._replace(additions=additions)
            apply_hold_additions(env, planned, conf, refused, started=started)

    def session(target):
        with keep_refusal(refused):
            return plan_session(target) if plan_session else []
        return []

    hold(plan.additions)
    hold(session(plan))
    if replan and complete_hold_events(env, conf, [pull for pull, _ in verdicts]):
        revised = replan()
        session(revised)
        hold(extend_hold_plan(plan, revised).additions)
    return refused


def apply_holds(env, conf, verdicts, notes, plan, *, live, replan=None, plan_session=None):
    """Write every hold: the planned drafts first, then the reviews.

    The review reads can take minutes. Returns the rows with the review holds, and the
    refusals (ADR-0138). It lands and releases nothing, so it precedes the lease check.
    Without live nothing is written.
    """
    refused = write_planned_holds(
        env, conf, verdicts, notes, plan, live=live, replan=replan, plan_session=plan_session
    )
    listed = notes if live else None
    rows = hold_review_bodies(env, conf, verdicts, listed, refused, plan)
    for pull, reason in rows:
        if not notes.changed(pull["number"]):
            notes[pull["number"]] = reason
    return rows, refused


def late_review_hold(env, conf, pull, notes, *, arming=False):
    """Re-read before landing or arming; True holds, disarmed if already armed."""
    if is_bot_dependency(pull, conf):
        return False
    counter = "arming_reads" if arming else "review_reads"
    if arming and conf.get(counter, 0) >= ARMING_READS:
        notes[pull["number"]] = f"{REVIEW_BODY}not armed: review read budget spent this sweep"
        return True
    conf[counter] = conf.get(counter, 0) + 1
    hold = read_review_hold(env, pull, conf.get("review_bots", frozenset()))
    if not hold:
        return False
    if pull.get("autoMergeRequest"):
        disarm(env, pull)
        notes.wrote(pull["number"], f"disarmed: {hold}")
    else:
        notes[pull["number"]] = hold
    return True


def land_clean(env, conf, repo, served, notes):
    """Land or enqueue the oldest clean pull request whose check suites were all read, or None.

    The verdict of an unread head stays "land", so that the security hold and the write hold
    still count it (decision record 0161).
    """
    for pull, reason in served:
        if reason == "land" and (unread := suite_page_hold(pull)):
            notes[pull["number"]] = unread
        elif reason == "land" and not late_review_hold(env, conf, pull, notes):
            hold = late_lander_lease(env, conf, repo, pull)
            if hold:
                notes[pull["number"]] = hold
                return hold
            try:
                done = land(env, conf, pull, repo.get("mergeQueue"))
            except UnsignedBotError as err:
                notes[pull["number"]] = err.note
                continue
            if done in {"landed", "queued"}:
                notes.wrote(pull["number"], done)
            else:
                notes[pull["number"]] = done
            return f"{done} #{pull['number']}"
    return None


def late_lander_lease(env, conf, repo, pull):
    """Refuse this sweep's landings if the lease changed; security remains exempt."""
    if is_security(pull, conf):
        return None
    try:
        owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
        data = read_graphql(env, LANDER_LEASE, {"owner": owner, "name": name})
        label = data["repository"]["landerLease"]
        if label is not None:
            label["description"]
        if label != repo.get("landerLease"):
            return "lander lease changed since the page read"
    except (RefusedError, KeyError, TypeError) as err:
        return f"lander lease unreadable: {type(err).__name__}: {err}"
    return None


def completed_attempt(commit):
    """A completed attempt's stamp, oid and failed suites, or None (ADR-0085)."""
    if commit is None:
        return None
    nodes = commit["checkSuites"]["nodes"]
    if len(nodes) >= SUITE_PAGE:
        raise ValueError("30-suite page may hide retry checks")
    suites = list(newest_suites(nodes).values())
    failed = [s for s in suites if s["conclusion"] in RED]
    if not failed and (
        not any(s["conclusion"] for s in suites)
        or any(s["workflowRun"] and not s["conclusion"] for s in suites)
    ):
        return None
    stamp = max(datetime.fromisoformat(s["createdAt"]) for s in (failed or suites))
    if stamp.tzinfo is None:
        raise ValueError("retry check timestamp has no timezone")
    return stamp, commit["oid"], failed


def compare_at(env, base, head):
    """Read the repository comparison at the two caller-selected commits."""
    url = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/compare/{base}...{head}"
    return call(url, env["TRAIN_TOKEN"], "GET")


def own_diff(env, base, head):
    """Merge-base file changes, excluding context and hunk offsets; refuse a full page."""
    files = compare_at(env, base, head)["files"]
    if len(files) >= COMPARE_FILE_LIMIT:
        raise ValueError("300 files may hide part of the own diff")
    return sorted(diff_file(file) for file in files)


def diff_file(file):
    """One file's identity and changed lines, or its blob sha when no patch is available."""
    patch = file.get("patch")
    if patch is not None and not isinstance(patch, str):
        raise ValueError("compare patch is not text")
    changes = changed_lines(patch) if patch is not None else file["sha"]
    return file["filename"], file.get("previous_filename", ""), file["status"], changes


def changed_lines(patch):
    """Changed lines with a newline marker only directly after the line it qualifies."""
    changes = []
    previous_changed = False
    for line in patch.split("\n"):
        changed = line.startswith(("+", "-"))
        if changed or (line.startswith("\\") and previous_changed):
            changes.append(line)
        previous_changed = changed
    return tuple(changes)


def same_retry_change(env, base, before, after):
    """Compare own diffs, then modes for surviving paths; removed paths have no entry."""
    files = own_diff(env, base, before)
    if files != own_diff(env, base, after):
        return False
    paths = [file[0] for file in files if file[2] != "removed"]
    if not paths:
        return True
    owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
    variables = {"owner": owner, "name": name, "before": before, "after": after}
    variables.update({f"p{index}": path for index, path in enumerate(paths)})
    declarations = ", ".join(f"$p{index}: String!" for index in range(len(paths)))
    fields = " ".join(f"f{index}: file(path: $p{index}) {{ mode }}" for index in range(len(paths)))
    query = (
        "query FileModes($owner: String!, $name: String!, $before: GitObjectID!, "
        f"$after: GitObjectID!, {declarations}) {{ "
        "repository(owner: $owner, name: $name) { "
        "before: object(oid: $before) { ...M } after: object(oid: $after) { ...M } } } "
        f"fragment M on Commit {{ {fields} }}"
    )
    modes = read_graphql(env, query, variables)["repository"]
    before_modes = tuple(modes["before"][f"f{index}"]["mode"] for index in range(len(paths)))
    after_modes = tuple(modes["after"][f"f{index}"]["mode"] for index in range(len(paths)))
    return before_modes == after_modes


def retry_exempt(pull, conf):
    """Security updates and urgent pulls bypass retry history and its read budget."""
    return is_security(pull, conf) or URGENT_LABEL in label_names(pull)


def read_retry(env, conf, now, reads, pull):
    """Cache one history result per pull in this sweep; defer uncached reads past the cap."""
    if retry_exempt(pull, conf):
        return None
    number = pull["number"]
    if number not in reads:
        if len(reads) >= RETRY_READ_LIMIT:
            return RETRY_DEFERRED
        reads[number] = retry_hold(env, conf, pull, now)
    return reads[number]


def retry_hold(env, conf, pull, now):
    """Recover the latest completed attempt from forge history; unreadable history holds."""
    if retry_exempt(pull, conf):
        return None
    try:
        owner, name = env["GITHUB_REPOSITORY"].split("/", 1)
        data = read_graphql(
            env, RETRY_HISTORY, {"owner": owner, "name": name, "number": pull["number"]}
        )
        node = data["repository"]["pullRequest"]
        if node["headRefOid"] != pull["headRefOid"]:
            raise ValueError("head moved while reading retry history")
        commits = [n["commit"] for n in node["commits"]["nodes"]]
        commits += [n["beforeCommit"] for n in node["timelineItems"]["nodes"]]
        completed = [attempt for c in commits if (attempt := completed_attempt(c))]
        if not completed:
            return None
        stamp, oid, failed = max(completed, key=lambda attempt: attempt[0])
        until = stamp + timedelta(days=RETRY_HOLD_DAYS)
        if not failed or now >= until:
            return None
        if not same_retry_change(env, node["baseRefOid"], oid, pull["headRefOid"]):
            return None
        names = ", ".join(retry_workflow(s) for s in failed)
        expiry = until.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return f"held for retry: diff unchanged since {oid[:12]} failed {names}; until {expiry}"
    except (RefusedError, AttributeError, KeyError, TypeError, ValueError) as err:
        return f"held for retry: history unreadable: {err}"


def retry_workflow(suite):
    """The failed workflow name, or the app slug for a non-Actions suite."""
    run = suite["workflowRun"]
    return run["workflow"]["name"] if run else (suite["app"] or {}).get("slug", "unknown app")


def hold_retries(env, conf, repo, served, notes, now, reads):
    """Hold retries before the first unheld candidate, within a scalar read budget."""
    candidates = [p for p, reason in served if in_flight(p, reason)]
    candidates += [pull for pull, _ in updatable(repo, served, {}, conf)]
    holds = {}
    unheld = False
    for pull in candidates:
        hold = read_retry(env, conf, now, reads, pull)
        if hold is RETRY_DEFERRED:
            break
        if not hold:
            unheld = True
            break
        holds[pull["number"]] = hold
    released = None
    if holds and not unheld:
        first = candidates[0]["number"]
        released = (
            first,
            f"retry hold released: no other pull request to serve ({holds.pop(first)})",
        )
        reads[first] = None
    notes.update(holds)
    return [(p, holds.get(p["number"], r)) for p, r in served], released


def lander_order(repo):
    """The bounded order in an already validated lease description, or an empty tuple."""
    raw = repo["landerLease"]["description"].partition("; order=")[2]
    return tuple(int(number) for number in raw.split(",")) if raw else ()


def next_planned(repo, order):
    """The first open order entry, 0 when none is open, None when unordered or unknown.

    An entry missing from the pages read counts as closed only when every page was read;
    past an unread page it may still be open, so the order is unknown (ADR-0085).
    """
    opened = {p["number"] for p in repo["pullRequests"]["nodes"]}
    unread = repo["pullRequests"]["pageInfo"]["hasNextPage"]
    for number in order:
        if number in opened:
            return number
        if unread:
            return None
    return 0 if order else None


def serve_lander_order(served, notes, conf, lease, planned):
    """Keep security rows and the next planned pull; no known order yields all."""
    message = f"the lander holds the landing order until {lease}"
    if planned is None:
        return yield_to_lander(served, notes, conf, lease), message
    message += f"; #{planned} is next" if planned else "; no planned pull request is open"
    kept = []
    for pull, reason in served:
        if is_security(pull, conf) or pull["number"] == planned:
            kept.append((pull, reason))
        elif reason in ("land", "behind"):
            notes[pull["number"]] = message
    return kept, message


def lander_lease(repo, now):
    """The live lander lease expiry stamp or None; raise RefusedError on invalid lease."""
    try:
        lease = lease_until(repo, now)
        return lease
    except ValueError as err:
        raise RefusedError(f"{err}") from err


def lease_is_valid(repo, now):
    """Whether lander_lease will answer; run refuses the repository later when it does not."""
    try:
        lander_lease(repo, now)
    except RefusedError:
        return False
    return True


def dependency_publication_hold(env, pull, minimum, now, started=None):
    """Hold an opted-in update unless every target clears the publication window."""

    def read(fetch, *args):
        if budget_spent(started):
            raise ValueError("sweep budget exhausted")
        return fetch(*args)

    try:
        newest = newest_publication(
            partial(read, compare_at, env),
            partial(read, contents_at, env, "Cargo.lock"),
            pull["baseRefOid"],
            pull["headRefOid"],
            registry=partial(read, published),
        )
    except (RefusedError, OSError, http.client.HTTPException, KeyError, TypeError, ValueError):
        return "dependency release publication evidence unavailable for this head"
    if now - newest < minimum:
        return (
            f"dependency release published {newest:%Y-%m-%d %H:%M}Z, younger than the minimum age"
        )
    return None


def run(env, conf, repo, now, notes=None):
    """Execute one merge train cycle across served pull requests."""
    notes = Notes() if notes is None else notes
    pulls = repo["pullRequests"]["nodes"]
    release_age_repos = conf.get("release_age_repositories")
    if release_age_repos and env["GITHUB_REPOSITORY"].casefold() in release_age_repos:
        conf = {
            **conf,
            "publication_hold": partial(
                dependency_publication_hold, env, started=conf.get("sweep_started")
            ),
        }
    replaced = superseded(pulls)
    verdicts = [(pull, verdict(pull, repo, conf, now, replaced)) for pull in latest_rows(pulls)]
    notes.update({pull["number"]: reason for pull, reason in verdicts})
    live = conf["switch"] != "off"
    # A security update a review body holds is still the fix the others wait for (record 0062).
    order = serving_order(verdicts, conf)
    replan = partial(plan_dependency_holds, repo, order, conf, now)
    session = partial(plan_session_hold, env, repo, conf, now)
    plan = replan()
    rows, refused = apply_holds(
        env, conf, verdicts, notes, plan, live=live, replan=replan, plan_session=session
    )
    if refused:
        # The other holds were tried while time was left; nothing is released or landed now.
        note_hold_changes(plan, notes)
        note_kept_holds(plan, notes, conf)
        with keep_refusal(refused):
            cancel_planned_draft_runs(env, plan, notes, conf)
        raise refused[0]
    if not live:
        note_kept_holds(plan, notes, conf)
        dry_note_unsigned_dependencies(env, conf, repo, rows, notes)
        return rows, notes, "switched off: nothing landed or updated"
    lease = lander_lease(repo, now)
    served = serving_order(rows, conf)
    apply_dependency_holds(env, plan, notes, conf)
    held = {pull["number"]: label for pull, label, _ in plan.additions}
    served = [
        (pull, f"labelled {held[pull['number']]}" if pull["number"] in held else reason)
        for pull, reason in served
    ]
    planned = next_planned(repo, lander_order(repo)) if lease else None
    lease_note = f"the lander holds the landing order until {lease}"
    if lease:
        served, lease_note = serve_lander_order(served, notes, conf, lease, planned)
    hold = write_hold(served, conf, now)
    if hold:
        served = yield_to_write(served, notes, conf, hold)
    outcome = serve_cycle(env, conf, repo, served, notes, now, held, lease)
    if lease and planned is not None:
        outcome = f"{outcome}; {lease_note}"
    elif lease and outcome == "no pull request at a mergeable state":
        outcome = lease_note
    return rows, notes, outcome


def serve_cycle(env, conf, repo, served, notes, now, held, lease):
    """Try a write or landing before reading retry history for pending updates."""
    outcome = regenerate(env, conf, repo, served, notes, held)
    if outcome:
        return outcome
    verdicts = {num: notes.verdict(num) for num in notes}
    refused = {num: note for num, note in verdicts.items() if note.startswith(FILES_REFUSED)}
    outcome = (
        re_arm_drifted(env, conf, served, held, notes)
        or land_clean(env, conf, repo, served, notes)
        or serve_pending(env, conf, repo, served, notes, now, lease)
    )
    for number, note in refused.items():
        # A later step replaces the note; the reason for the missing files stays beside it.
        if note not in notes[number]:
            notes.add(number, note)
    return outcome


def serve_pending(env, conf, repo, served, notes, now, lease):
    """Hold unchanged failed retries before checking in-flight heads or updating one."""
    reads = {}
    check_retry = None if lease else partial(read_retry, env, conf, now, reads)
    served, released = (
        (served, None) if lease else hold_retries(env, conf, repo, served, notes, now, reads)
    )
    if released:
        notes[released[0]] = released[1]
    holding = [pull["number"] for pull, reason in served if in_flight(pull, reason)]
    if holding:
        return f"#{holding[0]} is armed and in flight"
    outcome = refresh(
        served, notes, lambda run: run_jobs(env, run), lambda pull: toggle_refresh(env, pull), conf
    )
    if not outcome:
        advance(env, conf, repo, served, notes, check_retry)
    if released and notes.verdict(released[0]) != released[1]:
        notes.add(*released)
    return outcome or "no pull request at a mergeable state"


def report(name, repo, rows, notes, outcome):
    """Return the report records for one repository with open pull requests."""
    lines = [
        f"### {name}: {refusal_line(outcome)}",
        "",
        "| Pull request | Merge state | Train |",
        "|---|---|---|",
    ]
    lines += [
        f"| #{note_cell(pull['number'])} | {note_cell(pull['mergeStateStatus'])} "
        f"| {note_cell(notes[pull['number']])} |"
        for pull, _ in rows
    ]
    if repo["pullRequests"]["pageInfo"]["hasNextPage"]:
        lines += ["", "Only the 100 oldest open pull requests were read."]
    listed = {pull["number"] for pull, _ in rows}
    past = [number for number in notes if number not in listed]
    if past:
        lines += ["", "Held drafts past the pull requests read:", ""]
        lines += [f"- #{note_cell(number)}: {note_cell(notes[number])}" for number in past]
    return lines


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(env, conf):
    """A JWT of the app, signed RS256 by openssl; the key goes through a pipe, never a file."""
    openssl = shutil.which("openssl")
    if not openssl:
        raise RefusedError("openssl is not on the runner: the app's JWT cannot be signed")
    now = int(time.time())
    claims = {"iat": now - 60, "exp": now + JWT_SECONDS, "iss": conf["client_id"]}
    head = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    signing_input = f"{head}.{b64url(json.dumps(claims).encode())}"
    try:
        with key_pipe(env["TRAIN_APP_KEY"]) as read_end:
            done = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", f"/dev/fd/{read_end}"],
                executable=openssl,
                input=signing_input.encode(),
                capture_output=True,
                pass_fds=(read_end,),
                timeout=TIMEOUT,
                check=False,
            )
    except subprocess.TimeoutExpired as err:
        raise RefusedError(
            f"openssl timed out after {TIMEOUT} seconds signing the app's JWT"
        ) from err
    except OSError as err:
        failure = os_failure(err)
        raise RefusedError(f"openssl failed signing the app's JWT ({failure})") from err
    if done.returncode != 0 or not done.stdout:
        raise RefusedError(f"openssl could not sign the app's JWT (exit {done.returncode})")
    return f"{signing_input}.{b64url(done.stdout)}"


# Unique name, other required strings and fields that cause the sweep to skip a row.
LISTING_FIELDS = {
    "/app/installations": ("account.login", (), ("suspended_at",)),
    "/installation/repositories": ("full_name", ("name",), ("archived", "disabled")),
}


def listing_batch(path, answer, key):
    """Require a list at the expected location, including on the last page."""
    if key is not None:
        answer = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(answer, list):
        raise RefusedError(f"GET {path}: expected a list in {key or 'response'}")
    return answer


def listing_text(path, item, field):
    """Read a required string, following dotted fields only through objects."""
    value = item
    for part in field.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise RefusedError(f"GET {path}: expected non-empty string {field}")
    if field == "full_name" and not re.fullmatch(r"[^/\s]+/[^/\s]+", value):
        raise RefusedError(f"GET {path}: expected owner/name in full_name")
    return value


def record_listing_entry(path, item, by_id, by_name):
    """Validate each row's names before deduplicating by ID, casefolded name and skip flags."""
    unique_field, other_fields, skip_fields = LISTING_FIELDS[path]
    item_id = item.get("id") if isinstance(item, dict) else None
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
        raise RefusedError(f"GET {path}: expected a positive integer id")
    name = listing_text(path, item, unique_field).casefold()
    for field in other_fields:
        value = listing_text(path, item, field)
        if field == "name" and value.casefold() != name.split("/", 1)[1]:
            raise RefusedError(f"GET {path}: name must match the repository in full_name")
    if by_name.setdefault(name, item_id) != item_id:
        raise RefusedError(f"GET {path}: duplicate {unique_field} across IDs")
    if item_id not in by_id:
        by_id[item_id] = item
        return
    first = by_id[item_id]
    if listing_text(path, first, unique_field).casefold() != name:
        raise RefusedError(f"GET {path}: conflicting {unique_field} for the same ID")
    for field in skip_fields:
        if bool(first.get(field)) != bool(item.get(field)):
            raise RefusedError(f"GET {path}: conflicting {field} for the same ID")


def pages(env, token, path, key=None):
    """Validate the entire listing before serving the first entry for each ID.

    An outage after the first page is a refusal, as in pull_pages.
    """
    by_id = {}
    by_name = {}
    for page in range(1, MAX_PAGES + 1):
        later = refuse_unread() if page > 1 else contextlib.nullcontext()
        with later:
            answer = call(f"{env['GITHUB_API_URL']}{path}?per_page=100&page={page}", token, "GET")
        batch = listing_batch(path, answer, key)
        for item in batch:
            record_listing_entry(path, item, by_id, by_name)
        if len(batch) < 100:
            return list(by_id.values())
    raise RefusedError(f"GET {path}: more than {MAX_PAGES * 100} entries")


def mint(env, conf, installation, rights, repositories=None):
    """An installation token with exactly these rights, for these repositories only."""
    body = {"permissions": rights}
    if repositories is not None:
        body["repositories"] = repositories
    url = f"{env['GITHUB_API_URL']}/app/installations/{installation['id']}/access_tokens"
    try:
        answer = call(url, app_jwt(env, conf), "POST", body)
    except RefusedError as err:
        if "HTTP 422 " in str(err) and UNGRANTED in str(err):
            raise UngrantedError(str(err)) from err
        raise
    with refuse_unusable("the answer to a token request"):
        return answer["token"]


def revoke(env, token):
    """Revoke the token; a failed revocation warns and the sweep goes on (record 0080).

    The token expires within the hour on its own; a revocation that raised used to end
    the whole sweep from a `finally`, hiding the repository's result.
    """
    try:
        call(f"{env['GITHUB_API_URL']}/installation/token", token, "DELETE")
    except RefusedError as err:
        annotate("warning", "Merge train", f"token not revoked, it expires within the hour: {err}")


def repository_metadata(url, token):
    """Read metadata without automatic redirects or exposing response bodies in failures."""
    try:
        return call(url, token, "GET", redirect=False)
    except RefusedError as err:
        cause = err.__cause__
        if isinstance(cause, urllib.error.HTTPError):
            if cause.code == 404:
                return REPOSITORY_NOT_FOUND
            raise ValueError(f"HTTP {cause.code}") from None
        if isinstance(cause, (ValueError, RecursionError)):
            raise ValueError("invalid repository metadata") from None
        raise ValueError("repository metadata request failed") from None


def repository_id(api, token, entry):
    """Resolve an entry's ID, following at most one allow-listed redirect on the API origin."""
    answer = repository_metadata(f"{api}/repos/{urllib.parse.quote(entry, safe='/')}", token)
    if isinstance(answer, Redirect):
        location = answer["location"]
        allowed = rf"{re.escape(api)}/(?:repositories/[0-9]+|repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
        if not isinstance(location, str) or not re.fullmatch(allowed, location):
            raise ValueError("unsafe repository redirect")
        answer = repository_metadata(location, token)
        if isinstance(answer, Redirect):
            raise ValueError("second repository redirect")
    if answer is REPOSITORY_NOT_FOUND:
        return None
    repo_id = answer.get("id") if isinstance(answer, dict) else None
    if isinstance(repo_id, bool) or not isinstance(repo_id, int):
        raise ValueError("invalid repository metadata: missing integer id")
    return repo_id


def over_budget(started):
    """Whether the sweep has run past SWEEP_SECONDS."""
    return time.monotonic() - started > SWEEP_SECONDS


class RepositorySelection(NamedTuple):
    """IDs to exclude, confirmed input matches and any installation warning."""

    ids: frozenset[int]
    matched: set[str]
    warnings: list[str]


def repository_ids(env, conf, installation, token, listed, started, setting="release_off"):
    """Resolve each unmatched name once. A failed read excludes the entire installation."""
    entries = conf[setting]
    if not entries:
        return RepositorySelection(frozenset(), set(), [])
    current = {target["full_name"].casefold(): target["id"] for target in listed}
    listed_ids = frozenset(current.values())
    matched = current.keys() & entries
    resolved = {current[name] for name in matched}
    warnings = []
    for entry in sorted(entries - matched):
        try:
            if over_budget(started):
                raise ValueError(f"sweep budget of {SWEEP_SECONDS} s spent")
            repo_id = repository_id(env["GITHUB_API_URL"], token, entry)
        except ValueError as err:
            action = "all held" if setting == "held_repositories" else "release train off"
            message = (
                f"{setting} entry {entry}: {err}; {action} for installation {installation['id']}"
            )
            annotate("warning", "Merge train", message, records=warnings)
            return RepositorySelection(listed_ids, matched, warnings)
        if repo_id is not None:
            resolved.add(repo_id)
            if repo_id in listed_ids:
                matched.add(entry)
    return RepositorySelection(frozenset(resolved), matched, warnings)


@contextlib.contextmanager
def refuse_unread():
    """Keep a read failure a refusal: shared or write-capable steps, or a read answered in part."""
    try:
        yield
    except UnreadError as err:
        raise RefusedError(str(err)) from err.__cause__


def repositories(env, conf, installation, identity, started):
    """Read both repository lists with the installation's read-only token.

    The first call fills identity with the bot login and id, using that token.
    """
    token = mint(env, conf, installation, LIST_RIGHTS)
    try:
        if not identity:
            with refuse_unread():
                identity["bot_login"], identity["bot_id"] = bot_identity(env, conf, token)
        listed = pages(env, token, "/installation/repositories", "repositories")
        held = repository_ids(env, conf, installation, token, listed, started, "held_repositories")
        off = repository_ids(env, conf, installation, token, listed, started)
    finally:
        revoke(env, token)
    targets = [r for r in listed if not r.get("archived") and not r.get("disabled")]
    return targets, held, off


def close_issues(env, conf, installation, target, now, lines):
    """Close the open issues that pull requests the app merged name as closed.

    Each closed issue adds its line to lines at once, so a later refusal cannot take it away.
    The token for it carries issues write and nothing else, and is minted only when
    an issue is to be closed.
    """
    owner, name = target["full_name"].split("/", 1)
    data = read_graphql(env, MERGED, {"owner": owner, "name": name})
    merged = data["repository"]["pullRequests"]["nodes"]
    bot = bot_slug(conf)
    since = now - timedelta(days=CLOSE_DAYS)
    found = issues_to_close(merged, target["full_name"], bot, since)
    if not found:
        return
    try:
        token = mint(env, conf, installation, ISSUE_RIGHTS, [target["name"]])
    except RefusedError as err:
        numbers = ", ".join(f"#{issue}" for _, _, issue in found)
        raise RefusedError(f"issues {numbers} stay open, no issues write: {err}") from err
    url = f"{env['GITHUB_API_URL']}/repos/{target['full_name']}/issues"
    try:
        for number, oid, issue in found:
            text = f"Closed by #{number}, which the merge train merged as {oid}."
            call(f"{url}/{issue}/comments", token, "POST", {"body": text})
            call(f"{url}/{issue}", token, "PATCH", {"state": "closed", "state_reason": "completed"})
            lines.append(f"Closed issue #{issue}: #{number} merged as {oid[:7]}.")
    finally:
        revoke(env, token)


def unsigned_bot_entries(target, notes):
    """The formatted unsigned bot pull requests skipped during this repository run."""
    return [
        f"{target['full_name']} #{num}" for num, note in notes.items() if SKIP_UNSIGNED_BOT in note
    ]


def repository_rights(conf, installation):
    """The token permissions for one repository, requesting actions write only when granted."""
    if conf["switch"] != "on":
        rights = READ_RIGHTS
    elif (installation.get("permissions") or {}).get("actions") == "write":
        rights = {**WRITE_RIGHTS, "actions": "write"}
    else:
        rights = WRITE_RIGHTS
    if conf["required_status"]:
        rights = {**rights, **STATUS_RIGHTS}
    return rights


def warn_cannot_cancel(installation, notes):
    """Warn once per installation when queued runs on a held draft could not be cancelled."""
    if installation.get("_cancel_warned") or not any(
        NO_CANCEL_RIGHT in note for note in notes.values()
    ):
        return
    installation["_cancel_warned"] = True
    account = (installation.get("account") or {}).get("login") or "unknown"
    annotate("warning", "Merge train cannot cancel", f"{account} has not accepted actions: write")


def refused_report(name, repo, notes):
    """The report of a repository whose run a refusal ended, with what was noted until then."""
    # The verdict "land" is a plan; beside a refusal it would read as a landing.
    notes = {n: "clean, no landing confirmed" if v == "land" else v for n, v in notes.items()}
    pulls = latest_rows(repo["pullRequests"]["nodes"])
    rows = [(pull, notes[pull["number"]]) for pull in pulls if pull["number"] in notes]
    return report(name, repo, rows, notes, "refused before the end, the notes stop there")


MOVED_NOTES = (
    "armed",
    "re-armed",
    "disarmed",
    "updated",
    "queued",
    "dequeued",
    "refreshed",
    "held",
    "released",
)


def moved_something(notes):
    """Whether a confirmed write in the notes changed a pull request, whatever came after it."""
    steps = (step for steps in notes.writes.values() for step in steps)
    parts = (part for step in steps for part in step.split("; "))
    return any(
        part.startswith(MOVED_NOTES) or part == "generated files committed" for part in parts
    )


def with_section_notes(name, outcome, section, lines):
    """The section followed by lines; without a section they get a heading of their own."""
    if not lines:
        return section
    return [*(section or [f"### {name}: {refusal_line(outcome)}"]), "", *lines]


@refuse_unusable(UNUSABLE)
def one(env, conf, installation, target, now, started):
    """The train in one repository, with a token for that repository alone."""
    rights = repository_rights(conf, installation)
    token = mint(env, conf, installation, rights, [target["name"]])
    name = target["full_name"]
    local = {**env, "GITHUB_REPOSITORY": name, "TRAIN_TOKEN": token}
    conf = {
        **conf,
        "actions_write": rights.get("actions") == "write",
        "sweep_started": started,
        "producer_reads": ProducerReadBudget(),
        "dispatch_notes": [],
    }
    closed = conf["section_notes"] = []
    notes = Notes()
    reader = PullPageReader(started)
    try:
        # The whole result is built in here: after a write, no answer may cost the report.
        with refuse_unusable(UNUSABLE):
            repo = fetch(local, conf, reader)
            with refuse_unread():
                rows, notes, outcome = run(local, conf, repo, now, notes)
                if conf["switch"] == "on":
                    close_issues(local, conf, installation, target, now, closed)
            section = report(name, repo, rows, notes, outcome) if rows else []
            lines = [line for line in (reader.split_note(), *closed) if line]
            return (
                outcome,
                with_section_notes(name, outcome, section, lines),
                moved_something(notes),
                bool(repo["releaseConfig"] and repo["releaseManifest"]),
                unsigned_bot_entries(target, notes),
            )
    except RefusedError as err:
        add_refusal_context(err, ", ".join(conf["dispatch_notes"]))
        add_refusal_context(err, reader.split_note())
        err.unsigned_bots = unsigned_bot_entries(target, notes)
        # Without notes the run read nothing, and there is no row to report.
        section = refused_report(name, repo, notes) if notes else []
        err.section = with_section_notes(name, "refused before the end", section, closed)
        raise
    finally:
        # Before revoke, so a later refusal in this repository cannot skip the warning.
        warn_cannot_cancel(installation, notes)
        revoke(env, token)


@dataclass
class SweepResult:
    """Account tallies, report entries and release selections for one sweep."""

    accounts: dict[str, str | dict[str, int]] = dataclass_field(default_factory=dict)
    sections: list[str] = dataclass_field(default_factory=list)
    refusals: list[str] = dataclass_field(default_factory=list)
    skipped: list[str] = dataclass_field(default_factory=list)
    releases: list[dict[str, str]] = dataclass_field(default_factory=list)
    off: list[str] = dataclass_field(default_factory=list)
    unsigned_bots: list[str] = dataclass_field(default_factory=list)
    unread: list[str] = dataclass_field(default_factory=list)
    held: list[str] = dataclass_field(default_factory=list)


def refuse_required_status(installation, target, context, tally, refusals, reason):
    """Count and report a repository affected by a refused token request with statuses: read."""
    tally["refused"] += 1
    refusals.append(
        f"{target['full_name']}: required status {context}: "
        f"installation {installation['id']} refused the token request "
        f"that adds statuses: read: {reason}"
    )


def refuse_remaining_repositories(account, installation, rest, err, tally, refusals):
    """Count and report the installation's remaining repositories as refused."""
    tally["repositories"] += rest - 1
    tally["refused"] += rest
    refusals.append(
        f"{account}: installation {installation['id']} has not accepted the rights "
        f"the train asks for; {rest} repositories skipped: {refusal_line(err)}"
    )


def listed_installations(env, conf, started, result):
    """Record failed listings and yield each readable installation with the shared bot identity."""
    identity = {}
    unmatched = set(conf["held_repositories"])
    for installation in pages(env, app_jwt(env, conf), "/app/installations"):
        account = installation["account"]["login"]
        if installation.get("suspended_at"):
            result.accounts[account] = "suspended"
            continue
        try:
            with refuse_unusable(UNUSABLE):
                targets, held, off = repositories(env, conf, installation, identity, started)
        except UnreadError as err:
            result.unread.append(f"{account}: {refusal_line(err)}")
            result.unsigned_bots.extend(err.unsigned_bots)
            result.accounts[account] = "not read"
            continue
        except RefusedError as err:
            result.refusals.append(f"{account}: {refusal_line(err)}")
            result.accounts[account] = "refused"
            continue
        unmatched.difference_update(held.matched)
        result.sections.extend(held.warnings)
        result.sections.extend(off.warnings)
        yield installation, targets, held.ids, off.ids, identity
    for entry in sorted(unmatched):
        message = (
            f"held_repositories entry {entry}: no confirmed match in any readable installation"
        )
        annotate("warning", "Merge train", message, records=result.sections)


def sweep(env, conf, started):
    """Sweep installed repositories and distinguish unread listings and pulls from refusals."""
    default_status, status_by_repo = conf["required_status"]
    result = SweepResult()
    refusals, unsigned_bots = result.refusals, result.unsigned_bots
    listings = listed_installations(env, conf, started, result)
    for installation, targets, held, off, identity in listings:
        result.held.extend(t["full_name"] for t in targets if t["id"] in held)
        targets = [t for t in targets if t["id"] not in held]
        account = installation["account"]["login"]
        tally = {"repositories": 0, "landed": 0, "updated": 0, "refused": 0}
        result.accounts[account] = tally
        reason = ""
        for index, target in enumerate(targets):
            if over_budget(started):
                result.skipped.append(target["full_name"])
                continue
            tally["repositories"] += 1
            context = status_by_repo.get(target["full_name"].casefold(), default_status)
            if context and reason:
                refuse_required_status(installation, target, context, tally, refusals, reason)
                continue
            repo_conf = {**conf, **identity, "required_status": context}
            try:
                outcome, section, moved, release, unsigned = one(
                    env, repo_conf, installation, target, datetime.now(UTC), started
                )
            except UngrantedError as err:
                if context and not default_status:
                    reason = refusal_line(err)
                    refuse_required_status(installation, target, context, tally, refusals, reason)
                    continue
                refuse_remaining_repositories(
                    account, installation, len(targets) - index, err, tally, refusals
                )
                break
            except UnreadError as err:
                result.unread.append(f"{target['full_name']}: {refusal_line(err)}")
                unsigned_bots.extend(err.unsigned_bots)
                continue
            except RefusedError as err:
                tally["refused"] += 1
                refusals.append(f"{target['full_name']}: {refusal_line(err)}")
                unsigned_bots.extend(err.unsigned_bots)
                result.sections.extend([*err.section, ""] if err.section else [])
                continue
            tally["landed"] += outcome.startswith("landed")
            tally["updated"] += moved
            if section:
                result.sections.extend([*section, ""])
            unsigned_bots.extend(unsigned)
            if release:
                if target["id"] in off:
                    result.off.append(target["full_name"])
                else:
                    result.releases.append({"owner": account, "name": target["name"]})
    return result


def write_records(records, *, path=None, replace=False):
    """Flatten each record and write it to stdout or the requested file."""
    text = "\n".join(refusal_line(record) for record in records)
    if not replace:
        text += "\n"
    if path is None:
        sys.stdout.write(text)
    else:
        mode = "w" if replace else "a"
        with open(path, mode, encoding="utf-8") as handle:
            handle.write(text)


def review_bots_note(env):
    """Name the parsed opt-in policy once, including whitespace-only empty lists."""
    logins = check_review_bots(env.get("TRAIN_REVIEW_BOTS", ""))
    return (
        "review bots: " + ", ".join(sorted(logins))
        if logins
        else "review bots: none set, zero-review hold off"
    )


def release_summary(releases, off):
    """Bound the shared list once and report selected and omitted repositories."""
    lines = []
    if len(releases) > MAX_RELEASES:
        late = ", ".join(f"{r['owner']}/{r['name']}" for r in releases[MAX_RELEASES:])
        lines += ["", f"No release run, the job matrix holds {MAX_RELEASES}: {late}"]
        del releases[MAX_RELEASES:]
    if off:
        lines += ["", f"Release train off: {', '.join(off)}"]
    named = ", ".join(f"{r['owner']}/{r['name']}" for r in releases) or "none"
    lines += ["", f"Release pull requests and releases next: {named}"]
    return lines


def mostly_unread(result: SweepResult) -> str | None:
    """Alert when most attempts went unread and a complete tally shows no landings.

    A refusal can occur after a merge but before its landing reaches the tally.
    """
    if result.refusals:
        return None
    attempted = landed = 0
    for tally in result.accounts.values():
        if isinstance(tally, dict):
            attempted += tally["repositories"]
            landed += tally["landed"]
        elif tally == "not read":
            attempted += 1
    unread = len(result.unread)
    if attempted and landed == 0 and unread * 2 > attempted:
        return f"landed nothing and could not read {unread} of {attempted} entries"
    return None


def summary(env, result):
    """Return the sweep's report records and cap the release matrix."""
    lines = [
        "## Merge train sweep",
        "",
        review_bots_note(env),
        "",
        "| Account | Repositories | Landed | Updated | Refused |",
        "|---|---|---|---|---|",
    ]
    for account, tally in sorted(result.accounts.items(), key=lambda item: item[0].lower()):
        if isinstance(tally, str):
            lines.append(f"| {note_cell(account)} | {note_cell(tally)} | | | |")
        else:
            lines.append(
                f"| {note_cell(account)} | {note_cell(tally['repositories'])} "
                f"| {note_cell(tally['landed'])} | {note_cell(tally['updated'])} "
                f"| {note_cell(tally['refused'])} |"
            )
    if alert := mostly_unread(result):
        lines += ["", f"Alert: the train {refusal_line(alert)}."]
    if result.refusals:
        lines += ["", "Refused:", ""] + [f"- {refusal_line(line)}" for line in result.refusals]
    if result.unread:
        lines += [
            "",
            "Not read, the next run reads them again:",
            "",
            *(f"- {refusal_line(line)}" for line in result.unread),
        ]
    if result.unsigned_bots:
        lines += [
            "",
            "Bot pull requests without Signed-off-by, their producers sign them:",
            "",
            *(f"- {entry}" for entry in result.unsigned_bots),
        ]
    if result.held:
        lines += ["", f"Held by the caller: {', '.join(result.held)}"]
    if result.skipped:
        lines += ["", f"Not reached within {SWEEP_SECONDS} s: {', '.join(result.skipped)}"]
    return [*lines, *release_summary(result.releases, result.off), "", *result.sections]


class AnnotationRecord(str):
    """Plain summary text with its encoded stdout command."""

    def __new__(cls, summary_text, command):
        record = super().__new__(cls, summary_text)
        record.command = command
        return record


def escape_annotation(value, properties=None):
    """Encode flattened workflow command data or property text for the Actions runner."""
    escapes = {"%": "%25", "\r": "%0D", "\n": "%0A"}
    return value.translate(str.maketrans(escapes | (properties or {})))


def annotate(level, title, text, *, records=None):
    """Write a workflow annotation or queue it as a record for both report destinations."""
    title, text = refusal_line(title), refusal_line(text)
    encoded_title = escape_annotation(title, {":": "%3A", ",": "%2C"})
    line = f"::{level} title={encoded_title}::{escape_annotation(text)}"
    if records is None:
        write_records([line])
    else:
        records.append(AnnotationRecord(f"::{level} title={title}::{text}", line))


def emit(env, records):
    """Write single-line records, encoding workflow commands only on stdout."""
    write_records(
        record.command if isinstance(record, AnnotationRecord) else record for record in records
    )
    write_records(records, path=env["GITHUB_STEP_SUMMARY"])


def write_release_outputs(env, releases):
    """Write the selected releases as JSON for the downstream workflow and release file."""
    write_records(
        [f"releases={json.dumps(releases, separators=(',', ':'))}"], path=env["GITHUB_OUTPUT"]
    )
    if path := env.get("TRAIN_RELEASE_FILE"):
        payload = {"format": 1, "hold_labels": env["TRAIN_HOLD_LABELS"], "releases": releases}
        write_records([json.dumps(payload, separators=(",", ":"))], path=path, replace=True)


def refusal_line(err):
    """Render a report record on one line."""
    return " ".join(str(err).replace("\0", " ").splitlines())


def note_cell(note):
    """Render a value as one Markdown table cell."""
    return refusal_line(note).replace("|", r"\|")


def main(env):
    """Run one full train sweep across all installed repositories and report."""
    try:
        conf = settings(env)
    except InvalidSettingError as err:
        annotate("error", "Merge train setting", err)
        return 3
    try:
        result = sweep(env, conf, time.monotonic())
    except RefusedError as err:
        annotate("error", "Merge train refused", err)
        return 1
    emit(env, summary(env, result))
    write_release_outputs(env, result.releases)
    for line in result.refusals:
        annotate("error", "Merge train refused", line)
    for line in result.unread:
        annotate("warning", "Merge train not read", line)
    if result.skipped:
        annotate("warning", "Merge train", f"{len(result.skipped)} repositories not reached")
    if alert := mostly_unread(result):
        annotate("error", "Merge train mostly not read", alert)
        return 1
    return 1 if result.refusals else 0


if __name__ == "__main__":
    sys.exit(main(os.environ))
