# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Refuse git calls that pass a path after `--` without literal pathspecs.

`--` ends option parsing, but git still reads pathspec magic in each path, so
`:(literal)planted.txt` names `planted.txt`. In PR 231 a fixture relied on `--`
alone, and the reply assumed `--` turned magic off. A Python git argument list
passes only when every path after `--` is a constant without a leading colon,
an f-string that opens with `:(literal)`, or the list holds the
`--literal-pathspecs` option among its global options, not undone by a later
`--no-literal-pathspecs`. A git argument list is a list or tuple literal that
starts with "git", or the arguments of a call to `git` or a `*_git` helper.
The scan can miss argument lists built in steps, helpers named any other way,
constants bound to names, and a subcommand held in a variable.

Shell scripts and workflow run steps are out of scope: telling a path after
`--` from quoting, comments, redirects and substitutions takes a full shell
parser, which belongs to a maintained tool, not this test (DECISION
horistes-pr332-shell-scope). No shell git call in the tree passes a `$` path
after `--` today; one that does reopens the question.
"""

import ast
import re
from pathlib import Path

import ciwf
import pytest
from conftest import ROOT

PY_DIRS = ("tools", "tests", ".config", "hooks", "apps", "actions")
HELPER = re.compile(r"(?:^|_)git$")
OPTION = "--literal-pathspecs"
UNREAD = object()  # one argument the scan cannot read; equals no real argument
STARRED = object()  # a starred list of any length
# Options after which git no longer reads paths literally: the negation, and
# the other magic settings git refuses next to literal (fail closed).
UNSET = {"--no-literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs"}
GLOBAL_WITH_ARGUMENT = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
MAX_FILES = 2000
MAX_FINDINGS = 20


def _name(func: ast.expr) -> str:
    """Name a called function or method, empty for other callables."""
    match func:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
    return ""


def _argument_lists(tree: ast.AST) -> list[list[ast.expr]]:
    """Every list, tuple or call argument sequence that reaches git."""
    found = []
    for node in ast.walk(tree):
        match node:
            case ast.List(elts=elts) | ast.Tuple(elts=elts) if elts and _is_const(elts[0], "git"):
                found.append(elts)
            case ast.Call(func=func, args=args) if HELPER.search(_name(func)):
                found.append(args)
    return found


def _is_const(node: ast.expr, value: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def _literal_path(node: ast.expr) -> bool:
    """A path git cannot read as magic."""
    match node:
        case ast.Constant(value=str(value)):
            return not value.startswith(":")
        case ast.JoinedStr(values=[ast.Constant(value=str(head)), *_]):
            return head.startswith(":(literal)")
    return False


def _literal_at_subcommand(words: list[object]) -> bool:
    """Whether literal pathspecs hold once git has read its global options.

    The last of `--literal-pathspecs` and an UNSET option wins. UNREAD stands for
    one value the scan cannot read (a helper's root, a call), STARRED for a starred
    list of any length. Helpers differ in whether a root comes first, so an unread
    first argument is not skipped as a receiver: pass paths with a `:(literal)`
    prefix to such helpers. As the value of an option that takes one, UNREAD is
    one word and harmless.
    Anywhere else either may be an option, or an option that takes the next word,
    so the positions after it are unknown and the scan fails closed. A subcommand
    held in a variable after a readable head still hides a later option.
    """
    literal = False
    skip = False
    for index, word in enumerate(words):
        if index == 0 and word == "git":
            continue
        if word is STARRED or (word is UNREAD and not skip):
            return False
        if skip:
            skip = False
        elif word in {OPTION, *UNSET}:
            literal = word == OPTION
        elif word in GLOBAL_WITH_ARGUMENT:
            skip = True
        elif not str(word).startswith("-"):
            break
    return literal


def _word(node: ast.expr) -> object:
    """A constant string as itself, a starred list as STARRED, anything else as UNREAD."""
    if isinstance(node, ast.Starred):
        return STARRED
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return UNREAD


def _separator(words: list[object]) -> int | None:
    """Index of the `--` that ends the options, skipping a global option's value.

    Among the global options a `--` after `-C` and the like is that option's
    value (a directory named `--`), not the separator.
    """
    skip = False
    in_globals = True
    for index, word in enumerate(words):
        if skip:
            skip = False
        elif word == "--":
            return index
        elif in_globals and word in GLOBAL_WITH_ARGUMENT:
            skip = True
        elif (
            isinstance(word, str)
            and not word.startswith("-")
            and not (index == 0 and word == "git")
        ):
            in_globals = False
    return None


def python_findings(source: str) -> list[int]:
    """Lines of git argument lists that pass a magic-readable path after `--`."""
    lines = []
    for elts in _argument_lists(ast.parse(source)):
        words = [_word(node) for node in elts]
        end = _separator(words)
        if end is None:
            continue
        paths = elts[end + 1 :]
        if _literal_at_subcommand(words[:end]):
            continue
        lines.extend(node.lineno for node in paths if not _literal_path(node))
    return sorted(set(lines))


def _files(dirs: tuple[str, ...], suffixes: set[str]) -> list[Path]:
    files = [
        path
        for top in dirs
        for path in sorted((ROOT / top).rglob("*"))
        if path.suffix in suffixes and path.is_file() and ".venv" not in path.parts
    ]
    assert len(files) <= MAX_FILES, f"scan bound {MAX_FILES} exceeded: {len(files)} files"
    return files


PR_231_FIXTURE = """
subprocess.run(
    [
        "git", "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard",
        "--directory", "--no-empty-directory", "--", *sorted(new),
    ],
    timeout=30,
)
"""


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(PR_231_FIXTURE, [5], id="planted-pr-231-root-guard"),
        pytest.param(
            '_git(root, "ls-tree", "--name-only", oid, "--", path)\n', [1], id="planted-anchors"
        ),
        pytest.param('tree.git("add", "--", *names)\n', [1], id="planted-helper-starred"),
        pytest.param('["git", "add", "--", ":(glob)*.py"]\n', [1], id="planted-magic-constant"),
        pytest.param('["git", "add", "--", f":(glob){x}"]\n', [1], id="planted-magic-fstring"),
        pytest.param(
            '["git", "--literal-pathspecs", "ls-files", "--", *sorted(new)]\n', [], id="option"
        ),
        pytest.param(
            'tree.git("--literal-pathspecs", "ls-tree", "--", p)\n', [], id="helper-option"
        ),
        pytest.param(
            '_git(root, "--literal-pathspecs", "ls-tree", "--", p)\n',
            [1],
            id="planted-helper-root-unread",
        ),
        pytest.param(
            'tree.git(flag, "--literal-pathspecs", "add", "--", p)\n',
            [1],
            id="planted-helper-unread-first",
        ),
        pytest.param(
            '_git(root, "ls-tree", "--", f":(literal){p}")\n', [], id="helper-root-literal-prefix"
        ),
        pytest.param('["git", "ls-files", "--", f":(literal){name}"]\n', [], id="literal-prefix"),
        pytest.param('tree.git("add", "--", "tools/a.py")\n', [], id="plain-constant"),
        pytest.param('["git", "status", "--porcelain"]\n', [], id="no-separator"),
        pytest.param('["rm", "-f", "--", path]\n', [], id="not-git"),
        pytest.param('_gitdir(path, "--", x)\n', [], id="other-helper-name"),
        pytest.param('["git", "ls-files", "--"]\n', [], id="boundary-empty-tail"),
        pytest.param(
            '["git", "ls-files", "--", path, "--literal-pathspecs"]\n', [1], id="option-after-dash"
        ),
        pytest.param(
            '["git", "ls-files", "--literal-pathspecs", "--", path]\n',
            [1],
            id="planted-option-after-subcommand",
        ),
        pytest.param(
            '["git", "-C", str(root), "--literal-pathspecs", "add", "--", p]\n',
            [],
            id="option-after-c",
        ),
        pytest.param(
            '["git", "-C", "--literal-pathspecs", "add", "--", p]\n', [1], id="option-as-c-argument"
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "--no-literal-pathspecs", "add", "--", p]\n',
            [1],
            id="planted-option-negated",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", *opts, "add", "--", p]\n',
            [1],
            id="planted-unread-word-after-option",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "-C", *extra, "add", "--", p]\n',
            [1],
            id="planted-unread-option-value",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "-C", str(root), "add", "--", p]\n',
            [],
            id="readable-call-option-value",
        ),
        pytest.param(
            '["git", *opts, "--literal-pathspecs", "add", "--", p]\n',
            [1],
            id="planted-starred-before-option",
        ),
        pytest.param(
            '["git", flag, "--literal-pathspecs", "add", "--", p]\n',
            [1],
            id="planted-unread-word-before-option",
        ),
        pytest.param(
            '["git", "--namespace", *extra, "--literal-pathspecs", "add", "--", p]\n',
            [1],
            id="planted-starred-shifts-option",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "--namespace", "*", "add", "--", p]\n',
            [],
            id="constant-star-option-value",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "-C", "--", "--no-literal-pathspecs",'
            ' "add", "--", p]\n',
            [1],
            id="planted-separator-as-option-value",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "-C", "--", "add", "--", p]\n',
            [],
            id="separator-as-option-value-literal",
        ),
    ],
)
def test_python_scanner(source: str, expected: list[int]) -> None:
    """Planted, positive and boundary cases for the Python scan."""
    assert python_findings(source) == expected


def test_tree_passes_paths_literally() -> None:
    """Every git call in the tree passes paths after `--` literally."""
    findings = []
    for path in _files(PY_DIRS, {".py"}):
        findings += [f"{path.relative_to(ROOT)}:{n}" for n in python_findings(path.read_text())]
    assert not findings, (
        f"add {OPTION} before the git subcommand, or a :(literal) prefix: "
        + ", ".join(findings[:MAX_FINDINGS])
    )


@pytest.mark.parametrize(
    "name",
    ["GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"],
)
def test_git_env_drops_inherited_pathspec_settings(monkeypatch, name: str) -> None:
    """Planted: an exported pathspec setting never reaches the `:(literal)` git calls."""
    monkeypatch.setenv(name, "1")
    monkeypatch.setenv("HORISTES_UNRELATED", "kept")
    env = ciwf.git_env()
    assert name not in env
    assert env["HORISTES_UNRELATED"] == "kept"
