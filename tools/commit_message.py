# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Judge sign-offs and credit in hooks and pull requests (ADR-0074, ADR-0095, ADR-0129).

This module uses Python standard library modules only and runs under
`python3 -I -B` so that a fresh checkout without `.venv` or installed tools
can judge commit messages for hooks and workflows.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

DEADLINE = 20  # seconds for one git call
FLOOR = (3, 12)  # oldest Python the CI floor job runs the judge on (ADR-0074)
MAX_COMMITS = 500
MAX_MESSAGE = 65536
MESSAGE_BYTES = 4 * MAX_MESSAGE  # UTF-8 takes at most 4 bytes per character
MERGE_HEAD_BYTES = 65 * MAX_COMMITS  # one SHA-256 name and a newline per head
TRAILERS = {"signed-off-by", "migration"}
FOOTER = re.compile(r"^\W*(generated with\b|co-authored-by\s*:)", re.IGNORECASE)
FORGE_BOT = re.compile(
    r"\d+\+[A-Za-z0-9][A-Za-z0-9-]{0,38}\[bot\]@users\.noreply\.github\.com",
    re.ASCII | re.IGNORECASE,
)
SIGN_OFF_VALUE = re.compile(r"(?P<name>[^<>\n]*[^<>\s]) <(?P<email>[^<>\s@]+@[^<>\s@]+)>")
ALONE = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "A Person",
    "GIT_AUTHOR_EMAIL": "person@example.org",
    "GIT_COMMITTER_NAME": "A Person",
    "GIT_COMMITTER_EMAIL": "person@example.org",
}


class JudgeError(Exception):
    """Refusal or failure in commit message judging."""


def run_git(
    repo: Path, *arguments: str, text: str | None = None, env: dict | None = None
) -> subprocess.CompletedProcess[str]:
    """One git call in repo, its text read as UTF-8; the caller judges its exit status."""
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *arguments],
            input=text,
            capture_output=True,
            encoding="utf-8",
            timeout=DEADLINE,
            check=False,
            env=None if env is None else {**os.environ, **env},
        )
    except UnicodeDecodeError as err:
        raise JudgeError(f"git {' '.join(arguments)}: output is not UTF-8: {err}") from err


def git(repo: Path, *arguments: str, text: str | None = None, env: dict | None = None) -> str:
    """Run one git command in repo and return its output or raise JudgeError."""
    done = run_git(repo, *arguments, text=text, env=env)
    if done.returncode != 0:
        raise JudgeError(f"git {' '.join(arguments)}: {done.stderr.strip()}")
    return done.stdout


def merged_tree(repo: Path, ours: str, theirs: str) -> str | None:
    """Tree of the clean merge of ours and theirs, or None when they conflict."""
    done = run_git(repo, "merge-tree", "--write-tree", ours, theirs, env=ALONE)
    if done.returncode == 0 and done.stdout:
        return done.stdout.splitlines()[0].strip()
    return None


def trailers(message: str, repo: Path | None = None) -> list[tuple[str, str]]:
    """Trailers of one message as (key, value) pairs, as git reads them in repo.

    Without a repo git reads them in the working directory.
    """
    target = Path.cwd() if repo is None else repo
    parsed = git(target, "interpret-trailers", "--parse", text=message, env=ALONE)
    return [
        (line.split(":", 1)[0].strip(), line.split(":", 1)[1].strip())
        for line in parsed.splitlines()
        if ":" in line
    ]


def trailer_keys(message: str, repo: Path | None = None) -> list[str]:
    """Keys of the trailer block of one message, as git reads it."""
    return [key for key, _ in trailers(message, repo=repo)]


def is_person_signer(email: str) -> bool:
    """Fail closed on non-ASCII addresses and malformed bot logins for the bot exemption."""
    return email.isascii() and not email.lower().endswith("[bot]@users.noreply.github.com")


def foreign_sign_off(
    author: str, message: str, repo: Path | None = None, name: str | None = None
) -> list[str]:
    """Findings on malformed sign-offs, and when none names the author (a bot's: or a person)."""
    values = [v for k, v in trailers(message, repo=repo) if k.lower() == "signed-off-by"]
    if not values:
        return []
    findings: list[str] = []
    emails: list[str] = []
    idents: list[tuple[str, str]] = []
    for value in values:
        match = SIGN_OFF_VALUE.fullmatch(value)
        if match:
            emails.append(match.group("email"))
            idents.append((match.group("name"), match.group("email")))
        else:
            findings.append(f"malformed sign-off {value!r}")
    if not emails:
        return findings
    if author_signed(author, name, idents):
        return findings
    if FORGE_BOT.fullmatch(author) and any(is_person_signer(email) for email in emails):
        return findings
    expected = author if name is None else f"{name} <{author}>"
    actual = emails if name is None else [f"{n} <{e}>" for n, e in idents]
    findings.append(f"sign-off {', '.join(actual)} is not the author {expected}")
    return findings


def author_signed(author: str, name: str | None, idents: list[tuple[str, str]]) -> bool:
    """Whether a sign-off matches the email, or the full author ident in PR mode."""
    if name is None:
        return any(email.lower() == author.lower() for _, email in idents)
    expected = (name.strip().casefold(), author.strip().casefold())
    return any((n.strip().casefold(), e.strip().casefold()) == expected for n, e in idents)


def credited(message: str, repo: Path | None = None) -> list[str]:
    """What one message holds that credits a tool: trailer keys, then footer lines."""
    keys = trailer_keys(message, repo=repo)
    lines = [line.strip() for line in message.splitlines() if FOOTER.match(line)]
    loose = [line for line in lines if line.split(":", 1)[0] not in keys]
    return [f"trailer {key}" for key in keys if key.lower() not in TRAILERS] + [
        f"line {line}" for line in loose
    ]


def unsigned(message: str, repo: Path | None = None) -> list[str]:
    """The finding of a message that has no `Signed-off-by` trailer."""
    keys = {key.lower() for key in trailer_keys(message, repo=repo)}
    return [] if "signed-off-by" in keys else ["no trailer Signed-off-by"]


def oversize(message: str) -> list[str]:
    """Finding when a message is longer than MAX_MESSAGE characters."""
    if len(message) > MAX_MESSAGE:
        return [f"message of {len(message)} characters, over {MAX_MESSAGE}"]
    return []


def signed_off(
    repo: Path, tree: str, author: str, parents: str, message: str, name: str | None = None
) -> list[str]:
    """Sign-off findings of one commit; a clean 2-parent merge without a trailer is exempt.

    `tree` names the commit's tree: the commit itself, or the tree written from the
    index git is about to commit. Only a 2-parent message without a sign-off reads it.
    """
    parent_list = parents.split()
    if len(parent_list) == 2 and unsigned(message, repo=repo):
        p1, p2 = parent_list
        merged = merged_tree(repo, p1, p2)
        target = git(repo, "rev-parse", "--verify", f"{tree}^{{tree}}", env=ALONE).strip()
        if merged is not None and merged == target:
            return []
    return unsigned(message, repo=repo) + foreign_sign_off(author, message, repo=repo, name=name)


def judged(
    repo: Path, tree: str, author: str, parents: str, message: str, name: str | None = None
) -> list[str]:
    """Findings on one message: its length first, then sign-off and credit."""
    return oversize(message) or (
        signed_off(repo, tree, author, parents, message, name=name) + credited(message, repo=repo)
    )


def author_email(repo: Path) -> str:
    """The email of git's author identity, as git hands it to a commit hook."""
    ident = git(repo, "var", "GIT_AUTHOR_IDENT")
    match = re.search(r"<([^<>\s]+)>", ident)
    if not match:
        raise JudgeError(f"git var GIT_AUTHOR_IDENT names no email: {ident.strip()!r}")
    return match.group(1)


def pending(repo: Path) -> tuple[str, str]:
    """Parents and tree of the commit git is about to make in repo.

    The parents are `HEAD` and, while a merge is in progress, each head in
    `MERGE_HEAD`. The tree is written from the index git commits, which git names
    to its hooks in `GIT_INDEX_FILE`; it is read only for a merge.
    """
    head = run_git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", env=ALONE)
    if head.returncode != 0:
        return "", ""
    merging = run_git(repo, "rev-parse", "--verify", "--quiet", "MERGE_HEAD", env=ALONE)
    if merging.returncode != 0:
        return head.stdout.strip(), ""
    first = merge_snapshot(repo, head.stdout.strip())
    again = git(repo, "rev-parse", "--verify", "HEAD^{commit}", env=ALONE).strip()
    if merge_snapshot(repo, again) != first:
        raise JudgeError(f"{repo}: HEAD, MERGE_HEAD or the index changed while the judge read them")
    return first


def merge_snapshot(repo: Path, head: str) -> tuple[str, str]:
    """Parents and index tree of the merge in progress in repo, read once.

    `pending` reads it twice and refuses a merge whose state moved in between,
    so the parents and the tree it judges come from one state.
    """
    merge_path = git(repo, "rev-parse", "--git-path", "MERGE_HEAD", env=ALONE).strip()
    heads = bounded_text(Path(repo, merge_path), MERGE_HEAD_BYTES, "ascii").split()
    tree = git(repo, "write-tree", env=ALONE).strip()
    return " ".join([head, *heads]), tree


def bounded_text(path: str | Path, bound: int, encoding: str) -> str:
    """A regular file as text, refused when it holds more than `bound` bytes.

    The read runs in a thread the judge leaves after DEADLINE seconds, so a
    stalled file system gets a refusal instead of holding the commit.
    """
    name = str(path)
    data = deadline_read(name, bound)
    if len(data) > bound:
        raise JudgeError(f"{name}: over {bound} bytes")
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as err:
        raise JudgeError(f"{name}: not {encoding}: {err}") from err


def deadline_read(name: str, bound: int) -> bytes:
    """bounded_bytes of one file, refused when it takes longer than DEADLINE seconds.

    The worker is a daemon thread: one that never returns does not hold the exit.
    """
    box: list[bytes | JudgeError | OSError] = []

    def work() -> None:
        try:
            box.append(bounded_bytes(name, bound))
        except (JudgeError, OSError) as err:
            box.append(err)

    worker = threading.Thread(target=work, name="bounded read", daemon=True)
    worker.start()
    worker.join(DEADLINE)
    if worker.is_alive():
        raise JudgeError(f"{name}: not read within {DEADLINE} seconds")
    if not box:
        raise JudgeError(f"{name}: the read ended without a result")
    if isinstance(box[0], bytes):
        return box[0]
    raise box[0]


def bounded_bytes(name: str, bound: int) -> bytes:
    """At most `bound` + 1 bytes of a regular file.

    It is opened without blocking, so a FIFO with no writer is refused at once
    instead of holding the commit.
    """
    try:
        descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError as err:
        raise JudgeError(f"{name}: {err.strerror}") from err
    try:
        regular = stat.S_ISREG(os.fstat(descriptor).st_mode)
    except OSError as err:
        os.close(descriptor)
        raise JudgeError(f"{name}: {err.strerror}") from err
    if not regular:
        os.close(descriptor)
        raise JudgeError(f"{name}: not a regular file")
    with os.fdopen(descriptor, "rb") as handle:
        return handle.read(bound + 1)


def message_text(path: str | Path) -> str:
    """The message file as text: a regular UTF-8 file of at most MESSAGE_BYTES bytes."""
    return bounded_text(path, MESSAGE_BYTES, "utf-8")


def bounded_commits(repo: Path, base: str, head: str) -> list[str]:
    """At most MAX_COMMITS commits between two verified commit revisions."""
    start = git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").strip()
    end = git(repo, "rev-parse", "--verify", "--quiet", f"{head}^{{commit}}").strip()
    listed = git(repo, "rev-list", f"--max-count={MAX_COMMITS + 1}", f"{start}..{end}")
    commits = listed.split()
    if len(commits) > MAX_COMMITS:
        raise JudgeError(f"more than {MAX_COMMITS} commits since {base}")
    return commits


def refused(repo: Path, base: str) -> dict[str, list[str]]:
    """Commits between the base and HEAD, merges included, that break a sign-off or credit rule."""
    found: dict[str, list[str]] = {}
    for sha in bounded_commits(repo, base, "HEAD"):
        read = git(repo, "log", "-1", "--format=format:%ae%x00%P%x00%B", sha)
        author, parents, message = read.split("\x00", 2)
        lines = judged(repo, sha, author, parents, message)
        if lines:
            found[sha] = lines
    return found


def range_refused(repo: Path, base: str, head: str) -> dict[str, list[str]]:
    """PR commits that fail the full author sign-off or credit rules."""
    found: dict[str, list[str]] = {}
    for sha in bounded_commits(repo, base, head):
        read = git(repo, "log", "-1", "--format=format:%an%x00%ae%x00%P%x00%B", sha)
        name, author, parents, message = read.split("\x00", 3)
        lines = judged(repo, sha, author, parents, message, name=name)
        if lines:
            found[sha] = lines
    return found


def merge_parents(repo: Path, revision: str, expect_head: str) -> tuple[str, str]:
    """Verified merge parents; refuse a checkout that is not this event's merge."""
    merge = git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").strip()
    parents = git(repo, "rev-list", "--parents", "-n1", merge).split()[1:]
    if len(parents) != 2:
        raise JudgeError(f"{revision}: expected exactly 2 parents, found {len(parents)}")
    head = git(repo, "rev-parse", "--verify", f"{expect_head}^{{commit}}").strip()
    if parents[1] != head:
        raise JudgeError(f"{revision}: parent 2 does not match the expected head {head}")
    return parents[0], parents[1]


def self_test_commit(
    repo: Path, tree: str, message: str, parents: tuple[str, ...] = (), **identity: str
) -> str:
    """One planted commit, with explicit parents and optional author identity."""
    options = [arg for parent in parents for arg in ("-p", parent)]
    return git(repo, "commit-tree", tree, *options, text=message, env={**ALONE, **identity}).strip()


def self_test_merge(repo: Path, tree: str, root: str, main: str, name: str) -> tuple[str, str, str]:
    """Branch commit signed off as name, main merged into it, and the PR merge."""
    branch = self_test_commit(
        repo,
        tree,
        f"branch\n\nSigned-off-by: {name} <fixture@example.invalid>\n",
        (root,),
        GIT_AUTHOR_NAME="Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
    )
    head = self_test_commit(repo, tree, "Merge main\n", (branch, main))
    return branch, head, self_test_commit(repo, tree, "Merge pull request\n", (main, head))


def self_test_merge_cases(repo: Path, tree: str) -> bool:
    """Stale event base, refused branch commit, wrong event head and non-merge cases."""
    root = self_test_commit(repo, tree, "old base\n")
    main = self_test_commit(
        repo,
        tree,
        "main squash\n\nSigned-off-by: Fixture <fixture@example.invalid>\n",
        (root,),
        GIT_AUTHOR_NAME="Forge Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
    )
    branch, head, merge = self_test_merge(repo, tree, root, main, "Fixture")
    _, bad_head, bad_merge = self_test_merge(repo, tree, root, main, "Other Fixture")
    cases = (
        ("stale base merge", merge, head, True),
        ("refused branch commit in merge", bad_merge, bad_head, False),
        ("expected head mismatch", merge, branch, None),
        ("one-parent checkout", branch, branch, None),
    )
    passed = True
    for label, revision, expected_head, expected in cases:
        try:
            base, tip = merge_parents(repo, revision, expected_head)
            verdict = not range_refused(repo, base, tip)
        except JudgeError:
            verdict = None
        matches = verdict == expected
        sys.stdout.write(f"{'ok' if matches else 'FAIL'} {label}\n")
        passed = passed and matches
    return passed


def self_test_cases() -> tuple[tuple[str, str, str, str, bool], ...]:
    """Fixed positive, negative and boundary cases for PR sign-offs and credit."""
    bot = "123+app[bot]@users.noreply.github.com"
    return (
        ("exact ident", "A Person", "person@example.org", "A Person <person@example.org>", True),
        (
            "co-author credit",
            "A Person",
            "person@example.org",
            "A Person <person@example.org>\nCo-authored-by: Some Model <model@example.invalid>",
            False,
        ),
        (
            "case and spaces",
            "A PERSON",
            "PERSON@EXAMPLE.ORG",
            " a person <person@example.org> ",
            True,
        ),
        ("other email", "A Person", "person@example.org", "A Person <other@example.org>", False),
        ("other name", "A Person", "person@example.org", "Other <person@example.org>", False),
        ("no sign-off", "A Person", "person@example.org", "", False),
        ("malformed sign-off", "A Person", "person@example.org", "A Person <bad>", False),
        ("bot author", "app[bot]", bot, "A Person <person@example.org>", True),
        ("clean merge", "A Person", "person@example.org", "", True),
    )


def self_test() -> int:
    """Judge sign-off, credit and merge-ref cases in a disposable repository."""
    with tempfile.TemporaryDirectory(prefix="sign-off-") as directory:
        repo = Path(directory)
        git(repo, "init", "-q", env=ALONE)
        tree = git(repo, "mktree", text="", env=ALONE).strip()
        root = self_test_commit(repo, tree, "root\n")
        base = self_test_commit(repo, tree, "base\n", (root,))
        passed = True
        for label, name, email, value, expected in self_test_cases():
            message = f"test: {label}\n"
            if value:
                message += f"\nSigned-off-by: {value}\n"
            parents = (base, root) if label == "clean merge" else (base,)
            head = self_test_commit(
                repo, tree, message, parents, GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email
            )
            matches = (not range_refused(repo, base, head)) == expected
            sys.stdout.write(f"{'ok' if matches else 'FAIL'} {label}\n")
            passed = passed and matches
        merges_passed = self_test_merge_cases(repo, tree)
    return 0 if passed and merges_passed else 1


def check_range(base: str, head: str) -> int:
    """Report sign-off and credit findings by commit and return 1 if any were found."""
    found = range_refused(Path.cwd(), base, head)
    for sha, findings in found.items():
        for finding in findings:
            sys.stdout.write(f"{sha} {finding}\n")
    return 1 if found else 0


def below_floor(version: tuple[int, ...]) -> str | None:
    """The refusal for a Python older than FLOOR, or None when version meets it."""
    if tuple(version[:2]) >= FLOOR:
        return None
    return (
        f"the commit message judge needs Python {FLOOR[0]}.{FLOOR[1]} or newer (ADR-0074); "
        f"this python3 is {version[0]}.{version[1]}"
    )


def _text_if_present(name: str) -> str | None:
    """The text of a message file, or None when no file has this name."""
    try:
        return message_text(name)
    except JudgeError as err:
        if isinstance(err.__cause__, (FileNotFoundError, NotADirectoryError)):
            return None
        raise


def _hook_message(name: str) -> str:
    """Accept raw arguments and Lefthook 2.3.3's exact POSIX quoting without a shell."""
    decoded = name[1:-1].replace("'\"'\"'", "'")
    if shlex.quote(decoded) != name:
        return message_text(name)
    # Earlier releases pass literal filenames, so the quotes can be part of the
    # name. Two files leave open which one git commits with.
    literal = _text_if_present(name)
    if literal is None:
        return message_text(decoded)
    if _text_if_present(decoded) is not None:
        raise JudgeError(f"ambiguous Lefthook message filename: {name}")
    return literal


def _message_findings(message_file: str) -> list[str]:
    """Findings on one message file, judged as the commit git is about to make here."""
    refusal = below_floor(tuple(sys.version_info))
    if refusal is not None:
        raise JudgeError(refusal)
    top = run_git(Path.cwd(), "rev-parse", "--show-toplevel", env=ALONE)
    if top.returncode != 0:
        raise JudgeError(f"{Path.cwd()}: not a git repository")
    repo = Path(top.stdout.strip())
    if os.environ.get("LEFTHOOK_MESSAGE") == "1":
        message = _hook_message(message_file)
    else:
        message = message_text(message_file)
    parents, tree = pending(repo)
    return judged(repo, tree, author_email(repo), parents, message)


def _check_message(message_file: str) -> int:
    """Judge one commit message file: rc 0 clean, 1 findings, 2 when it cannot judge."""
    try:
        findings = _message_findings(message_file)
    except JudgeError as err:
        sys.stderr.write(f"{err}\n")
        return 2
    except (OSError, subprocess.TimeoutExpired) as err:
        sys.stderr.write(f"{message_file}: the judge could not run: {err}\n")
        return 2
    if findings:
        for finding in findings:
            sys.stderr.write(f"{finding}\n")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for commit message judging."""
    parser = argparse.ArgumentParser(
        description="Judge hook and PR sign-offs and credit (ADR-0074, ADR-0095, ADR-0129)."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser("check", help="Judge a single message file")
    check_parser.add_argument("message_file", help="Path to commit message file")
    range_parser = subparsers.add_parser("range", help="Judge PR author sign-offs and credit")
    start = range_parser.add_mutually_exclusive_group(required=True)
    start.add_argument("--base", help="Excluded base commit")
    start.add_argument("--merge", help="Pull-request merge commit")
    end = range_parser.add_mutually_exclusive_group(required=True)
    end.add_argument("--head", help="Included head commit")
    end.add_argument("--expect-head", help="Expected second parent of the merge")
    subparsers.add_parser("self-test", help="Prove the PR judge on planted commits")

    args = parser.parse_args(argv)
    if args.command == "range" and (args.merge is None) != (args.expect_head is None):
        range_parser.error("use --base with --head, or --merge with --expect-head")
    if args.command == "check":
        return _check_message(args.message_file)
    try:
        refusal = below_floor(tuple(sys.version_info))
        if refusal is not None:
            raise JudgeError(refusal)
        if args.command == "self-test":
            return self_test()
        base, head = (
            merge_parents(Path.cwd(), args.merge, args.expect_head)
            if args.merge is not None
            else (args.base, args.head)
        )
        return check_range(base, head)
    except (JudgeError, OSError, subprocess.TimeoutExpired) as err:
        sys.stderr.write(f"the sign-off judge could not run: {err}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
