# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Run the verification step on planted commits and read the arguments it gives make."""

import os

import ciwf
import pytest
from commit_message import git, refused
from conftest import ROOT
from expressions import interpolate
from test_commit_message_tool import PLANTED, tree_commit
from test_draft_stop import run_step


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Keep the caller's Git settings and worktree out of the planted repository."""
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    return tmp_path


def gate(repo, event_name, base, head=""):
    """Expand the step's event expressions and let a shell function stand in for make."""
    steps = ciwf.load(ROOT / ".github/workflows/ci.yml")["jobs"]["verify"]["steps"]
    [step] = [item for item in steps if item.get("name") == "Verification gate"]
    event = {
        "pull_request": {
            "base": {"sha": base if event_name == "pull_request" else ""},
            "head": {"sha": head},
        },
        "merge_group": {"base_sha": base if event_name == "merge_group" else ""},
        "before": base if event_name == "push" else "",
    }
    github = {"event_name": event_name, "event": event}
    env = {key: interpolate(value, {}, github=github) for key, value in step["env"].items()}
    env["GITHUB_EVENT_NAME"] = event_name
    stub = """make() { printf '%s\\n' "$@"; }\n"""
    done, _ = run_step({**step, "env": env, "run": stub + step["run"]}, False, repo)
    return done


def test_gate_excludes_main_commits_since_the_branch_was_cut(repo):
    """Only the stale event base includes the co-author on main."""
    old = tree_commit(repo)
    head = tree_commit(repo, parents=(old,))
    main = tree_commit(repo, PLANTED, (old,))
    merge = tree_commit(repo, "Merge pull request\n", (main, head))
    git(repo, "update-ref", "HEAD", merge)
    done = gate(repo, "pull_request", old, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == ["verify-all", f"BASE_REF={main}"]
    assert refused(repo, old) == {main: ["trailer Co-authored-by"]}
    assert refused(repo, main) == {}


def test_gate_refuses_an_unborn_head(repo):
    """A missing checkout is reported before make runs."""
    done = gate(repo, "pull_request", tree_commit(repo), tree_commit(repo, "Head\n"))
    assert done.returncode != 0
    assert done.stdout.startswith("::error") and "HEAD" in done.stdout
    assert "verify-all" not in done.stdout


def test_gate_refuses_a_different_second_parent(repo):
    """The error identifies the actual and expected heads before make runs."""
    base = tree_commit(repo)
    head = tree_commit(repo, parents=(base,))
    other = tree_commit(repo, "Other head\n", (base,))
    git(repo, "update-ref", "HEAD", tree_commit(repo, parents=(base, other)))
    done = gate(repo, "pull_request", base, head)
    assert done.returncode != 0
    assert done.stdout.startswith("::error") and other in done.stdout and head in done.stdout
    assert "verify-all" not in done.stdout


@pytest.mark.parametrize("count", [0, 1, 3])
def test_gate_requires_exactly_two_parents(repo, count):
    """An extra parent fails even when the second parent matches the event."""
    parents = [tree_commit(repo, f"parent {i}\n") for i in range(3)]
    git(repo, "update-ref", "HEAD", tree_commit(repo, parents=parents[:count]))
    done = gate(repo, "pull_request", parents[0], parents[1])
    assert done.returncode != 0
    assert done.stdout.startswith("::error") and f"found {count}" in done.stdout
    assert "verify-all" not in done.stdout


@pytest.mark.parametrize("event", ["merge_group", "push"])
def test_gate_uses_the_landing_event_base(repo, event):
    """The queue and push supply the base directly even on a single-parent checkout."""
    base = tree_commit(repo)
    parent = tree_commit(repo, parents=(base,))
    git(repo, "update-ref", "HEAD", tree_commit(repo, parents=(parent,)))
    done = gate(repo, event, base)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == ["verify-all", f"BASE_REF={base}"]
