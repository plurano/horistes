# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Interface lock: the lock must describe the tree, and a break needs a higher version.

A break needs a higher interface_major; while that is 0, a higher interface_minor.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from conftest import ACTION, REUSABLE

WORKFLOW = ".github/workflows/licence.yml"
ACTION_FILE = "actions/draft-stop/action.yml"


@pytest.fixture
def released(tree):
    """A tree whose lock is committed, as a release would leave it."""
    tree.write({WORKFLOW: REUSABLE, ACTION_FILE: ACTION})
    assert tree.tool("interface.py", "snapshot").returncode == 0
    tree.git("init", "-q", "-b", "main")
    tree.git("add", "-A")
    tree.git("commit", "-q", "-m", "release")
    return tree


def set_version(tree, major, minor):
    """Write the version fields of the lock in the tree."""
    path = tree.root / "interface.lock.json"
    lock = json.loads(path.read_text(encoding="utf-8"))
    lock["interface_major"], lock["interface_minor"] = major, minor
    path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def change(tree, path, old, new):
    text = (tree.root / path).read_text(encoding="utf-8")
    assert old in text, f"fixture no longer holds {old!r}"
    tree.write({path: text.replace(old, new)})
    assert tree.tool("interface.py", "snapshot").returncode == 0


def test_lock_records_what_a_caller_depends_on(released):
    lock = json.loads((released.root / "interface.lock.json").read_text(encoding="utf-8"))
    workflow = lock["workflows"][WORKFLOW]
    assert workflow["inputs"]["publish"] == {"type": "boolean", "required": False, "default": False}
    assert workflow["secrets"] == {"token": {"required": False}}
    assert workflow["outputs"] == ["verdict"]
    assert workflow["jobs"] == {"check": "Licence check"}
    assert workflow["write_scopes"] == []
    assert lock["actions"][ACTION_FILE]["outputs"] == ["stopped"]
    assert (lock["interface_major"], lock["interface_minor"]) == (0, 0)


def test_unchanged_tree_passes(released):
    """HEAD as the base keeps the original verdict without a redundant commit ID."""
    done = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert done.returncode == 0, done.stderr
    assert "1 reusable workflows, 1 actions" in done.stdout
    assert "against HEAD, interface" in done.stdout


EXTRA_INPUT = "      queue-aware:\n        type: boolean\n"


def advance_main(tree):
    """Add an input, a job and a workflow that the topic branch has never seen."""
    workflow = REUSABLE.replace("    secrets:\n", EXTRA_INPUT + "    secrets:\n")
    workflow += "  extra:\n    runs-on: ubuntu-24.04\n    steps: [{run: 'true'}]\n"
    tree.write({WORKFLOW: workflow, ".github/workflows/extra.yml": REUSABLE})
    assert tree.tool("interface.py", "snapshot").returncode == 0
    tree.git("add", "-A")
    tree.git("commit", "-q", "-m", "extend the interface")


@pytest.fixture
def behind(released):
    """Diverge without changing the topic's interface."""
    released.git("branch", "topic")
    advance_main(released)
    released.git("switch", "topic")
    released.git("commit", "--allow-empty", "-m", "topic")
    return released


def test_behind_ignores_additions_on_main(behind):
    """Only the interface at the fork is owed to callers on this branch."""
    fork = behind.git("rev-parse", "HEAD^")
    done = behind.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 0, done.stderr
    assert f"0 break(s) against main (merge base {fork[:12]})" in done.stdout


def remove_branch_input(tree):
    """Commit a break so reading the topic tip instead of the fork would miss it."""
    change(tree, WORKFLOW, "      path:\n", "      directory:\n")
    tree.git("commit", "-q", "-am", "rename path to directory")


def test_behind_still_rejects_removed_input(behind):
    """A real break must survive filtering out all three additions on main."""
    fork = behind.git("rev-parse", "HEAD^")
    remove_branch_input(behind)
    done = behind.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 1, done.stdout
    assert "input path removed" in done.stderr
    assert f"FAIL: 1 break(s) against main (merge base {fork[:12]})" in done.stderr


def test_behind_minor_declares_removed_input(behind):
    """A minor bump at major zero declares only the topic's own break."""
    set_version(behind, 0, 1)
    remove_branch_input(behind)
    done = behind.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 0, done.stderr
    assert "1 break(s) against main " in done.stdout


def test_stale_lock_names_the_merge_base(behind):
    """A stale record must still identify the comparison that failed."""
    fork = behind.git("rev-parse", "HEAD^")
    behind.write({WORKFLOW: REUSABLE.replace("      path:", "      directory:")})
    done = behind.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 1, done.stdout
    assert "does not describe the tree" in done.stderr
    assert f"against main (merge base {fork[:12]})" in done.stderr


def test_merged_main_input_is_protected(behind):
    """Once main is merged, its new input belongs to the branch's interface."""
    behind.git("merge", "-m", "merge main", "main")
    change(behind, WORKFLOW, EXTRA_INPUT, "")
    behind.git("commit", "-q", "-am", "remove queue-aware")
    done = behind.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 1, done.stdout
    assert "input queue-aware removed" in done.stderr
    assert "FAIL: 1 break(s) against main with" in done.stderr


def test_unrelated_history_is_an_input_error(released):
    """Identical trees with independent roots have no usable comparison point."""
    other = released.git("commit-tree", "HEAD^{tree}", "-m", "unrelated")
    released.git("branch", "other", other)
    done = released.tool("interface.py", "check", "--base-ref", "other")
    assert done.returncode == 3, done.stdout
    assert "HEAD" in done.stderr and "other" in done.stderr


@pytest.mark.parametrize(
    ("command", "status"),
    [("merge-base", 0), ("merge-base", 128), ("ls-tree", 128)],
    ids=["empty-success", "failed-with-output", "failed-lock-lookup"],
)
def test_unusable_git_result_is_an_input_error(released, monkeypatch, capsys, command, status):
    """Neither empty ancestry nor a failed Git command can establish a safe baseline."""
    import interface

    run = subprocess.run
    tip = released.git("rev-parse", "main")

    def planted(args, **kwargs):
        """Return a plausible commit even on a failed merge-base invocation."""
        if command in args:
            output = tip if command == "merge-base" and status else ""
            return subprocess.CompletedProcess(["git"], status, output, "planted error")
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", planted)
    argv = ["interface.py", "check", "--root", str(released.root), "--base-ref", "main"]
    monkeypatch.setattr(sys, "argv", argv)
    assert interface.main() == 3
    error = capsys.readouterr().err
    assert "HEAD" in error and "main" in error


def test_two_merge_bases_use_main_tip(released):
    """Neither common ancestor has the input added after reciprocal merges."""
    released.git("switch", "-c", "topic")
    released.git("commit", "--allow-empty", "-m", "left")
    left = released.git("rev-parse", "HEAD")
    released.git("switch", "main")
    released.git("commit", "--allow-empty", "-m", "right")
    right = released.git("rev-parse", "HEAD")
    released.git("merge", "-m", "right merges left", left)
    advance_main(released)
    released.git("switch", "topic")
    released.git("merge", "-m", "left merges right", right)
    assert set(released.git("merge-base", "--all", "HEAD", "main").splitlines()) == {left, right}
    done = released.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 1, done.stdout
    assert "input queue-aware removed" in done.stderr
    assert "multiple merge bases" in done.stdout and "tip of main" in done.stdout


def test_stale_lock_fails(released):
    text = (released.root / WORKFLOW).read_text(encoding="utf-8")
    released.write({WORKFLOW: text.replace("      path:\n", "      directory:\n")})
    done = released.tool("interface.py", "check")
    assert done.returncode == 1
    assert "does not describe the tree" in done.stderr


BREAKS = [
    (WORKFLOW, "      path:\n", "      directory:\n", "input path removed"),
    (WORKFLOW, "        type: boolean\n", "        type: string\n", "input publish changed type"),
    (
        WORKFLOW,
        "        type: string\n        required: false\n",
        "        type: string\n        required: true\n",
        "input path became required",
    ),
    (
        WORKFLOW,
        "        required: false\n    outputs:",
        "        required: true\n    outputs:",
        "secret token became required",
    ),
    (
        WORKFLOW,
        "    name: Licence check\n    runs-on",
        "    name: REUSE\n    runs-on",
        "check name of job check changed",
    ),
    (WORKFLOW, "  contents: read\njobs:", "  contents: write\njobs:", "new write scope contents"),
    (WORKFLOW, "permissions:\n  contents: read\njobs:", "jobs:", "new write scope <unset>"),
    (
        WORKFLOW,
        "      verdict:\n        description: pass or fail",
        "      result:\n        description: pass or fail",
        "output verdict removed",
    ),
    (ACTION_FILE, "  message:\n", "  text:\n", "input message removed"),
    (ACTION_FILE, "  stopped:\n", "  halted:\n", "output stopped removed"),
]


@pytest.mark.parametrize(("path", "old", "new", "message"), BREAKS, ids=[b[3] for b in BREAKS])
@pytest.mark.parametrize("raised", [(1, 0), (0, 1)], ids=["major", "minor-at-0"])
def test_undeclared_break_fails_and_a_raised_version_declares_it(
    released, path, old, new, message, raised
):
    change(released, path, old, new)
    refused = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert refused.returncode == 1, refused.stdout
    assert message in refused.stderr
    assert "with the interface still at 0.0; raise interface_minor" in refused.stderr
    set_version(released, *raised)
    declared = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert declared.returncode == 0, declared.stderr


def finished(tree):
    """A released tree whose committed lock stands at interface 1.0."""
    set_version(tree, 1, 0)
    tree.git("commit", "-q", "-am", "1.0")
    return tree


@pytest.mark.parametrize(
    ("raised", "code"), [((1, 1), 1), ((1, 9), 1), ((2, 0), 0)], ids=["minor", "minors", "major"]
)
def test_from_major_1_only_a_higher_major_declares_a_break(released, raised, code):
    finished(released)
    change(released, WORKFLOW, "      path:\n", "      directory:\n")
    set_version(released, *raised)
    done = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert done.returncode == code, done.stdout + done.stderr
    if code:
        assert "raise interface_major" in done.stderr


def test_lower_major_with_a_higher_minor_does_not_declare_a_break(released):
    finished(released)
    change(released, WORKFLOW, "      path:\n", "      directory:\n")
    set_version(released, 0, 5)
    done = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert done.returncode == 1, done.stdout


def test_minor_that_is_no_integer_is_an_error(released):
    set_version(released, 0, "1")
    done = released.tool("interface.py", "check")
    assert done.returncode == 3
    assert "interface_minor is not an integer" in done.stderr


def test_snapshot_keeps_the_version(released):
    set_version(released, 0, 3)
    assert released.tool("interface.py", "snapshot").returncode == 0
    lock = json.loads((released.root / "interface.lock.json").read_text(encoding="utf-8"))
    assert (lock["interface_major"], lock["interface_minor"]) == (0, 3)


def test_removed_workflow_is_a_break(released):
    (released.root / WORKFLOW).unlink()
    assert released.tool("interface.py", "snapshot").returncode == 0
    done = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert done.returncode == 1
    assert f"{WORKFLOW}: removed" in done.stderr


def test_additions_are_compatible(released):
    change(
        released,
        WORKFLOW,
        "    secrets:\n",
        "      extra:\n        type: string\n        required: false\n    secrets:\n",
    )
    change(released, WORKFLOW, "        default: .\n", "        default: src\n")
    done = released.tool("interface.py", "check", "--base-ref", "HEAD")
    assert done.returncode == 0, done.stderr


def test_unknown_base_ref_is_an_error_not_a_pass(released):
    done = released.tool("interface.py", "check", "--base-ref", "no-such-ref")
    assert done.returncode == 3
    assert "is not a commit here" in done.stderr


def test_null_base_of_a_new_branch_counts_every_entry_as_new(released):
    done = released.tool("interface.py", "check", "--base-ref", "0" * 40)
    assert done.returncode == 0, done.stderr
    assert "is the null commit" in done.stdout


def test_null_base_with_a_stale_lock_still_fails(released):
    text = (released.root / WORKFLOW).read_text(encoding="utf-8")
    released.write({WORKFLOW: text.replace("      path:\n", "      directory:\n")})
    done = released.tool("interface.py", "check", "--base-ref", "0" * 40)
    assert done.returncode == 1
    assert "does not describe the tree" in done.stderr


def test_base_one_digit_short_of_null_is_an_error(released):
    done = released.tool("interface.py", "check", "--base-ref", "0" * 39)
    assert done.returncode == 3
    assert "is not a commit here" in done.stderr


def test_base_without_lock_counts_every_entry_as_new(tree):
    """A lock added later on main does not change the empty interface at the fork."""
    tree.write({"README.md": "start\n"})
    tree.git("init", "-q", "-b", "main")
    tree.git("add", "-A")
    tree.git("commit", "-q", "-m", "start")
    tree.write({WORKFLOW: REUSABLE})
    assert tree.tool("interface.py", "snapshot").returncode == 0
    done = tree.tool("interface.py", "check", "--base-ref", "HEAD")
    assert done.returncode == 0, done.stderr
    assert "holds no interface.lock.json" in done.stdout
    tree.git("branch", "topic")
    advance_main(tree)
    tree.git("switch", "topic")
    tree.write({WORKFLOW: REUSABLE})
    assert tree.tool("interface.py", "snapshot").returncode == 0
    done = tree.tool("interface.py", "check", "--base-ref", "main")
    assert done.returncode == 0, done.stderr
    assert "holds no interface.lock.json" in done.stdout


def test_missing_lock_is_an_error(tree):
    tree.write({WORKFLOW: REUSABLE})
    assert tree.tool("interface.py", "check").returncode == 3


def check_readme_interfaces(root, text):
    import ciwf

    workflows = sorted((root / ".github/workflows").glob("*.yml"))
    assert len(workflows) <= 256
    for path in workflows[:256]:
        call = ciwf.load(path).get("on", {}).get("workflow_call")
        if call is None:
            continue
        relative = path.relative_to(root).as_posix()
        rows = [line for line in text.splitlines() if line.startswith(f"| `{relative}` |")]
        assert len(rows) == 1, relative
        names = {*call.get("inputs", {}), *call.get("secrets", {})}
        missing = sorted(name for name in names if f"`{name}`" not in rows[0])
        assert not missing, f"{relative}: missing {', '.join(missing)}"


def test_readme_names_every_reusable_input_and_secret():
    from conftest import ROOT

    check_readme_interfaces(ROOT, (ROOT / "README.md").read_text())


def test_planted_readme_input_omission_names_the_input():
    from conftest import ROOT

    text = (ROOT / "README.md").read_text()
    text = text.replace("`train_run_id`", "train run id")
    with pytest.raises(AssertionError, match="train_run_id"):
        check_readme_interfaces(ROOT, text)
