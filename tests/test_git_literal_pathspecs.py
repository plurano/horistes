# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Refuse git calls that pass a path after `--` without literal pathspecs.

`--` ends option parsing, but git still reads pathspec magic in each path, so
`:(literal)planted.txt` names `planted.txt`. In PR 231 a fixture relied on `--`
alone, and the reply assumed `--` turned magic off. A Python git argument list
passes only when every path after `--` is a constant without a leading colon,
an f-string that opens with `:(literal)`, or the list holds the
`--literal-pathspecs` option among its global options, not undone by a later
`--no-literal-pathspecs`. Global options are read from an allow-list: an option
the scan does not know, or an argument it cannot read before the subcommand,
may take the next word, so the call fails closed and every `--` after it may
start the paths. With no constant `--`, a starred list may hide one: a
constant or f-string after it that opens with magic other than `:(literal)` is
flagged.
A git argument list is a list or tuple literal that
starts with "git", or the arguments of a call to `git` or a `*_git` helper.
The scan can miss argument lists built in steps, helpers named any other way,
constants bound to names (a `--` held in one included), a subcommand held in a
variable, and a path between a starred list that hides a `--` and a later
constant `--`. It checks that git reads no magic, not that the path is right:
`--literal-pathspecs` with a `:(literal)` path passes, though git then takes
the prefix as part of the file name.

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
# Files with git calls the tree scan must have read, so that it cannot pass on
# an empty or shrunken file list.
ANCHOR_FILES = {
    "tools/anchors.py",
    "actions/regenerate/regenerate.py",
    "tests/conftest.py",
    ".config/lefthook/scripts/common.py",
}
HELPER = re.compile(r"(?:^|_)git$")
OPTION = "--literal-pathspecs"
UNREAD = object()  # one argument the scan cannot read; equals no real argument
STARRED = object()  # a starred list of any length
# Options after which git no longer reads paths literally: the negation, and
# the other magic settings git refuses next to literal (fail closed).
UNSET = {"--no-literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs"}
# Allow-lists from git(1): global options that take the next word as their
# value, and global flags that take none. Any other option fails closed.
GLOBAL_WITH_ARGUMENT = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--attr-source",
}
GLOBAL_FLAGS = {
    "-p",
    "--paginate",
    "-P",
    "--no-pager",
    "--bare",
    "--no-replace-objects",
    "--no-lazy-fetch",
    "--no-optional-locks",
    "--no-advice",
}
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
            return not value.startswith(":") or value.startswith(":(literal)")
        case ast.JoinedStr(values=[ast.Constant(value=str(head)), *_]):
            return head.startswith(":(literal)")
    return False


def _next_separator(words: list[object], start: int) -> int | None:
    """Index of the first `--` at or after start."""
    return next((index for index in range(start, len(words)) if words[index] == "--"), None)


def _known_global(word: object) -> bool:
    """A flag from GLOBAL_FLAGS, or a value option written as one `--name=value` word."""
    return word in GLOBAL_FLAGS or (
        isinstance(word, str) and word.split("=", 1)[0] in GLOBAL_WITH_ARGUMENT and "=" in word
    )


def _walk(words: list[object]) -> tuple[bool, int | None]:
    """Whether literal pathspecs hold at the subcommand, and where the paths start.

    The last of `--literal-pathspecs` and an UNSET option wins. A value option
    from GLOBAL_WITH_ARGUMENT consumes the next word, which may be UNREAD (one
    word) but not STARRED. A starred list, an unread word in option position or
    an option outside the allow-lists may shift what git reads next: the walk
    fails closed, and the first `--` from there on starts the paths. Once the
    subcommand is read, the first `--` after it starts the paths.
    """
    literal = False
    skip = False
    for index, word in enumerate(words):
        if index == 0 and word == "git":
            continue
        if word is STARRED or (word is UNREAD and not skip):
            return False, _next_separator(words, index)
        if skip:
            skip = False
        elif word in {OPTION, *UNSET}:
            literal = word == OPTION
        elif word in GLOBAL_WITH_ARGUMENT:
            skip = True
        elif str(word).startswith("-") and not _known_global(word):
            return False, _next_separator(words, index)
        elif not str(word).startswith("-"):
            return literal, _next_separator(words, index + 1)
    return False, None


def _word(node: ast.expr) -> object:
    """A constant string as itself, a starred list as STARRED, anything else as UNREAD."""
    if isinstance(node, ast.Starred):
        return STARRED
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return UNREAD


def _visible_magic(node: ast.expr) -> bool:
    """A constant or f-string that opens with pathspec magic other than `:(literal)`."""
    head = node.values[0] if isinstance(node, ast.JoinedStr) and node.values else node
    word = _word(head)
    return isinstance(word, str) and word.startswith(":") and not word.startswith(":(literal)")


def _hidden_separator_lines(elts: list[ast.expr], words: list[object]) -> list[int]:
    """With no constant `--`, a starred list may hold one: flag visible magic after it.

    Unread paths there stay unchecked; a pass-through wrapper shows none.
    """
    starred = next((index for index, word in enumerate(words) if word is STARRED), None)
    if starred is None:
        return []
    return [node.lineno for node in elts[starred + 1 :] if _visible_magic(node)]


def python_findings(source: str) -> list[int]:
    """Lines of git argument lists that pass a magic-readable path after `--`."""
    lines = []
    for elts in _argument_lists(ast.parse(source)):
        words = [_word(node) for node in elts]
        literal, end = _walk(words)
        if literal:
            continue
        if end is None:
            lines.extend(_hidden_separator_lines(elts, words))
            continue
        paths = elts[end + 1 :]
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
        pytest.param(
            '["git", *["diff"], "-C", "--", p]\n', [1], id="planted-starred-subcommand-separator"
        ),
        pytest.param(
            '["git", *opts, "add", *["--"], ":(glob)*.py"]\n',
            [1],
            id="planted-starred-separator-magic",
        ),
        pytest.param(
            '["git", "--unknown-global", "add", *["--"], ":(glob)*.py"]\n',
            [1],
            id="planted-unknown-option-starred-separator",
        ),
        pytest.param(
            '["git", *opts, "add", *["--"], ":(literal)a.py"]\n', [], id="starred-separator-literal"
        ),
        pytest.param(
            '["git", *opts, "add", f":(glob){x}"]\n', [1], id="planted-starred-magic-fstring"
        ),
        pytest.param('["git", *opts, "add", f":(literal){x}"]\n', [], id="starred-literal-fstring"),
        pytest.param('["git", *opts, "add", f"{x}:(glob)"]\n', [], id="starred-plain-fstring"),
        pytest.param('["git", *identity, *arguments]\n', [], id="pass-through-wrapper"),
        pytest.param('["git", "add", "--", ":(literal)a.py"]\n', [], id="literal-prefix-constant"),
        pytest.param(
            '["git", "add", "--", ":(glob)*.py"]\n', [1], id="planted-magic-constant-glob"
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "--attr-source", "HEAD",'
            ' "--no-literal-pathspecs", "add", "--", p]\n',
            [1],
            id="planted-attr-source-value",
        ),
        pytest.param(
            '["git", "--literal-pathspecs", "--unknown-global", "add", "--", p]\n',
            [1],
            id="planted-unknown-global-option",
        ),
        pytest.param(
            '["git", "--no-pager", "--literal-pathspecs", "--git-dir=x", "add", "--", p]\n',
            [],
            id="known-flag-and-joined-value",
        ),
    ],
)
def test_python_scanner(source: str, expected: list[int]) -> None:
    """Planted, positive and boundary cases for the Python scan."""
    assert python_findings(source) == expected


def test_tree_passes_paths_literally() -> None:
    """Every git call in the tree passes paths after `--` literally."""
    files = _files(PY_DIRS, {".py"})
    read = {path.relative_to(ROOT).as_posix() for path in files}
    assert read >= ANCHOR_FILES, f"the scan did not read {sorted(ANCHOR_FILES - read)}"
    findings = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        findings += [f"{path.relative_to(ROOT)}:{n}" for n in python_findings(source)]
    assert not findings, (
        f"add {OPTION} before the git subcommand, or a :(literal) prefix to each path "
        "(only the prefix works for a helper that takes another argument first): "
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
