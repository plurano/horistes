# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Refuse git calls that pass a path after `--` without literal pathspecs.

`--` ends option parsing, but git still reads pathspec magic in each path, so
`:(literal)planted.txt` names `planted.txt`. In PR 231 a fixture relied on `--`
alone, and the reply assumed `--` turned magic off. A Python git argument list
passes only when every path after `--` is a constant without a leading colon,
an f-string that opens with `:(literal)`, or the list holds the global
`--literal-pathspecs` option before `--`. A git argument list is a list or tuple
literal that starts with "git", or the arguments of a call to `git` or a
`*_git` helper. Shell lines under actions/, hooks/, templates/, tools/, .config/
and .github/ fail when a `$` expansion follows ` -- ` on a git line without the
option; a `$` after a redirect, pipe, `;` or `&` does not count. The scan can
miss argument lists built in steps, helpers named any other way, constants
bound to names, and shell commands split across lines.
"""

import ast
import re
from pathlib import Path

import pytest
from conftest import ROOT

PY_DIRS = ("tools", "tests", ".config", "hooks", "apps", "actions")
SHELL_DIRS = ("actions", "hooks", "templates", "tools", ".config", ".github")
SHELL_SUFFIXES = {".sh", ".yml", ".yaml"}
HELPER = re.compile(r"(?:^|_)git$")
SHELL_GIT = re.compile(r"(?<![\w-])git\s[^#]*?\s--\s[^#>|;&]*\$")
OPTION = "--literal-pathspecs"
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


def python_findings(source: str) -> list[int]:
    """Lines of git argument lists that pass a magic-readable path after `--`."""
    lines = []
    for elts in _argument_lists(ast.parse(source)):
        ends = [index for index, node in enumerate(elts) if _is_const(node, "--")]
        if not ends:
            continue
        head, paths = elts[: ends[0]], elts[ends[0] + 1 :]
        if any(_is_const(node, OPTION) for node in head):
            continue
        lines.extend(node.lineno for node in paths if not _literal_path(node))
    return sorted(set(lines))


def shell_findings(text: str) -> list[int]:
    """Lines where a shell git call expands a variable after `--`."""
    return [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if not line.lstrip().startswith("#") and SHELL_GIT.search(line) and OPTION not in line
    ]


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
            '_git(root, "--literal-pathspecs", "ls-tree", "--", p)\n', [], id="helper-option"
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
    ],
)
def test_python_scanner(source: str, expected: list[int]) -> None:
    """Planted, positive and boundary cases for the Python scan."""
    assert python_findings(source) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param('git ls-files -- "$path"', [1], id="planted-variable"),
        pytest.param("  run: git add -- ${{ inputs.files }}", [1], id="planted-workflow"),
        pytest.param('git --literal-pathspecs ls-files -- "$path"', [], id="option"),
        pytest.param('git diff "$A...$B" -- \'*.rs\' > "$out"', [], id="constant-tail-redirect"),
        pytest.param('git add -- "$x" > "$out"', [1], id="planted-before-redirect"),
        pytest.param('rm -f -- "$output"', [], id="not-git"),
        pytest.param('# git add -- "$x"', [], id="comment"),
        pytest.param('digit -- "$x"', [], id="word-boundary"),
    ],
)
def test_shell_scanner(line: str, expected: list[int]) -> None:
    """Planted, positive and boundary cases for the shell scan."""
    assert shell_findings(line) == expected


def test_tree_passes_paths_literally() -> None:
    """Every git call in the tree passes paths after `--` literally."""
    findings = []
    for path in _files(PY_DIRS, {".py"}):
        findings += [f"{path.relative_to(ROOT)}:{n}" for n in python_findings(path.read_text())]
    for path in _files(SHELL_DIRS, SHELL_SUFFIXES):
        findings += [f"{path.relative_to(ROOT)}:{n}" for n in shell_findings(path.read_text())]
    assert not findings, (
        f"add {OPTION} before the git subcommand, or a :(literal) prefix: "
        + ", ".join(findings[:MAX_FINDINGS])
    )
