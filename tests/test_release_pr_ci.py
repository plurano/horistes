# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the release action with only the local GH_BIN stand-in."""

import os
import subprocess
from pathlib import Path

import ciwf
import pytest
from conftest import ROOT

ACTION = ROOT / "actions/release-pr-ci"
REPO = "example/project"
BRANCH = "release-please--branches--main"
SHA = "a" * 40
HEAD = f"{BRANCH} {SHA} false"
WAITING = f"17 action_required {BRANCH} {REPO}"
POST = f"api --method POST repos/{REPO}/actions/runs/17/approve"
STUB = """#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> calls
case "$1 $2" in
  'pr list')
    if [[ -s failure ]]; then
      cat failure >&2
      if [[ ! -e permanent ]]; then
        : > failure
      fi
      exit 1
    fi
    cat heads ;;
  'api --method')
    [[ "$3" == POST && "$4" == repos/*/actions/runs/*/approve ]] ;;
  'api repos/'*'/actions/runs?'*) cat runs ;;
  *) exit 99 ;;
esac
"""


def release(
    root: Path,
    *,
    heads: str = HEAD,
    runs: str = WAITING,
    failure: str = "",
    **settings: str,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Record every request, returning the script result and ordered calls."""
    stub = root / "gh"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(0o755)
    for name, value in (("heads", heads), ("runs", runs), ("failure", failure)):
        (root / name).write_text(value, encoding="utf-8")
    env = {
        **os.environ,
        "GH_BIN": str(stub),
        "RELEASE_PR_CI_TRIES": "2",
        "RELEASE_PR_CI_WAIT": "0",
        "RELEASE_PR_CI_LIST_BACKOFF": "0",
        "RELEASE_PR_EXPECTED": "false",
        **settings,
    }
    done = subprocess.run(
        ["bash", str(ACTION / "release-pr-ci.sh"), REPO],
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    log = root / "calls"
    return done, log.read_text().splitlines() if log.exists() else []


def test_approve_waiting_run(tmp_path):
    """The list filters and exact head query precede the sole approval."""
    done, calls = release(tmp_path)
    assert done.returncode == 0, done.stderr
    listing, query, post = calls
    assert listing.startswith(f"pr list --repo {REPO} --state open --label autorelease: pending ")
    assert "--json headRefName,headRefOid,isCrossRepository" in listing
    assert "--author" not in listing
    assert query.startswith(f"api repos/{REPO}/actions/runs?event=pull_request&head_sha={SHA}&")
    assert post == POST


def test_multiple_release_heads(tmp_path):
    """Two release branches can point to the same commit, with different waiting runs."""
    other = "release-please--branches--maintenance/1.0"
    heads = f"{HEAD}\n{other} {SHA} false"
    runs = f"{WAITING}\n21 action_required {other} {REPO}"
    done, calls = release(tmp_path, heads=heads, runs=runs)
    assert done.returncode == 0, done.stderr
    assert [call for call in calls if "POST" in call] == [POST, POST.replace("/17/", "/21/")]


@pytest.mark.parametrize("count", [29, 30, 31])
def test_release_pr_limit(tmp_path, count):
    """Count all listed rows, approve the last in scope and skip any overflow."""
    rows = [HEAD.replace(BRANCH, "main")] * (min(count, 30) - 1) + [HEAD]
    if count > 30:
        rows.append(HEAD.replace(SHA, "invalid"))
    done, calls = release(tmp_path, heads="\n".join(rows))
    assert done.returncode == 0, done.stderr
    assert "--limit 30 " in calls[0] and calls[-1] == POST
    warnings = [line for line in done.stderr.splitlines() if line.startswith("::warning")]
    if count < 30:
        assert not warnings
    else:
        (warning,) = warnings
        assert warning.startswith("::warning title=release-pr-ci limit::") and "30" in warning


@pytest.mark.parametrize(
    "run",
    [
        WAITING.replace("action_required", "success"),
        WAITING.replace("action_required", "none"),
        WAITING.replace(BRANCH, "release-please--other"),
        WAITING.replace(REPO, "fork/project"),
    ],
    ids=["completed", "pending", "other-branch", "other-repo"],
)
def test_skip_unrelated_run(tmp_path, run):
    """Matching the SHA alone never permits approval."""
    done, calls = release(tmp_path, runs=run)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2
    assert not any("POST" in call for call in calls)


@pytest.mark.parametrize("head", [HEAD.replace("false", "true"), HEAD.replace(BRANCH, "main"), ""])
def test_no_eligible_pr(tmp_path, head):
    """Forks, other branches and an empty result need no further request."""
    done, calls = release(tmp_path, heads=head)
    assert done.returncode == 0, done.stderr
    assert "No open release pull request" in done.stdout
    assert len(calls) == 1


def test_expected_pr_missing(tmp_path):
    """A reported PR must appear within the poll budget."""
    done, calls = release(tmp_path, heads="", RELEASE_PR_EXPECTED="true")
    assert done.returncode == 1
    assert "after 2 tries" in done.stderr
    assert len(calls) == 2 and calls[0] == calls[1]


def test_transient_list_error(tmp_path):
    """A transient failure can recover without spending another poll."""
    done, calls = release(tmp_path, failure="HTTP 503", RELEASE_PR_CI_TRIES="1")
    assert done.returncode == 0, done.stderr
    assert len(calls) == 4 and calls[0] == calls[1] and calls[-1] == POST


@pytest.mark.parametrize(("error", "count"), [("HTTP 403", 1), ("HTTP 429", 3)])
def test_list_failure(tmp_path, error, count):
    """Only transient errors use all three attempts."""
    (tmp_path / "permanent").touch()
    done, calls = release(tmp_path, failure=error)
    assert done.returncode == 1
    assert error in done.stderr
    assert len(calls) == count


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("RELEASE_PR_CI_TRIES", "0"),
        ("RELEASE_PR_CI_TRIES", "100"),
        ("RELEASE_PR_CI_WAIT", "1000"),
        ("RELEASE_PR_CI_LIST_BACKOFF", "100"),
        ("RELEASE_PR_EXPECTED", "maybe"),
    ],
)
def test_refuse_bad_inputs(tmp_path, key, value):
    """Reject invalid inputs before any request."""
    done, calls = release(tmp_path, **{key: value})
    assert done.returncode == 2
    assert key in done.stderr
    assert not calls


def test_decimal_delays(tmp_path):
    """Leading zeroes in both delays must parse in decimal."""
    done, calls = release(tmp_path, RELEASE_PR_CI_WAIT="08", RELEASE_PR_CI_LIST_BACKOFF="09")
    assert done.returncode == 0 and not done.stderr
    assert calls[-1] == POST


def test_late_run(tmp_path):
    """A late run gets a notice after the final poll."""
    done, calls = release(tmp_path, runs="")
    assert done.returncode == 0, done.stderr
    assert "::notice" in done.stdout and SHA in done.stdout
    assert len(calls) == 3 and calls[1] == calls[2]


def test_invalid_head(tmp_path):
    """Refuse a non-hex head before querying runs."""
    done, calls = release(tmp_path, heads=HEAD.replace(SHA, "z" * 40))
    assert done.returncode == 1
    assert "unexpected head" in done.stderr and len(calls) == 1


def test_invalid_run(tmp_path):
    """Reject a malformed run ID before constructing an approval URL."""
    done, calls = release(tmp_path, runs=WAITING.replace("17", "bad"))
    assert done.returncode == 1
    assert "unexpected run" in done.stderr and len(calls) == 2


def test_action_contract():
    """Pass all inputs through the environment and expose no outputs."""
    action = ciwf.load(ACTION / "action.yml")
    assert {key: spec["default"] for key, spec in action["inputs"].items()} == {
        "repository": "${{ github.repository }}",
        "token": "${{ github.token }}",
        "expected": "false",
        "tries": "18",
        "wait": "10",
        "list-backoff": "2",
    }
    assert not action.get("outputs")
    assert action["runs"]["using"] == "composite"
    (step,) = action["runs"]["steps"]
    assert step["shell"] == "bash"
    assert step["env"] == {
        "REPOSITORY": "${{ inputs.repository }}",
        "GH_TOKEN": "${{ inputs.token }}",
        "RELEASE_PR_EXPECTED": "${{ inputs.expected }}",
        "RELEASE_PR_CI_TRIES": "${{ inputs.tries }}",
        "RELEASE_PR_CI_WAIT": "${{ inputs.wait }}",
        "RELEASE_PR_CI_LIST_BACKOFF": "${{ inputs.list-backoff }}",
    }
    assert "${{" not in step["run"]
    assert '"$GITHUB_ACTION_PATH/release-pr-ci.sh" "$REPOSITORY"' in step["run"]
