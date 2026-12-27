# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the shipped composite step with a local GitHub CLI stub."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import ROOT, STUB_GH_TOKEN

SHA = "a" * 40


@pytest.mark.parametrize(
    ("branch", "ref", "reply", "expected"),
    [
        ("release/docs", "heads/release/docs", SHA, "current=true"),
        ("main", "heads/main", "b" * 40, "current=false"),
        ("main", "tags/main", SHA, "current=false"),
        ("main", "heads/fork", SHA, "current=false"),
        ("main", "heads/Main", SHA, "current=false"),
        ("main", "heads/main", "offline", ""),
        ("main", "heads/main", SHA[:-1], ""),
        ("main", "heads/main", SHA.upper(), ""),
        ("main", "heads/main", "", ""),
        ("", "heads/main", SHA, ""),
    ],
)
def test_default_head(tmp_path: Path, branch: str, ref: str, reply: str, expected: str) -> None:
    """Only a live match authorizes deployment. Errors never emit an output."""
    action = yaml.safe_load((ROOT / "actions/default-head/action.yml").read_text())
    (step,) = action["runs"]["steps"]
    assert action["outputs"]["current"]["value"] == "${{ steps.head.outputs.current }}"
    assert step["id"] == "head" and step["shell"] == "bash"
    assert step["env"]["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
    gh = tmp_path / "gh"
    gh.write_text(
        '#!/bin/sh\necho "$@" > request\n[ "$REPLY" != offline ] || exit 1\necho "$REPLY"\n'
    )
    gh.chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        # A caller can export Bash options. Ref comparisons must still be exact.
        "BASHOPTS": "nocasematch",
        "GITHUB_REPOSITORY": "owner/project",
        "GITHUB_REF": f"refs/{ref}",
        "GITHUB_SHA": SHA,
        "DEFAULT_BRANCH": branch,
        "GITHUB_OUTPUT": str(output),
        "REPLY": reply,
        "GH_TOKEN": STUB_GH_TOKEN,
    }
    run = subprocess.run(["bash", "-c", step["run"]], cwd=tmp_path, env=env, timeout=5, check=False)
    assert (run.returncode == 0) == bool(expected)
    assert output.read_text().splitlines() == ([expected] if expected else [])
    request = tmp_path / "request"
    if branch and ref == f"heads/{branch}":
        assert request.read_text().strip() == (
            f"api repos/owner/project/git/ref/heads/{branch} --jq .object.sha"
        )
    else:
        assert not request.exists()
