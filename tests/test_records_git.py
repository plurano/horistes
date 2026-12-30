# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Bounded Git output, surviving record patches and conversion attributes."""

from __future__ import annotations

import re
import sys
import time

import pytest
import records
import records_diff
from records_cases import NEW, NEW_RECORD, NO_POINTER, OLD, OLD_RECORD, base_repo


@pytest.mark.parametrize("extra", [0, 64], ids=["at-budget", "over-budget"])
def test_planted_git_output_byte_budget_reaps_child(tmp_path, monkeypatch, extra):
    processes = []
    popen = records_diff.subprocess.Popen
    size = 128 + extra

    def writer(command, **kwargs):
        if command[:3] == ["git", "-C", str(tmp_path)]:
            script = (
                f"import sys,time; sys.stdout.buffer.write(b'x' * {size}); "
                f"sys.stdout.buffer.flush(); time.sleep({5 if extra else 0})"
            )
            process = popen([sys.executable, "-B", "-c", script], **kwargs)
            processes.append(process)
            return process
        return popen(command, **kwargs)

    monkeypatch.setattr(records_diff, "MAX_GIT_BYTES", 128, raising=False)
    monkeypatch.setattr(records_diff, "GIT_CHUNK_BYTES", 64, raising=False)
    monkeypatch.setattr(records_diff.subprocess, "Popen", writer)
    if extra:
        with pytest.raises(records.ciwf.ReadError, match="git diff.*byte budget 128"):
            records_diff.git(tmp_path, "diff")
    else:
        assert records_diff.git(tmp_path, "diff") == "x" * size
    assert processes and all(process.returncode is not None for process in processes)
    if extra:
        assert all(process.returncode != 0 for process in processes)


def _wait_for_marker(process, marker):
    """Hold the child back until it closed its outputs, so the deadline starts after that."""
    for _ in range(400):
        if marker.exists():
            return
        time.sleep(0.05)
    process.kill()
    process.wait(timeout=10)
    pytest.fail(f"child never closed its outputs: {marker} missing after 20 s")


@pytest.mark.parametrize("close_stdout", [False, True], ids=["open-output", "closed-output"])
def test_planted_git_deadline_kills_and_reaps_child(tmp_path, monkeypatch, close_stdout):
    processes = []
    popen = records_diff.subprocess.Popen
    marker = tmp_path / "outputs-closed"
    body = (
        f"import os,time; os.close(1); os.close(2); open({str(marker)!r}, 'w').close(); "
        "time.sleep(5)"
        if close_stdout
        else "import time; time.sleep(5)"
    )

    def slow(command, **kwargs):
        if command[:3] == ["git", "-C", str(tmp_path)]:
            process = popen([sys.executable, "-B", "-c", body], **kwargs)
            processes.append(process)
            if close_stdout:
                _wait_for_marker(process, marker)
            return process
        return popen(command, **kwargs)

    monkeypatch.setattr(records_diff.subprocess, "Popen", slow)
    monkeypatch.setattr(records_diff, "DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(records_diff, "MAX_GIT_BYTES", 128, raising=False)
    with pytest.raises(
        records.ciwf.ReadError, match=r"^git diff: deadline 0\.1s exceeded \(byte budget 128\)$"
    ) as raised:
        records_diff.git(tmp_path, "diff")
    if not close_stdout:
        # Closed outputs leave two waits that may use up the budget; only this case has one.
        assert raised.value.__cause__ is None
    assert processes and all(process.returncode is not None for process in processes)


@pytest.mark.parametrize("extra", [0, 64], ids=["at-budget", "over-budget"])
def test_planted_git_stderr_budget_holds_while_child_runs(tmp_path, monkeypatch, extra):
    """A child that keeps writing stderr without exiting stops at the budget, not the deadline."""
    processes = []
    popen = records_diff.subprocess.Popen
    size = 128 + extra
    body = (
        f"import sys,time; sys.stderr.buffer.write(b'e' * {size}); sys.stderr.buffer.flush(); "
        f"time.sleep(30 if {extra} else 0); sys.exit(1)"
    )

    def writer(command, **kwargs):
        if command[:3] == ["git", "-C", str(tmp_path)]:
            process = popen([sys.executable, "-B", "-c", body], **kwargs)
            processes.append(process)
            return process
        return popen(command, **kwargs)

    monkeypatch.setattr(records_diff, "MAX_GIT_BYTES", 128, raising=False)
    monkeypatch.setattr(records_diff, "GIT_CHUNK_BYTES", 64, raising=False)
    monkeypatch.setattr(records_diff, "DEADLINE_SECONDS", 20)
    monkeypatch.setattr(records_diff.subprocess, "Popen", writer)
    started = records_diff.time.monotonic()
    if extra:
        budget = r"^git diff: stderr byte budget 128 exceeded$"
        with pytest.raises(records.ciwf.ReadError, match=budget):
            records_diff.git(tmp_path, "diff")
        assert records_diff.time.monotonic() - started < 10
    else:
        with pytest.raises(records.ciwf.ReadError, match=r"^git diff: e{128}$"):
            records_diff.git(tmp_path, "diff")
    assert processes and all(process.returncode is not None for process in processes)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_planted_first_byte_over_budget_is_refused_before_the_deadline(
    tmp_path, monkeypatch, stream
):
    """The budget is no multiple of the read size, and the child keeps its output open."""
    processes = []
    popen = records_diff.subprocess.Popen
    body = (
        f"import sys,time; sys.{stream}.buffer.write(b'x' * 129); sys.{stream}.buffer.flush(); "
        "time.sleep(30)"
    )

    def writer(command, **kwargs):
        if command[:3] != ["git", "-C", str(tmp_path)]:
            return popen(command, **kwargs)
        process = popen([sys.executable, "-B", "-c", body], **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(records_diff, "MAX_GIT_BYTES", 128)
    monkeypatch.setattr(records_diff, "GIT_CHUNK_BYTES", 100)
    monkeypatch.setattr(records_diff, "DEADLINE_SECONDS", 10)
    monkeypatch.setattr(records_diff.subprocess, "Popen", writer)
    label = "stderr byte budget" if stream == "stderr" else "byte budget"
    with pytest.raises(records.ciwf.ReadError, match=rf"^git diff: {label} 128 exceeded$"):
        records_diff.git(tmp_path, "diff")
    assert processes and all(process.returncode is not None for process in processes)


@pytest.mark.parametrize(
    "regular_before", [False, True], ids=["symlink-to-file", "file-to-symlink"]
)
def test_planted_record_type_change_keeps_surviving_side(tree, regular_before):
    repo = base_repo(tree)
    path = repo.root / OLD
    if not regular_before:
        path.unlink()
        path.symlink_to("../../tools/app.py")
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "accepted symlink")
    path.unlink()
    if regular_before:
        path.symlink_to("../../tools/app.py")
        with pytest.raises(
            records.ciwf.ReadError, match=rf"^{re.escape(OLD)}: record is not a regular file$"
        ):
            records.check_records(repo.root, "main")
        done = repo.tool("records.py", "check", "--base-ref", "main", timeout=30)
        assert done.returncode == 3, done.stdout + done.stderr
        assert "record is not a regular file" in done.stderr
    else:
        path.write_text("## Decision\n\nThe app retries.\n", encoding="utf-8")
        assert records.check_records(repo.root, "main") == (
            [f"{OLD}:3: claim under 'Decision' {NO_POINTER}"],
            1,
            1,
        )
        assert records_diff.changed_records(repo.root, "main")[OLD].deletions == []


def test_planted_record_reader_refuses_symlink_to_tracked_markdown(tree):
    repo = base_repo(tree)
    regular = repo.root / OLD
    symlink = repo.root / NEW
    symlink.symlink_to(regular.name)
    assert records_diff.record_text(regular) == OLD_RECORD
    assert records._source_text(symlink) == ""
    with pytest.raises(
        records.ciwf.ReadError, match=rf"^{re.escape(str(symlink))}: record is not a regular file$"
    ):
        records_diff.record_text(symlink)


@pytest.mark.parametrize(
    ("attribute", "name"),
    [
        ("filter=strip", "filter"),
        ("filter", "filter"),
        ("working-tree-encoding=UTF-8", "working-tree-encoding"),
    ],
    ids=["clean-filter", "set-filter", "working-tree-encoding"],
)
def test_planted_record_conversion_attribute_fails_closed(tree, attribute, name):
    repo = base_repo(tree)
    repo.git("config", "filter.strip.clean", "sed 1,2d")
    repo.write(
        {
            ".gitattributes": f"docs/adr/*.md {attribute}\n",
            OLD: OLD_RECORD.replace("three times", "four times"),
        }
    )
    with pytest.raises(records.ciwf.ReadError, match=f"{OLD}.*{name}"):
        records.check_records(repo.root, "main")
    done = repo.tool("records.py", "check", "--base-ref", "main", timeout=30)
    assert done.returncode == 3, done.stdout + done.stderr
    assert OLD in done.stderr and name in done.stderr


@pytest.mark.parametrize("attributes", ["* text=auto", "* -filter -working-tree-encoding"])
def test_record_line_preserving_attributes_pass(tree, attributes):
    repo = base_repo(tree)
    repo.write({".gitattributes": attributes + "\n", NEW: NEW_RECORD})
    assert records.check_records(repo.root, "main")[0] == []


def test_record_attributes_checked_once_before_diff(tree, monkeypatch):
    repo = base_repo(tree)
    repo.write({NEW: NEW_RECORD, OLD: OLD_RECORD.replace("Accepted", "Proposed")})
    calls = []
    git = records_diff.git

    def traced(root, *args):
        calls.append(args)
        return git(root, *args)

    monkeypatch.setattr(records_diff, "git", traced)
    records_diff.changed_records(repo.root, "main")
    attributes = [call for call in calls if "check-attr" in call]
    assert len(attributes) == 1
    head = ("--literal-pathspecs", "check-attr", "-z", "filter", "working-tree-encoding", "--")
    assert attributes[0][:6] == head
    assert {OLD, NEW} <= set(attributes[0][6:])
    diffs = [i for i, call in enumerate(calls) if call[0] == "diff"]
    assert diffs and calls.index(attributes[0]) < min(diffs)


def test_planted_clean_filter_hiding_an_edit_still_fails_closed(tree):
    """A clean filter that drops the edited lines hides the record from git diff."""
    repo = base_repo(tree)
    repo.git("config", "filter.strip.clean", "sed 1,2d")
    repo.write({".gitattributes": "docs/adr/*.md filter=strip\n"})
    repo.git("add", "--renormalize", ".")
    repo.git("add", ".gitattributes")
    repo.git("commit", "-q", "-m", "filtered base")
    lines = OLD_RECORD.splitlines(keepends=True)
    repo.write({OLD: "edited\n" + "".join(lines[1:])})
    assert repo.git("diff", "--name-only", "main", "--", "docs/adr").strip() == ""
    with pytest.raises(records.ciwf.ReadError, match=f"{OLD}.*filter"):
        records.check_records(repo.root, "main")
