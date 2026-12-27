# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the shared mutation steps against a real Git diff and a synthetic Cargo process."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import ROOT
from test_commit_messages import ALONE, commit_file, git

ACTION = ROOT / "actions/rust-mutation/action.yml"
CARGO = r"""#!/usr/bin/env python3
import os
import sys
from pathlib import Path
if sys.argv[1:] == ["mutants", "--version"]:
    raise SystemExit(0)
root = Path(sys.argv[-1])
patch = root / "pr.diff"
assert sys.argv[1:] == ["mutants", "--in-diff", str(patch), "--timeout", "300", "--all-features",
                       "--cargo-arg=--locked", "-o", str(root)]
assert "src/lib.rs" in patch.read_text() and "notes.md" not in patch.read_text()
out = root / "mutants.out"
out.mkdir()
mode = os.environ["MUTATION_OUTCOME"]
for kind in ("caught", "missed", "timeout", "unviable"):
    (out / (kind + ".txt")).write_text("one mutant\n" if kind == mode else "")
raise SystemExit(2 if mode == "missed" else 0)
"""


def run_steps(repo, env):
    """Run each Bash step with its own GitHub output and summary context."""
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))["runs"]
    assert action["using"] == "composite"
    mutate, summary = action["steps"]
    assert mutate["env"] == {
        "BASE_SHA": "${{ inputs.base-sha }}",
        "HEAD_SHA": "${{ inputs.head-sha }}",
    }
    assert summary["if"] == "always()"
    statuses = []
    for step in (mutate, summary):
        assert step["shell"] == "bash"
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        statuses.append(done.returncode)
        if step is mutate and "env" in summary:
            assert summary["env"] == {"WORKSPACE": "${{ steps.mutate.outputs.workspace }}"}
            assert mutate["id"] == "mutate"
            outputs = Path(env["GITHUB_OUTPUT"]).read_text().splitlines()
            env["WORKSPACE"] = dict(line.split("=", 1) for line in outputs).get("workspace", "")
    return statuses


@pytest.mark.parametrize("mode", ["docs", "caught", "missed", "bad-ref"])
def test_rust_mutation_reports_changed_lines_and_preserves_failures(tmp_path, mode):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet", "--initial-branch=main", env=ALONE)
    (repo / "src").mkdir()
    base = commit_file(repo, "src/lib.rs", "pub const N: u8 = 1;\n", "base")
    head = commit_file(repo, "notes.md", "changed\n", "docs")
    if mode != "docs":
        head = commit_file(repo, "src/lib.rs", "pub const N: u8 = 2;\n", "rust")
    cargo = tmp_path / "cargo"
    cargo.write_text(CARGO, encoding="utf-8")
    cargo.chmod(0o700)
    report = tmp_path / "summary.txt"
    env = dict(
        os.environ,
        PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        BASE_SHA="--output=spurious-diff" if mode == "bad-ref" else base,
        HEAD_SHA=head,
        RUNNER_TEMP=str(tmp_path),
        GITHUB_STEP_SUMMARY=str(report),
        GITHUB_OUTPUT=str(tmp_path / "output"),
        MUTATION_OUTCOME=mode,
    )
    if mode in {"docs", "bad-ref"}:
        # A previous invocation in the same runner temp directory left missed mutants.
        previous_head = commit_file(repo, "src/lib.rs", "pub const N: u8 = 3;\n", "previous")
        previous_env = dict(
            env,
            BASE_SHA=base,
            HEAD_SHA=previous_head,
            MUTATION_OUTCOME="missed",
            GITHUB_STEP_SUMMARY=str(tmp_path / "previous-summary"),
            GITHUB_OUTPUT=str(tmp_path / "previous-output"),
        )
        assert run_steps(repo, previous_env) == [2, 0]
        assert "missed: 1" in (tmp_path / "previous-summary").read_text()
    statuses = run_steps(repo, env)
    assert statuses[1] == 0
    if mode == "bad-ref":
        assert statuses[0] != 0 and not report.exists()
        assert not list(repo.glob("spurious-diff*"))
    elif mode == "docs":
        assert statuses[0] == 0 and report.read_text() == "No Rust change; nothing to mutate.\n"
    else:
        text = report.read_text()
        assert statuses[0] == (2 if mode == "missed" else 0)
        assert f"{mode}: 1\n" in text
        assert ("```\none mutant\n```" in text) == (mode == "missed")
