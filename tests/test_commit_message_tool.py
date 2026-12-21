# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for the standalone commit message judge tool (ADR-0074).

Verifies that tools/commit_message.py is standard-library-only, runs under
isolated Python (python3 -I -S -B), and implements the CLI contract with 3D
positive, negative, and boundary coverage.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
from pathlib import Path

import commit_message
import pytest
from commit_message import FLOOR, MAX_MESSAGE, MESSAGE_BYTES, below_floor
from conftest import ROOT

SIGN_OFF = "Signed-off-by: A Person <person@example.org>"
CLEAN = f"feat(x): add a thing\n\nThe body says why.\n\n{SIGN_OFF}\n"
CO_AUTHOR = "Co-authored-by: renovate[bot] <29139614+renovate[bot]@users.noreply.github.com>"
PLANTED = f"{CLEAN}{CO_AUTHOR}\n"


def stdlib_violations(source: str) -> list[str]:
    """Return findings if source imports anything outside standard library or __future__."""
    tree = ast.parse(source)
    findings: list[str] = []
    stdlib = sys.stdlib_module_names | {"__future__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in stdlib:
                    findings.append(f"non-stdlib import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0:
                findings.append(f"relative import level {node.level}")
            elif node.module:
                top = node.module.split(".")[0]
                if top not in stdlib:
                    findings.append(f"non-stdlib import: {node.module}")
    return findings


def test_commit_message_tool_is_stdlib_only():
    source = (ROOT / "tools" / "commit_message.py").read_text(encoding="utf-8")
    assert stdlib_violations(source) == []


def test_stdlib_check_detects_non_stdlib_import():
    source = (ROOT / "tools" / "commit_message.py").read_text(encoding="utf-8")
    planted = "import yaml\n" + source
    findings = stdlib_violations(planted)
    assert any("yaml" in f for f in findings)


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ("a <b@c>", True),
        ("<b@c>", False),
        ("a  <b@c>", False),
        ("a <b>", False),
        ("a <b@c@d>", False),
        ("a\nb <b@c>", False),
    ],
)
def test_sign_off_value_language(value, accepted):
    assert bool(commit_message.SIGN_OFF_VALUE.fullmatch(value)) is accepted


@pytest.mark.parametrize(
    ("author", "name", "value", "findings"),
    [
        ("a@x", "N", "N <a@x>", []),
        (" A@X ", " STRASSE ", " Straße <a@x> ", []),
        ("a@x", "N", "Other <a@x>", ["sign-off Other <a@x> is not the author N <a@x>"]),
        ("a@x", "N", "N <b@y>", ["sign-off N <b@y> is not the author N <a@x>"]),
        ("a@x", None, "Other <a@x>", []),
        (" A@X ", None, "N <a@x>", ["sign-off a@x is not the author  A@X "]),
        ("123+app[bot]@users.noreply.github.com", "app[bot]", "N <a@x>", []),
        ("a@x", "N", "N <bad>", ["malformed sign-off 'N <bad>'"]),
        (
            "a@x",
            "N",
            "A <a@x>\nSigned-off-by: B <b@y>",
            ["sign-off A <a@x>, B <b@y> is not the author N <a@x>"],
        ),
        ("a@x", "N", "Other <b@y>\nSigned-off-by: N <a@x>", []),
        (
            "a@x",
            "N",
            "N <a@x>\nSigned-off-by: N <bad>",
            ["malformed sign-off 'N <bad>'"],
        ),
    ],
    ids=[
        "exact",
        "casefold-strip",
        "other-name",
        "other-email",
        "email-only",
        "email-only-no-strip",
        "bot",
        "malformed",
        "multiple",
        "one-matches",
        "matching-and-malformed",
    ],
)
def test_author_ident_sign_off(author, name, value, findings):
    message = f"fix: example\n\nSigned-off-by: {value}\n"
    assert commit_message.foreign_sign_off(author, message, name=name) == findings


@pytest.mark.parametrize(
    ("login", "valid"),
    [("-x", False), ("x" * 40, False), ("\u212a", False), ("A-" + "x" * 37, True)],
)
def test_forge_bot_login_for_person_sign_off(login, valid):
    """Only a valid bot author can rely on another person's sign-off."""
    author = f"123+{login}[bot]@users.noreply.github.com"
    findings = commit_message.foreign_sign_off(author, CLEAN)
    expected = [] if valid else [f"sign-off person@example.org is not the author {author}"]
    assert findings == expected


@pytest.mark.parametrize(
    ("signer", "person"),
    [
        ("person@example.org", True),
        ("2+renovate[bot]@users.noreply.github.com", False),
        (f"2+{'a' * 40}[bot]@users.noreply.github.com", False),
        ("2+-x[bot]@users.noreply.github.com", False),
        ("other[BOT]@USERS.NOREPLY.GITHUB.COM", False),
        ("josé@example.org", False),
    ],
)
def test_forge_bot_requires_person_for_foreign_sign_off(signer, person):
    """Malformed bot logins and non-ASCII addresses cannot grant the exemption."""
    author = "1+dependabot[bot]@users.noreply.github.com"
    message = f"fix: example\n\nSigned-off-by: Other <{signer}>\n"
    expected = [] if person else [f"sign-off {signer} is not the author {author}"]
    assert commit_message.foreign_sign_off(author, message) == expected


def tree_commit(repo, message=CLEAN, parents=(), **identity):
    tree = commit_message.git(repo, "mktree", text="", env=commit_message.ALONE).strip()
    options = [arg for parent in parents for arg in ("-p", parent)]
    return commit_message.git(
        repo,
        "commit-tree",
        tree,
        *options,
        text=message,
        env={**commit_message.ALONE, **identity},
    ).strip()


def sign_off_range(tmp_path):
    """Put one wrong-name sign-off between two clean commits."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    good = tree_commit(repo, CLEAN, (base,))
    bad = tree_commit(repo, CLEAN.replace("A Person <", "Other Person <"), (good,))
    head = tree_commit(repo, CLEAN, (bad,))
    commit_message.git(repo, "update-ref", "HEAD", head, env=commit_message.ALONE)
    return repo, base, good, bad, head


def test_sign_off_range_only_refuses_planted_commit(tmp_path):
    """Only the commit with the wrong signer name fails."""
    repo, base, _, bad, head = sign_off_range(tmp_path)
    assert commit_message.range_refused(repo, base, head) == {
        bad: [
            (
                "sign-off Other Person <person@example.org> is not the author "
                "A Person <person@example.org>"
            )
        ]
    }


def test_sign_off_range_explicit_head_without_checkout(tmp_path):
    """Judging an earlier head leaves the checkout alone."""
    repo, base, good, _, head = sign_off_range(tmp_path)
    assert commit_message.range_refused(repo, base, good) == {}
    assert commit_message.git(repo, "rev-parse", "HEAD").strip() == head


def test_sign_off_range_matches_author_only(tmp_path):
    """The committer's sign-off cannot stand in for the author's."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    head = tree_commit(repo, parents=(base,), GIT_AUTHOR_NAME="Other Person")
    assert commit_message.range_refused(repo, base, head) == {
        head: [
            (
                "sign-off A Person <person@example.org> is not the author "
                "Other Person <person@example.org>"
            )
        ]
    }


def test_range_refuses_co_author(tmp_path):
    """A matching sign-off leaves only the forbidden trailer finding."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    head = tree_commit(repo, PLANTED, (base,))
    assert commit_message.range_refused(repo, base, head) == {head: ["trailer Co-authored-by"]}


def test_range_refuses_generated_body_line(tmp_path):
    """A credit line in the body fails even with a clean trailer block."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    message = CLEAN.replace("The body says why.", "Generated with Some Model\nThe body says why.")
    head = tree_commit(repo, message, (base,))
    assert commit_message.range_refused(repo, base, head) == {
        head: ["line Generated with Some Model"]
    }


def test_range_accepts_migration(tmp_path):
    """A migration trailer can share the sign-off block."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    head = tree_commit(repo, CLEAN + "Migration: Rename the setting.\n", (base,))
    assert commit_message.range_refused(repo, base, head) == {}


def test_range_reports_wrong_ident_and_credit(tmp_path):
    """Report both failures on one commit, in rule order."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    head = tree_commit(repo, PLANTED, (base,), GIT_AUTHOR_NAME="Other")
    assert commit_message.range_refused(repo, base, head) == {
        head: [
            "sign-off A Person <person@example.org> is not the author Other <person@example.org>",
            "trailer Co-authored-by",
        ]
    }


@pytest.mark.parametrize("extra", [0, 1], ids=["at-message-bound", "over-message-bound"])
def test_sign_off_range_message_bound(tmp_path, extra):
    """Accept the exact limit and reject one character more."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    size = MAX_MESSAGE + extra
    message = "x" * (size - len(CLEAN)) + CLEAN
    head = tree_commit(repo, message, (base,))
    expected = {head: [f"message of {size} characters, over {MAX_MESSAGE}"]} if extra else {}
    assert commit_message.range_refused(repo, base, head) == expected


def test_sign_off_range_clean_merge_exempt(tmp_path):
    """A clean two-parent merge may omit the sign-off."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    left = tree_commit(repo, CLEAN.replace("thing", "left"), (base,))
    right = tree_commit(repo, CLEAN.replace("thing", "right"), (base,))
    head = tree_commit(repo, "Merge branches\n", (left, right))
    assert commit_message.range_refused(repo, base, head) == {}


@pytest.mark.parametrize("judge", ["refused", "range_refused"])
def test_commit_range_bound(tmp_path, judge):
    """Both judges refuse a range that exceeds the commit limit."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    head = base
    for _ in range(commit_message.MAX_COMMITS):
        head = tree_commit(repo, parents=(head,))
    assert len(commit_message.bounded_commits(repo, base, head)) == commit_message.MAX_COMMITS
    head = tree_commit(repo, parents=(head,))
    commit_message.git(repo, "update-ref", "HEAD", head, env=commit_message.ALONE)
    args = (repo, base) if judge == "refused" else (repo, base, head)
    with pytest.raises(commit_message.JudgeError, match="more than 500 commits"):
        getattr(commit_message, judge)(*args)


@pytest.mark.parametrize(
    ("which", "rc"), [("good", 0), ("head", 1), ("unknown", 2), ("unknown-head", 2)]
)
def test_cli_sign_off_range(tmp_path, which, rc):
    repo, base, good, bad, head = sign_off_range(tmp_path)
    done = run_tool(
        repo,
        [
            "range",
            "--base",
            "unknown" if which == "unknown" else base,
            "--head",
            {"good": good, "unknown-head": "unknown"}.get(which, head),
        ],
    )
    assert done.returncode == rc, done.stdout + done.stderr
    if rc == 1:
        assert done.stdout.startswith(f"{bad} sign-off ")
        assert done.stderr == ""
    elif rc == 2:
        assert done.stdout == ""
        assert "unknown" in done.stderr
    else:
        assert done.stdout == done.stderr == ""


def test_cli_range_reports_credit(tmp_path):
    """The CLI prints the offending commit and trailer on stdout."""
    repo = git_repo(tmp_path)
    base = tree_commit(repo)
    head = tree_commit(repo, PLANTED, (base,))
    done = run_tool(repo, ["range", "--base", base, "--head", head])
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stdout == f"{head} trailer Co-authored-by\n"
    assert done.stderr == ""


def stale_base_merge(tmp_path, bad_branch=False, *, main_credit=False):
    """Old base O, squash A, branch B, branch merge B2, synthetic merge M."""
    repo = git_repo(tmp_path)
    root = tree_commit(repo, "old base\n")
    signed = "Signed-off-by: Fixture <fixture@example.invalid>\n"
    if main_credit:
        main = tree_commit(repo, PLANTED, (root,))
    else:
        main = tree_commit(
            repo,
            f"main squash\n\n{signed}",
            (root,),
            GIT_AUTHOR_NAME="Forge Fixture",
            GIT_AUTHOR_EMAIL="fixture@example.invalid",
        )
    branch = tree_commit(
        repo,
        "branch\n\n" + (signed.replace("Fixture <", "Other Fixture <") if bad_branch else signed),
        (root,),
        GIT_AUTHOR_NAME="Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
    )
    head = tree_commit(repo, "Merge main\n", (branch, main))
    merge = tree_commit(repo, "Merge pull request\n", (main, head))
    return repo, root, main, branch, head, merge


def test_cli_merge_stale_base_excludes_main_squash(tmp_path):
    repo, root, main, _, head, merge = stale_base_merge(tmp_path)
    done = run_tool(repo, ["range", "--merge", merge, "--expect-head", head])
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == done.stderr == ""
    old = run_tool(repo, ["range", "--base", root, "--head", head])
    assert old.returncode == 1, old.stdout + old.stderr
    assert old.stderr == ""
    assert len(old.stdout.splitlines()) == 1
    assert old.stdout.startswith(f"{main} sign-off ")


def test_cli_merge_stale_base_excludes_credit(tmp_path):
    """Only the stale event range includes the credited base commit."""
    repo, root, main, _, head, merge = stale_base_merge(tmp_path, main_credit=True)
    done = run_tool(repo, ["range", "--merge", merge, "--expect-head", head])
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == done.stderr == ""
    old = run_tool(repo, ["range", "--base", root, "--head", head])
    assert old.returncode == 1, old.stdout + old.stderr
    assert old.stdout == f"{main} trailer Co-authored-by\n"
    assert old.stderr == ""


def test_cli_merge_expected_head_mismatch(tmp_path):
    repo, _, _, branch, _, merge = stale_base_merge(tmp_path)
    done = run_tool(repo, ["range", "--merge", merge, "--expect-head", branch])
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stdout == ""
    assert "parent 2" in done.stderr


def test_cli_merge_one_parent_refused(tmp_path):
    repo, _, _, branch, _, _ = stale_base_merge(tmp_path)
    done = run_tool(repo, ["range", "--merge", branch, "--expect-head", branch])
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stdout == ""
    assert "exactly 2 parents, found 1" in done.stderr


def test_cli_merge_bad_branch_only(tmp_path):
    repo, _, _, branch, head, merge = stale_base_merge(tmp_path, bad_branch=True)
    done = run_tool(repo, ["range", "--merge", merge, "--expect-head", head])
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr == ""
    assert len(done.stdout.splitlines()) == 1
    assert done.stdout.startswith(f"{branch} sign-off ")


@pytest.mark.parametrize(
    "arguments",
    [
        ["--merge", "HEAD"],
        ["--merge", "HEAD", "--base", "HEAD", "--expect-head", "HEAD"],
        ["--merge", "HEAD", "--head", "HEAD"],
        ["--base", "HEAD", "--expect-head", "HEAD"],
    ],
)
def test_cli_merge_arguments_must_pair(tmp_path, arguments):
    done = run_tool(tmp_path, ["range", *arguments])
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stdout == ""
    assert "error:" in done.stderr


def test_cli_sign_off_self_test(tmp_path):
    """The CLI exercises the credit rule alongside sign-offs and merge checks."""
    done = run_tool(tmp_path, ["self-test"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(done.stdout.splitlines()) == 13
    assert "ok co-author credit" in done.stdout.splitlines()
    assert all(line.startswith("ok ") for line in done.stdout.splitlines())
    assert done.stdout.splitlines()[-4:] == [
        "ok stale base merge",
        "ok refused branch commit in merge",
        "ok expected head mismatch",
        "ok one-parent checkout",
    ]


@pytest.mark.parametrize("arguments", [["range", "--base", "x", "--head", "y"], ["self-test"]])
def test_sign_off_commands_cannot_run_git(tmp_path, arguments):
    empty = tmp_path / "no-git"
    empty.mkdir()
    done = run_tool(tmp_path, arguments, env={"PATH": str(empty)})
    assert done.returncode == 2
    assert "the sign-off judge could not run" in done.stderr


def test_self_test_case_ranges_include_branch_merge(monkeypatch, capsys):
    """Check the planted range sizes and isolate the credit refusal."""
    real = commit_message.range_refused
    sizes = []
    refusals = []

    def recording_range(repo, base, head):
        """Record each range and its findings."""
        sizes.append(len(commit_message.bounded_commits(repo, base, head)))
        findings = real(repo, base, head)
        refusals.extend(findings.values())
        return findings

    monkeypatch.setattr(commit_message, "range_refused", recording_range)
    assert commit_message.self_test() == 0
    assert sizes == [1] * 9 + [2, 2]
    assert ["trailer Co-authored-by"] in refusals
    assert "FAIL" not in capsys.readouterr().out


def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "A Person"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "person@example.org"], cwd=repo, check=True)
    return repo


def run_tool(
    repo: Path,
    arguments: list[str],
    flags: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    tool = str(ROOT / "tools" / "commit_message.py")
    call_flags = ["-I", "-S", "-B"] if flags is None else flags
    call_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "A Person",
        "GIT_AUTHOR_EMAIL": "person@example.org",
        "GIT_COMMITTER_NAME": "A Person",
        "GIT_COMMITTER_EMAIL": "person@example.org",
        **(env or {}),
    }
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-03-09 category D: runs the judge tool
    return subprocess.run(
        [sys.executable, *call_flags, tool, *arguments],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        env=call_env,
    )


def test_floor_refuses_an_older_python():
    assert below_floor((3, 11, 9, "final", 0)) == (
        "the commit message judge needs Python 3.12 or newer (ADR-0074); this python3 is 3.11"
    )


def test_floor_takes_the_floor_and_newer():
    assert below_floor((*FLOOR, 0, "final", 0)) is None
    assert below_floor((3, 13, 1, "final", 0)) is None
    assert below_floor((4, 0)) is None


def test_floor_refuses_before_judging(tmp_path, monkeypatch, capsys):
    repo = git_repo(tmp_path)
    msg_file = repo / "clean.txt"
    msg_file.write_text(CLEAN, encoding="utf-8")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(commit_message, "FLOOR", (sys.version_info[0] + 1, 0))
    assert commit_message.main(["check", str(msg_file)]) == 2
    assert "or newer (ADR-0074); this python3 is" in capsys.readouterr().err


def test_cli_clean_message_passes(tmp_path):
    repo = git_repo(tmp_path)
    msg_file = repo / "clean.txt"
    msg_file.write_text(CLEAN, encoding="utf-8")
    done = run_tool(repo, ["check", str(msg_file)])
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stderr == ""


def test_cli_planted_bot_co_author_is_refused(tmp_path):
    repo = git_repo(tmp_path)
    msg_file = repo / "bot.txt"
    msg_file.write_text(PLANTED, encoding="utf-8")
    done = run_tool(repo, ["check", str(msg_file)])
    assert done.returncode == 1, done.stdout + done.stderr
    assert "trailer Co-authored-by" in done.stderr


def test_cli_unsigned_message_is_refused(tmp_path):
    repo = git_repo(tmp_path)
    msg_file = repo / "unsigned.txt"
    msg_file.write_text("feat(x): add a thing\n\nNo sign-off here.\n", encoding="utf-8")
    done = run_tool(repo, ["check", str(msg_file)])
    assert done.returncode == 1, done.stdout + done.stderr
    assert "no trailer Signed-off-by" in done.stderr


def test_cli_missing_file_is_refused(tmp_path):
    repo = git_repo(tmp_path)
    missing = repo / "absent.txt"
    done = run_tool(repo, ["check", str(missing)])
    assert done.returncode == 2, done.stdout + done.stderr
    assert str(missing) in done.stderr


def test_cli_directory_is_refused(tmp_path):
    repo = git_repo(tmp_path)
    dir_path = repo / "sub_dir"
    dir_path.mkdir()
    done = run_tool(repo, ["check", str(dir_path)])
    assert done.returncode == 2, done.stdout + done.stderr
    assert str(dir_path) in done.stderr
    assert "not a regular file" in done.stderr


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this system")
def test_cli_fifo_is_refused_without_hanging(tmp_path):
    repo = git_repo(tmp_path)
    fifo_path = repo / "msg.fifo"
    os.mkfifo(fifo_path)
    started = time.monotonic()
    done = run_tool(repo, ["check", str(fifo_path)])
    elapsed = time.monotonic() - started
    assert elapsed < 5, f"FIFO check took {elapsed}s"
    assert done.returncode == 2, done.stdout + done.stderr
    assert str(fifo_path) in done.stderr
    assert "not a regular file" in done.stderr


def test_cli_oversize_file_is_refused(tmp_path):
    repo = git_repo(tmp_path)
    large_file = repo / "large.txt"
    large_file.write_bytes(b"x" * (MESSAGE_BYTES + 1))
    done = run_tool(repo, ["check", str(large_file)])
    assert done.returncode == 2, done.stdout + done.stderr
    assert str(large_file) in done.stderr
    assert f"over {MESSAGE_BYTES} bytes" in done.stderr


def test_cli_without_git_names_the_failure(tmp_path):
    """Negative: with no git on PATH the judge refuses with rc 2 and names the message file."""
    repo = git_repo(tmp_path)
    msg_file = repo / "clean.txt"
    msg_file.write_text(CLEAN, encoding="utf-8")
    empty = tmp_path / "no-git"
    empty.mkdir()
    done = run_tool(repo, ["check", str(msg_file)], env={"PATH": str(empty)})
    assert done.returncode == 2, done.stdout + done.stderr
    assert f"{msg_file}: the judge could not run" in done.stderr
    assert "Traceback" not in done.stderr


def test_cli_no_arguments_is_refused(tmp_path):
    repo = git_repo(tmp_path)
    done = run_tool(repo, [])
    assert done.returncode == 2, done.stdout + done.stderr


def test_cli_refuses_outside_git_repository(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    msg_file = empty / "clean.txt"
    msg_file.write_text(CLEAN, encoding="utf-8")
    done = run_tool(empty, ["check", str(msg_file)])
    assert done.returncode == 2, done.stdout + done.stderr
    assert "not a git repository" in done.stderr
    assert str(empty) in done.stderr


def test_cli_refuses_planted_under_optimize_flag(tmp_path):
    repo = git_repo(tmp_path)
    msg_file = repo / "planted.txt"
    msg_file.write_text(PLANTED, encoding="utf-8")
    done = run_tool(repo, ["check", str(msg_file)], flags=["-I", "-O", "-B"])
    assert done.returncode == 1, done.stdout + done.stderr
    assert "trailer Co-authored-by" in done.stderr


def test_cli_refuses_oversize_under_optimize_flag(tmp_path):
    repo = git_repo(tmp_path)
    large_file = repo / "large.txt"
    large_file.write_bytes(b"x" * (MESSAGE_BYTES + 1))
    done = run_tool(repo, ["check", str(large_file)], flags=["-I", "-O", "-B"])
    assert done.returncode == 2, done.stdout + done.stderr
    assert str(large_file) in done.stderr
    assert f"over {MESSAGE_BYTES} bytes" in done.stderr


def test_cli_character_boundary(tmp_path):
    repo = git_repo(tmp_path)
    head, tail = "feat(x): add a thing\n\n", f"\n\n{SIGN_OFF}\n"
    exact_msg = head + "x" * (MAX_MESSAGE - len(head) - len(tail)) + tail
    exact_file = repo / "exact.txt"
    exact_file.write_text(exact_msg, encoding="utf-8")
    done_exact = run_tool(repo, ["check", str(exact_file)])
    assert done_exact.returncode == 0, done_exact.stdout + done_exact.stderr

    over_msg = head + "x" * (MAX_MESSAGE + 1 - len(head) - len(tail)) + tail
    over_file = repo / "over.txt"
    over_file.write_text(over_msg, encoding="utf-8")
    done_over = run_tool(repo, ["check", str(over_file)])
    assert done_over.returncode == 1, done_over.stdout + done_over.stderr
    assert f"over {MAX_MESSAGE}" in done_over.stderr


def two_repositories(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """Repository `ours` (author ours@example.org), `other` (other@example.org), cwd in other.

    The message is signed off by the author of `ours`; the author comes from each
    repository's own config, as git reads it for the commit it is about to make.
    """
    (tmp_path / "ours").mkdir()
    (tmp_path / "other").mkdir()
    ours = git_repo(tmp_path / "ours")
    other = git_repo(tmp_path / "other")
    for repo, email in ((ours, "ours@example.org"), (other, "other@example.org")):
        subprocess.run(["git", "config", "user.email", email], cwd=repo, check=True, timeout=20)
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_DIR", "GIT_WORK_TREE", "EMAIL"):
        monkeypatch.delenv(name, raising=False)
    message = tmp_path / "message.txt"
    message.write_text(
        "fix(x): mend a thing\n\nThe body says why.\n\n"
        "Signed-off-by: A Person <ours@example.org>\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(other)
    return ours, other, message


def test_judge_follows_the_repository_git_dir_names(tmp_path, monkeypatch, capsys):
    """GIT_DIR and GIT_WORK_TREE, which git exports to its hooks, pick the repository judged."""
    ours, _, message = two_repositories(tmp_path, monkeypatch)
    monkeypatch.setenv("GIT_DIR", str(ours / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(ours))
    assert commit_message.main(["check", str(message)]) == 0, capsys.readouterr().err


def test_judge_without_git_dir_judges_the_working_directory(tmp_path, monkeypatch, capsys):
    """Without GIT_DIR the judge reads the repository it runs in, whose author differs."""
    _, _, message = two_repositories(tmp_path, monkeypatch)
    assert commit_message.main(["check", str(message)]) == 1
    assert "is not the author other@example.org" in capsys.readouterr().err
