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
Shell lines under actions/, hooks/, templates/, tools/, .config/ and .github/
fail when an unquoted or double-quoted `$` follows `--` in a git command under
the same rule. The shell lexer keeps quoting: only unquoted operators split
commands or start redirects, a redirect drops only its target, and a comment
starts at an unquoted `#` that begins a word. A line it cannot tokenize fails.
The scan can miss argument lists built in steps, helpers named any other way,
constants bound to names, a subcommand held in a variable, and shell commands
split across lines, and backquote substitutions. `$(...)` bodies are scanned
as commands of their own, with a bounded queue.
"""

import ast
import re
import sys
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import ROOT

PY_DIRS = ("tools", "tests", ".config", "hooks", "apps", "actions")
SHELL_DIRS = ("actions", "hooks", "templates", "tools", ".config", ".github")
SHELL_SUFFIXES = {".sh", ".yml", ".yaml"}
HELPER = re.compile(r"(?:^|_)git$")
OPTION = "--literal-pathspecs"
# Options after which git no longer reads paths literally: the negation, and
# the other magic settings git refuses next to literal (fail closed).
UNSET = {"--no-literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs"}
GLOBAL_WITH_ARGUMENT = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
SHELL_TOKEN = re.compile(
    r"""(?P<space>\s+)
    |(?P<redirect>&?[<>]+[&|]?)
    |(?P<op>[;&|()]+)
    |(?P<hash>\#)
    |(?P<single>'[^']*')
    |(?P<double>"(?:[^"\\]|\\.)*")
    |(?P<escape>\\.?)
    |(?P<plain>[^\s;&|()<>'"\\\#]+)""",
    re.VERBOSE,
)
# Inside double quotes a backslash escapes only these characters.
DOUBLE_ESCAPES = set('$`"\\\n')
MAX_SUBSTITUTIONS = 64
# A `#` after one of these starts a comment.
WORD_ENDS = set(" \t;&|()<>")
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


def _literal_at_subcommand(words: list[str | None]) -> bool:
    """Whether literal pathspecs hold once git has read its global options.

    The last of `--literal-pathspecs` and an UNSET option wins. None stands for a
    value the scan cannot read (a helper's root, a starred list); it is skipped,
    so a subcommand held in a variable can hide a later option.
    """
    literal = False
    skip = False
    for index, word in enumerate(words):
        if skip:
            skip = False
        elif word is None or (index == 0 and word == "git"):
            continue
        elif word in {OPTION, *UNSET}:
            literal = word == OPTION
        elif word in GLOBAL_WITH_ARGUMENT:
            skip = True
        elif not word.startswith("-"):
            break
    return literal


def _word(node: ast.expr) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def python_findings(source: str) -> list[int]:
    """Lines of git argument lists that pass a magic-readable path after `--`."""
    lines = []
    for elts in _argument_lists(ast.parse(source)):
        ends = [index for index, node in enumerate(elts) if _is_const(node, "--")]
        if not ends:
            continue
        head, paths = elts[: ends[0]], elts[ends[0] + 1 :]
        if _literal_at_subcommand([_word(node) for node in head]):
            continue
        lines.extend(node.lineno for node in paths if not _literal_path(node))
    return sorted(set(lines))


class Word(NamedTuple):
    """One shell word or operator; `expands` marks an unquoted or double-quoted `$`."""

    text: str
    expands: bool = False
    operator: bool = False
    redirect: bool = False


def _double(inner: str) -> tuple[str, bool]:
    """Text and expansion of a double-quoted body, taking escape pairs first."""
    text = []
    expands = False
    escaped = False
    for char in inner:
        if escaped:
            text.append(char if char in DOUBLE_ESCAPES else "\\" + char)
            escaped = False
        elif char == "\\":
            escaped = True
        else:
            expands = expands or char == "$"
            text.append(char)
    return "".join(text), expands


def substitutions(line: str) -> list[str]:
    """Bodies of the outermost `$(...)` in a line, read with a stack of quote contexts.

    A comment ends the scan as it ends the line. An unclosed substitution raises
    ValueError, which fails the line; an unclosed quote is left to the lexer.
    """
    bodies: list[str] = []
    stack: list[str] = []
    start = 0
    skip = False  # take the next character as is: after a backslash or the `$` of `$(`
    boundary = True  # the previous character ended a word: line start, or unescaped WORD_ENDS
    opener = -1  # index of the `(` in the latest `$(`, which ends a word
    for index, char in enumerate(line):
        top = stack[-1] if stack else ""
        word_start, boundary = boundary, (char in WORD_ENDS and not skip) or index == opener
        if skip:
            skip = False
        elif top == "'":
            if char == "'":
                stack.pop()
        elif char == "\\":
            skip = True
        elif char == "#" and top != '"' and word_start:
            break
        elif char == "$" and line.startswith("$(", index):
            start = index + 2 if "sub" not in stack else start
            stack.append("sub")
            skip, opener = True, index + 1
        elif top == '"':
            if char == '"':
                stack.pop()
        elif char in "'\"(":
            stack.append(char)
        elif char == ")" and top in {"sub", "("}:
            stack.pop()
            if top == "sub" and "sub" not in stack:
                bodies.append(line[start:index])
    if "sub" in stack:
        raise ValueError("unclosed command substitution")
    return bodies


class _Lexer:
    """Split one shell line into words and operators, keeping what quoting hides."""

    def __init__(self) -> None:
        self.words: list[Word] = []
        self.text: list[str] = []
        self.started = False
        self.expands = False
        self.quoted = False

    def flush(self) -> None:
        if self.started:
            self.words.append(Word("".join(self.text), self.expands))
        self.text, self.started, self.expands, self.quoted = [], False, False, False

    def add(self, text: str, expands: bool = False, quoted: bool = False) -> None:
        self.text.append(text)
        self.started = True
        self.expands = self.expands or expands
        self.quoted = self.quoted or quoted

    def operator(self, text: str, redirect: bool = False) -> None:
        """An fd number written right before a redirect belongs to the operator."""
        fd = self.started and not self.quoted and "".join(self.text).isdigit()
        if fd and redirect:
            self.text, self.started, self.expands = [], False, False
        self.flush()
        self.words.append(Word(text, operator=True, redirect=redirect))

    def piece(self, kind: str, text: str) -> bool:
        """Take one matched piece; False ends the line at a comment."""
        if kind == "hash" and not self.started:
            return False
        if kind == "space":
            self.flush()
        elif kind in {"op", "redirect"}:
            self.operator(text, kind == "redirect")
        elif kind == "single":
            self.add(text[1:-1], quoted=True)
        elif kind == "double":
            self.add(*_double(text[1:-1]), quoted=True)
        elif kind == "escape":
            self.add(text[1:], quoted=True)
        else:
            self.add(text, "$" in text)
        return True


def shell_words(line: str) -> list[Word]:
    """Words and operators of one shell line; an unterminated quote raises ValueError."""
    lexer = _Lexer()
    position = 0
    for _ in range(len(line)):
        if position >= len(line):
            break
        match = SHELL_TOKEN.match(line, position)
        if match is None:
            raise ValueError(f"unterminated quote at column {position}")
        if not lexer.piece(match.lastgroup or "", match.group()):
            break
        position = match.end()
    lexer.flush()
    return lexer.words


def _commands(words: list[Word]) -> list[list[Word]]:
    """Arguments of each command: split at control operators, drop redirects and targets."""
    commands: list[list[Word]] = [[]]
    target = False
    for word in words:
        if target and not word.operator:
            target = False
        elif word.redirect:
            target = True
        elif word.operator:
            commands.append([])
        else:
            commands[-1].append(word)
    return commands


def _shell_finding(words: list[Word]) -> bool:
    """A git command whose words after `--` expand a variable while magic stays on."""
    texts = [word.text for word in words]
    starts = [i for i, text in enumerate(texts) if text == "git" or text.endswith("/git")]
    if not starts or "--" not in texts[starts[0] :]:
        return False
    end = texts.index("--", starts[0])
    if _literal_at_subcommand(["git", *texts[starts[0] + 1 : end]]):
        return False
    return any(word.expands for word in words[end + 1 :])


def shell_findings(text: str) -> list[int]:
    """Lines where a shell git call expands a variable after `--`; unparsable lines fail."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if all(part in line for part in ("git", "--", "$")) and _line_finding(line):
            found.append(number)
    return found


def _line_finding(line: str) -> bool:
    """Scan a line and every command substitution in it; unparsable text fails."""
    queue = [line]
    for _ in range(MAX_SUBSTITUTIONS):
        if not queue:
            return False
        code = queue.pop()
        try:
            commands = _commands(shell_words(code))
            queue.extend(substitutions(code))
        except ValueError:
            return True
        if any(_shell_finding(words) for words in commands):
            return True
    return bool(queue)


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
        pytest.param('git -C "${root#prefix}" add -- "$path"', [1], id="planted-hash-in-expansion"),
        pytest.param('git -C ${root#prefix} add -- "$path"', [1], id="planted-unquoted-hash"),
        pytest.param(
            'git add -- "$path" # --literal-pathspecs', [1], id="planted-option-in-comment"
        ),
        pytest.param(
            'git --literal-pathspecs status; git add -- "$path"',
            [1],
            id="planted-option-other-command",
        ),
        pytest.param(
            'git add --literal-pathspecs -- "$path"', [1], id="planted-option-after-subcommand"
        ),
        pytest.param('git -C "$d" --literal-pathspecs add -- "$path"', [], id="option-after-c"),
        pytest.param('/usr/bin/git add -- "$path"', [1], id="planted-absolute-git"),
        pytest.param('git add -- "$path', [1], id="planted-unparsable"),
        pytest.param(
            'git --literal-pathspecs --no-literal-pathspecs add -- "$path"',
            [1],
            id="planted-option-negated",
        ),
        pytest.param(
            'git --no-literal-pathspecs --literal-pathspecs add -- "$path"',
            [],
            id="option-last-wins",
        ),
        pytest.param('true;# git add -- "$path"', [], id="comment-after-operator"),
        pytest.param("true;# it's git add -- $x", [], id="comment-after-operator-apostrophe"),
        pytest.param('git add -- ";" "$path"', [1], id="planted-quoted-semicolon"),
        pytest.param('git add -- \\; "$path"', [1], id="planted-escaped-semicolon"),
        pytest.param('git add -- ">" "$path"', [1], id="planted-quoted-redirect"),
        pytest.param('git add -- > "$out" "$path"', [1], id="planted-argument-after-redirect"),
        pytest.param('git add -- "$path" 2>/dev/null', [1], id="planted-fd-redirect"),
        pytest.param("git add -- '$path'", [], id="single-quoted-dollar"),
        pytest.param('git add -- "\\$path"', [], id="escaped-dollar"),
        pytest.param('git add -- "a#$b"', [1], id="planted-hash-inside-word"),
        pytest.param(
            'git --literal-pathspecs status;>/dev/null git add -- "$x"',
            [1],
            id="planted-redirect-after-separator",
        ),
        pytest.param('git add -- fixed ;>/dev/null echo "$y"', [], id="separator-before-redirect"),
        pytest.param('git add -- "\\\\$x"', [1], id="planted-escaped-backslash-dollar"),
        pytest.param('echo "$(git add -- "$x")"', [1], id="planted-quoted-substitution"),
        pytest.param('echo $(git add -- "$x")', [1], id="planted-substitution"),
        pytest.param('echo "$(echo "$(git add -- "$x")")"', [1], id="planted-nested-substitution"),
        pytest.param(
            'echo "$(git --literal-pathspecs add -- "$x")"', [], id="substitution-with-option"
        ),
        pytest.param("echo '$(git add -- $x)'", [], id="single-quoted-substitution"),
        pytest.param('echo "$(git add -- "$x""', [1], id="planted-unclosed-substitution"),
        pytest.param('git add -- "$x" &>/dev/null', [1], id="planted-and-redirect"),
        pytest.param('# $(git add -- "$x")', [], id="comment-substitution"),
        pytest.param('echo ok # $(git add -- "$x")', [], id="trailing-comment-substitution"),
        pytest.param('echo ok;# $(git add -- "$x")', [], id="operator-comment-substitution"),
        pytest.param('echo "# $(git add -- "$x")"', [1], id="planted-hash-in-quoted-text"),
        pytest.param('echo a\\ #"$(git add -- $x)"', [1], id="planted-escaped-space-hash"),
        pytest.param('echo "$(# git add -- $x)"', [1], id="planted-comment-after-opener"),
        pytest.param('echo a\\\\ #"$(git add -- $x)"', [], id="escaped-backslash-space-comment"),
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


@pytest.mark.parametrize(("bound", "expected"), [(1, True), (2, False), (3, False)])
def test_substitution_bound(monkeypatch, bound: int, expected: bool) -> None:
    """Boundary: the scan fails only when the bound leaves a substitution unscanned."""
    monkeypatch.setattr(sys.modules[__name__], "MAX_SUBSTITUTIONS", bound)
    assert _line_finding("echo $(echo ok)") is expected
