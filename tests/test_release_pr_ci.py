# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the release action with only the local GH_BIN stand-in."""

import os
import re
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
if [[ -f fail-request && "$*" == *"$(<fail-request)"* ]]; then
  cat runs
  exit 1
fi
answer() {
  if [[ -f "first-$1" ]]; then
    cat "first-$1"
    rm "first-$1"
  else
    cat "$1"
  fi
}
case "$1 $2" in
  'pr list')
    if [[ -s failure && ! -f first-heads ]]; then
      cat failure >&2
      if [[ ! -e permanent ]]; then
        : > failure
      fi
      exit 1
    fi
    answer heads ;;
  'api --method')
    [[ "$3" == POST && "$4" == repos/*/actions/runs/*/approve ]] ;;
  'api repos/'*'/actions/runs?'*) answer runs ;;
  *) exit 99 ;;
esac
"""


def release(
    root: Path,
    *,
    repository: str = REPO,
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
        "RELEASE_PR_EXPECTED_BRANCHES": "",
        **settings,
    }
    done = subprocess.run(
        ["bash", str(ACTION / "release-pr-ci.sh"), repository],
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


@pytest.mark.parametrize(
    "syntax",
    [
        "${name,,}",
        "${name^^}",
        "${name,}",
        "${name^}",
        "declare -A",
        "local -A",
        "mapfile",
        "readarray",
        "&>>",
        "|&",
        "${arr[-1]}",
        "declare -n",
        "local -n",
        "${name@Q}",
    ],
)
def test_bash_32_syntax(tmp_path, syntax):
    """Reject newer Bash constructs and detect each one in a temporary script copy."""
    newer_bash = re.compile(
        r"\$\{\w+(?:\[[^\]\n]+\])?[,^@]|\$\{\w+\[\s*-\d+\s*\]"
        r"|\b(?:declare|local)\s+-[a-zA-Z]*[An]|\b(?:mapfile|readarray)\b|&>>|\|&"
    )
    script = ACTION / "release-pr-ci.sh"
    source = script.read_text(encoding="utf-8")
    assert not newer_bash.search(source)
    planted = tmp_path / script.name
    planted.write_text(f"{source}\n{syntax}\n", encoding="utf-8")
    assert newer_bash.search(planted.read_text(encoding="utf-8"))


def test_repository_case_insensitive(tmp_path):
    """Only the repository comparison ignores case, including both owner and name."""
    repository = "EXAMPLE/Project"
    other_branch = BRANCH.replace("main", "Main")
    waiting = WAITING.replace(REPO, "Example/PROJECT")
    runs = (
        f"18 action_required {BRANCH} EXAMPLE/Other\n"
        f"19 action_required {other_branch} {repository}\n{waiting}"
    )
    done, calls = release(tmp_path, repository=repository, runs=runs)
    assert done.returncode == 0, done.stderr
    assert [call for call in calls if "POST" in call] == [POST.replace(REPO, repository)]


def test_multiple_release_heads(tmp_path):
    """Two release branches can point to the same commit, with different waiting runs."""
    other = "release-please--branches--maintenance/1.0"
    heads = f"{HEAD}\n{other} {SHA} false"
    runs = f"{WAITING}\n21 action_required {other} {REPO}"
    done, calls = release(tmp_path, heads=heads, runs=runs)
    assert done.returncode == 0, done.stderr
    assert [call for call in calls if "POST" in call] == [POST, POST.replace("/17/", "/21/")]


def test_continue_after_failed_approval_on_same_head(tmp_path):
    """A failed POST must not strand the next waiting run on the same head."""
    (tmp_path / "fail-request").write_text(POST, encoding="utf-8")
    done, calls = release(tmp_path, runs=f"{WAITING}\n21 action_required {BRANCH} {REPO}")
    assert done.returncode == 1
    assert [call for call in calls if "POST" in call] == [POST, POST.replace("/17/", "/21/")]
    assert "Approved run 21" in done.stdout and "Approved run 17" not in done.stdout
    error = f"Failure on {BRANCH} at {SHA}: could not approve run 17"
    assert f"::error title=release-pr-ci::{error}" in done.stderr


@pytest.mark.parametrize("failure", ["lookup", "approval"])
@pytest.mark.parametrize("missing", ["", BRANCH + "-absent"], ids=["listed", "missing"])
def test_continue_after_head_failure(tmp_path, failure, missing):
    """Exhaust failed lookups or fail one POST, then still approve the next head."""
    other = BRANCH + "-other"
    heads = f"{HEAD}\n{other} {'b' * 40} false"
    runs = f"{WAITING}\n21 action_required {other} {REPO}"
    query = f"head_sha={SHA}&"
    (tmp_path / "fail-request").write_text(query if failure == "lookup" else POST)
    done, calls = release(tmp_path, heads=heads, runs=runs, RELEASE_PR_EXPECTED_BRANCHES=missing)
    assert done.returncode == 1, done.stderr
    assert calls[-1] == POST.replace("/17/", "/21/")
    assert "Approved run 21" in done.stdout and "Approved run 17" not in done.stdout
    assert calls.count(POST) == int(failure == "approval")
    assert sum(query in call for call in calls) == (2 if failure == "lookup" else 1)
    (error,) = [line for line in done.stderr.splitlines() if line.startswith("::error")]
    assert BRANCH in error.split() and SHA in error
    if missing:
        assert done.stderr.endswith(f"missing release branches after 2 tries: {missing}\n")
    assert "::notice" not in done.stdout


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


@pytest.mark.parametrize("conclusion", ["success", "none"])
def test_skip_matching_run(tmp_path, conclusion):
    """A completed or pending run ends the poll without approval."""
    done, calls = release(tmp_path, runs=WAITING.replace("action_required", conclusion))
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2
    assert not any("POST" in call for call in calls)
    assert "::notice" not in done.stdout


@pytest.mark.parametrize(
    "other",
    [WAITING.replace(BRANCH, BRANCH + "-old"), WAITING.replace(REPO, "fork/project")],
    ids=["branch", "repo"],
)
def test_poll_past_unrelated_run(tmp_path, other):
    """An unrelated run on the same SHA must not end the poll."""
    (tmp_path / "first-runs").write_text(other, encoding="utf-8")
    done, calls = release(tmp_path)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 4 and calls[1] == calls[2] and calls[3] == POST
    assert "::notice" not in done.stdout


@pytest.mark.parametrize("count", [99, 100, 101])
def test_run_limit(tmp_path, count):
    """Warn once per head across retries and ignore matches beyond the page."""
    rows = [WAITING.replace(REPO, "fork/project")] * min(count, 100)
    if count > 100:
        rows.append(WAITING)
    done, calls = release(tmp_path, runs="\n".join(rows))
    assert done.returncode == 0 and "::notice" in done.stdout
    assert len(calls) == 3 and calls[1] == calls[2] and "per_page=100" in calls[1]
    assert done.stderr.count("::warning") == int(count >= 100)
    if count >= 100:
        assert BRANCH in done.stderr and SHA in done.stderr and "100" in done.stderr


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


def test_wait_for_named_heads(tmp_path):
    """An older PR on the same commit cannot satisfy the new branch expectation."""
    other = BRANCH + "/old"
    old_head = HEAD.replace(BRANCH, other)
    (tmp_path / "first-heads").write_text(old_head, encoding="utf-8")
    done, calls = release(
        tmp_path,
        heads=f"{old_head}\n{HEAD}",
        runs=f"{WAITING}\n21 success {other} {REPO}",
        RELEASE_PR_EXPECTED="true",
        RELEASE_PR_EXPECTED_BRANCHES=f" {other}\t\n{BRANCH} ",
    )
    assert done.returncode == 0, done.stderr
    assert calls[0] == calls[1] and calls[-1] == POST
    assert calls.count(POST) == 1


def test_named_heads_missing(tmp_path):
    """Only eligible exact matches count, even without the boolean expectation."""
    missing = BRANCH + "-new"
    fork = BRANCH + "-fork"
    done, calls = release(
        tmp_path,
        heads=f"{HEAD}\n{missing}-extra {SHA} false\n{fork} {SHA} true",
        RELEASE_PR_EXPECTED_BRANCHES=f"{BRANCH} {missing} {fork}",
    )
    assert done.returncode == 1 and "after 2 tries" in done.stderr
    assert missing in done.stderr.split() and fork in done.stderr.split()
    assert BRANCH not in done.stderr.split()
    assert calls[0] == calls[1]
    assert [call for call in calls if "POST" in call] == [POST]
    assert f"no pull request run on {missing}-extra " in done.stdout


def test_approve_before_reporting_missing_branch(tmp_path):
    """A missing expected branch must not leave the listed head waiting for approval."""
    missing = BRANCH + "-new"
    done, calls = release(
        tmp_path, RELEASE_PR_EXPECTED="true", RELEASE_PR_EXPECTED_BRANCHES=f"{BRANCH} {missing}"
    )
    assert done.returncode == 1
    assert done.stderr.strip() == f"error: missing release branches after 2 tries: {missing}"
    assert calls[0] == calls[1] and calls[-1] == POST


def test_approve_last_good_heads_after_listing_failure(tmp_path):
    """Stop discovery after exhausted retries, process known heads and report missing names."""
    missing = BRANCH + "-new"
    (tmp_path / "first-heads").write_text(HEAD, encoding="utf-8")
    (tmp_path / "permanent").touch()
    done, calls = release(
        tmp_path,
        failure="HTTP 503",
        RELEASE_PR_CI_TRIES="3",
        RELEASE_PR_EXPECTED_BRANCHES=f"{BRANCH} {missing}",
    )
    assert done.returncode == 1
    assert len(calls) == 6 and calls[:4] == [calls[0]] * 4
    assert calls[4].startswith(f"api repos/{REPO}/actions/runs?event=pull_request&head_sha={SHA}&")
    assert calls[5] == POST
    assert "Approved run 17" in done.stdout
    error = "Could not list open release pull requests on try 2"
    assert f"::error title=release-pr-ci::{error}" in done.stderr
    assert done.stderr.endswith(f"missing release branches after 2 tries: {missing}\n")


def test_full_pr_pages_warn_once(tmp_path):
    """A full page on each attempt warrants just one PR warning."""
    heads = "\n".join([HEAD.replace(BRANCH, "main")] * 30)
    done, calls = release(tmp_path, heads=heads, RELEASE_PR_EXPECTED="true")
    assert done.returncode == 1 and len(calls) == 2
    assert done.stderr.count("::warning") == 1


def test_named_heads_limit(tmp_path):
    """Exactly 30 expected names fit in a single list response."""
    names = [f"{BRANCH}-{index}" for index in range(30)]
    done, calls = release(tmp_path, heads="", RELEASE_PR_EXPECTED_BRANCHES=" ".join(names))
    assert done.returncode == 1 and len(calls) == 2
    assert all(name in done.stderr.split() for name in names)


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
        ("RELEASE_PR_EXPECTED_BRANCHES", f"{BRANCH}\nmain"),
        ("RELEASE_PR_EXPECTED_BRANCHES", "release-please--*"),
        ("RELEASE_PR_EXPECTED_BRANCHES", " ".join([BRANCH] * 31)),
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


@pytest.mark.parametrize("runs", ["", WAITING.replace(BRANCH, BRANCH + "-old")])
def test_late_run(tmp_path, runs):
    """A late run gets a notice after the final poll."""
    done, calls = release(tmp_path, runs=runs)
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
    defaults = {key: spec["default"] for key, spec in action["inputs"].items()}
    assert defaults.pop("token") == "${{ github.token }}"
    assert defaults == {
        "repository": "${{ github.repository }}",
        "expected": "false",
        "expected-branches": "",
        "tries": "18",
        "wait": "10",
        "list-backoff": "2",
    }
    assert not action.get("outputs")
    assert action["runs"]["using"] == "composite"
    (step,) = action["runs"]["steps"]
    assert step["shell"] == "bash"
    bindings = step["env"].copy()
    assert bindings.pop("GH_TOKEN") == "${{ inputs.token }}"
    assert bindings == {
        "REPOSITORY": "${{ inputs.repository }}",
        "RELEASE_PR_EXPECTED": "${{ inputs.expected }}",
        "RELEASE_PR_EXPECTED_BRANCHES": "${{ inputs.expected-branches }}",
        "RELEASE_PR_CI_TRIES": "${{ inputs.tries }}",
        "RELEASE_PR_CI_WAIT": "${{ inputs.wait }}",
        "RELEASE_PR_CI_LIST_BACKOFF": "${{ inputs.list-backoff }}",
    }
    assert "${{" not in step["run"]
    assert '"$GITHUB_ACTION_PATH/release-pr-ci.sh" "$REPOSITORY"' in step["run"]
