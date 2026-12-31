# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the shipped composite step with a local GitHub CLI stub."""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from conftest import ROOT, STUB_GH_TOKEN

SHA = "a" * 40


def write_runner(tmp_path: Path) -> None:
    """Put the GitHub CLI stub and a missing GNU timeout first on PATH."""
    gh = tmp_path / "gh"
    gh.write_text(
        """#!/bin/sh
echo "$@" >> requests
case "$2" in
    repos/owner/project)
        if [ "$LIVE_REPOSITORY" = offline ]; then
            echo main
            exit 1
        fi
        printf '%s' "$LIVE_REPOSITORY" | jq -r "$4" ;;
    repos/owner/project/git/ref/heads/*)
        [ "$REPLY" != offline ] || exit 1
        echo "$REPLY" ;;
    *) exit 2 ;;
esac
"""
    )
    gh.chmod(0o755)
    # A runner without GNU timeout, such as macOS, answers 127.
    no_timeout = tmp_path / "timeout"
    no_timeout.write_text("#!/bin/sh\nexit 127\n")
    no_timeout.chmod(0o755)


@pytest.mark.parametrize(
    ("branch", "ref", "reply", "expected"),
    [
        ("release/docs", "heads/release/docs", SHA, "current=true"),
        ("release#docs", "heads/release#docs", SHA, "current=true"),
        ("release#docs", "heads/release#docs", "b" * 40, "current=false"),
        ("50%&später", "heads/50%&später", SHA, "current=true"),
        ("main", "heads/main", "b" * 40, "current=false"),
        ("main", "tags/main", SHA, "current=false"),
        ("main", "heads/fork", SHA, "current=false"),
        ("main", "heads/Main", SHA, "current=false"),
        pytest.param("develop", "heads/main", SHA, "current=false", id="default-branch-changed"),
        ("main", "heads/main", "offline", ""),
        ("main", "heads/main", SHA[:-1], ""),
        ("main", "heads/main", SHA.upper(), ""),
        ("main", "heads/main", "", ""),
        ("offline", "heads/main", SHA, ""),
        ("", "heads/main", SHA, ""),
        ("null", "heads/null", SHA, "current=true"),
        ("null", "heads/main", SHA, "current=false"),
        pytest.param(None, "heads/null", SHA, "", id="json-null"),
        pytest.param(7, "heads/7", SHA, "", id="json-number"),
    ],
)
def test_default_head(
    tmp_path: Path, branch: str | int | None, ref: str, reply: str, expected: str
) -> None:
    """Only a live match authorizes deployment. Errors never emit an output."""
    action = yaml.safe_load((ROOT / "actions/default-head/action.yml").read_text())
    (step,) = action["runs"]["steps"]
    assert action["outputs"]["current"]["value"] == "${{ steps.head.outputs.current }}"
    assert step["id"] == "head" and step["shell"] == "bash"
    write_runner(tmp_path)
    (tmp_path / "step.sh").write_text(step["run"])
    output = tmp_path / "output"
    output.touch()
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        # A caller can export Bash options. Ref comparisons must still be exact.
        "BASHOPTS": "nocasematch",
        "GITHUB_REPOSITORY": "owner/project",
        "GITHUB_REF": f"refs/{ref}",
        "GITHUB_SHA": SHA,
        # The event names main even when the live default has changed.
        "DEFAULT_BRANCH": "main",
        "LIVE_REPOSITORY": (
            branch if branch == "offline" else json.dumps({"default_branch": branch})
        ),
        "GITHUB_ACTION_PATH": str(ROOT / "actions/default-head"),
        "GITHUB_OUTPUT": str(output),
        "REPLY": reply,
        "GH_TOKEN": STUB_GH_TOKEN,
    }
    run = subprocess.run(
        ["bash", "step.sh"],
        cwd=tmp_path,
        env=env,
        timeout=5,
        check=False,
        capture_output=True,
        text=True,
    )
    assert (run.returncode == 0) == bool(expected)
    assert output.read_text().splitlines() == ([expected] if expected else [])
    requests = ["api repos/owner/project --jq .default_branch | strings"]
    if not isinstance(branch, str) or branch in {"offline", ""}:
        assert "::error::" in run.stdout
    elif ref == f"heads/{branch}":
        path = quote(branch, safe="")
        requests.append(f"api repos/owner/project/git/ref/heads/{path} --jq .object.sha")
    assert (tmp_path / "requests").read_text().splitlines() == requests
    assert "DEFAULT_BRANCH" not in step["env"]
