# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check the rendered instructions and shell commands in the README."""

from __future__ import annotations

import re
import shlex
import tomllib
from collections.abc import Iterator
from html import unescape
from pathlib import PurePosixPath
from typing import Protocol, Self

import ciwf
import pins
import render
import yaml
from conftest import ROOT
from markdown import Markdown
from markdown.extensions.toc import run_postprocessors, strip_tags
from markdown.treeprocessors import Treeprocessor
from readme_checks import _section_headings, _visible_source
from readme_examples import (
    ACTIONLINT_LICENCE,
    ADOPTION_LINK,
    ADOPTION_MARKER,
    CHECKOUT_GUIDANCE,
    CHECKOUT_REF,
    COMMIT_COMMAND,
    COMMIT_LEAD,
    COMMIT_MARKER,
    COMMIT_PLACEHOLDER,
    CONTEXT_STEP,
    FULL_COMMIT,
    HEREDOC_OPEN,
    LICENCE_TEMPLATE,
    MAX_LINES,
    PROJECT_REPO,
    VERSION_SETTING,
    Fence,
)


class Element(Protocol):
    """The tree operations used on nodes supplied by Python Markdown."""

    tag: str
    text: str | None

    def __iter__(self) -> Iterator[Self]: ...
    def iter(self, tag: str) -> Iterator[Self]: ...
    def itertext(self) -> Iterator[str]: ...
    def get(self, key: str) -> str | None: ...


class _Document(Treeprocessor):
    """Keep the Markdown tree after inline links and code spans have been resolved."""

    def __init__(self, markdown: str) -> None:
        """Resolve references once across the document, preserving literal fence bodies."""
        md = Markdown()
        super().__init__(md)
        self.blocks: tuple[Element, ...] = ()
        self.fences: dict[str, tuple[str, list[str]]] = {}
        prose, fences = _visible_source(markdown)
        # Reserve NUL for fence positions and exact inline code in the rendered prose.
        prose = [line.replace("\0", "\ufffd") for line in prose]
        # Python Markdown requires ATX headings at the left margin.
        for index, title in _section_headings(prose):
            prose[index] = f"## {title}"
        # Each fence occupies one block so Markdown cannot expand shell tabs.
        for start, lang, body in fences:
            marker = f"\0{start}\0"
            self.fences[marker] = (lang, body)
            prose[start] = f"\n\n{marker}\n\n"
        md.treeprocessors.register(self, "reader", 0)
        md.convert("\n".join(prose))

    def run(self, root: Element) -> None:
        """Retain the tree for inspection after conversion."""
        self.blocks = tuple(root)

    def reader_text(self, node: Element) -> str:
        """Mark exact code spans and visible links to the caller instructions."""
        for code in node.iter("code"):
            if code.text in (COMMIT_COMMAND, VERSION_SETTING):
                code.text = f"\0{code.text}\0"
        text = run_postprocessors("".join(node.itertext()), self.md)
        if any(
            link.get("href") == ADOPTION_LINK and "".join(link.itertext()).strip()
            for link in node.iter("a")
        ):
            text += ADOPTION_MARKER
        return unescape(strip_tags(text))


def _visible_section(markdown: str, heading: str) -> tuple[list[str], list[Fence]] | None:
    """Index the section's prose and fences up to the next h1 or h2."""
    document = _Document(markdown)
    lines: list[str] | None = None
    blocks: list[Fence] = []
    for node in document.blocks:
        if node.tag in ("h1", "h2"):
            if lines is not None:
                break
            if node.tag == "h2" and document.reader_text(node) == heading:
                lines = []
        elif lines is not None and node.text in document.fences:
            blocks.append((len(lines), *document.fences[node.text]))
            lines.append("")
        elif lines is not None and node.tag != "pre":
            lines.append(document.reader_text(node))
    return (lines, blocks) if lines is not None else None


def _can_continue(prefix: str) -> bool:
    """A shell removes a backslash-newline outside single quotes unless escaped."""
    # The candidate backslash was removed. An odd run before it escapes it.
    if (len(prefix) - len(prefix.rstrip("\\"))) % 2:
        return False
    for ending in ("", '"'):
        try:
            shlex.split(prefix + ending)
        except ValueError:
            continue
        return True
    return False


def _logical_shell_commands(
    block_lines: list[str], problems: list[str]
) -> tuple[list[str], list[str]]:
    """Record the context write in command order and preserve its quoted body literally."""
    commands: list[str] = []
    heredoc_lines: list[str] = []
    heredoc_end = ""
    carry = ""
    for raw in block_lines[:MAX_LINES]:
        if heredoc_end:
            if raw == heredoc_end:
                heredoc_end = ""
            else:
                heredoc_lines.append(raw)
            continue
        stripped = raw.strip(" \t")
        if not carry and (not stripped or stripped.startswith("#")):
            continue
        heredoc = HEREDOC_OPEN.match(stripped) if not carry else None
        if heredoc:
            quote, heredoc_end = heredoc.groups()
            if not quote:
                problems.append("write context.toml with a quoted heredoc to prevent expansion")
            commands.append(CONTEXT_STEP)
            continue
        if stripped.endswith("\\") and not raw.endswith("\\"):
            problems.append("shell continuation backslash followed by trailing whitespace")
        line = carry + raw
        if raw.endswith("\\"):
            if _can_continue(line[:-1]):
                carry = line[:-1]
                continue
            problems.append("shell continuation inside a quote or after an escape")
        commands.append(re.sub(r"[ \t]+", " ", line.strip(" \t")))
        carry = ""
    if heredoc_end:
        problems.append("unterminated context.toml heredoc")
    if carry:
        problems.append("unfinished shell continuation")
        commands.append(carry)
    return commands, heredoc_lines


def _toml_key_paths(mapping: dict[str, object]) -> set[str]:
    """Collect one- and two-level dotted key paths without recursion."""
    keys: set[str] = set()
    for top_key, value in list(mapping.items())[:64]:
        if isinstance(value, dict):
            for sub_key in list(value.keys())[:64]:
                keys.add(f"{top_key}.{sub_key}")
        else:
            keys.add(top_key)
    return keys


def _context_agreement_problems(readme_ctx: dict, adoption_ctx: dict, guidance: str) -> list[str]:
    """Check rendered caller fields and shared settings between README and docs/adoption.md."""
    for source, ctx in (("README", readme_ctx), ("docs/adoption.md", adoption_ctx)):
        shared = ctx.get("Shared")
        if not isinstance(shared, dict) or shared.get("Repository") != PROJECT_REPO:
            return [f"{source} must set Shared.Repository to `{PROJECT_REPO}`"]
    problems = _licence_caller_problems(readme_ctx)
    version = readme_ctx["Shared"].get("Version")
    if f'Keep \0Version = "{version}"\0 for this checkout' not in guidance:
        problems.append(f"README context.toml and 'Keep `{VERSION_SETTING}`' must agree")
    for field in ("RunnerTag", "RequiredChecks"):
        if readme_ctx.get(field) != adoption_ctx.get(field):
            problems.append(f"README {field} differs from docs/adoption.md Caller templates")
    return problems


def _context_problems(
    heredoc_lines: list[str], adoption_blocks: list[Fence], guidance: str
) -> list[str]:
    """Check the context against the adoption example and the visible version instruction."""
    if not heredoc_lines:
        return ["README `Use a workflow` does not create `context.toml` for a fresh checkout"]
    example = next((body for _, lang, body in adoption_blocks if lang == "toml"), None)
    if example is None:
        return ["docs/adoption.md `Caller templates` holds no `toml` context example"]
    try:
        readme_ctx = tomllib.loads("\n".join(heredoc_lines))
        adoption_ctx = tomllib.loads("\n".join(example))
    except tomllib.TOMLDecodeError as err:
        return [f"context.toml example is not valid TOML: {err}"]
    if _toml_key_paths(readme_ctx) != _toml_key_paths(adoption_ctx):
        return ["README context.toml fields differ from docs/adoption.md Caller templates"]
    return _context_agreement_problems(readme_ctx, adoption_ctx, guidance)


def _licence_caller_problems(readme_ctx: dict) -> list[str]:
    """Apply the documented commit edit and check the rendered licence target and pin comment."""
    shared = readme_ctx["Shared"]
    if shared["Commit"] != COMMIT_PLACEHOLDER:
        return ["README does not hold a full commit placeholder for the documented edit"]
    shared["Commit"] = render.SAMPLE["Shared"]["Commit"]
    if not FULL_COMMIT.fullmatch(str(shared["Commit"])):
        return ["README context.toml does not hold a full commit after the documented edit"]
    template = (ROOT / LICENCE_TEMPLATE).read_text(encoding="utf-8")
    try:
        rendered = render.render(template, readme_ctx, LICENCE_TEMPLATE)
        top = ciwf.node_pairs(yaml.compose(rendered, Loader=ciwf.StrictLoader))
        job = pins._below(pins._below(top, "jobs"), "licence")
        call = pins._call(job, True, rendered.splitlines())
        comment = call.comment if call else None
        ref = (comment or "").strip()
        caller = ciwf.loads(rendered, LICENCE_TEMPLATE)
    except (ciwf.ReadError, yaml.YAMLError) as err:
        return [f"README context.toml does not render the caller: {err}"]
    expected = f"{PROJECT_REPO}/.github/workflows/licence.yml@{shared['Commit']}"
    match caller:
        case {"jobs": {"licence": {"uses": uses}}} if uses == expected:
            if not pins._bare_ref(ref):
                return ["README licence job version comment must name one bare ref"]
            if ref != CHECKOUT_REF:
                return [f"README licence job version comment must match checkout `{CHECKOUT_REF}`"]
            return []
    return [f"README licence job must call `{expected}`"]


def _same_file(path: str, expected: str) -> bool:
    """Allow redundant ./ and slashes, but keep directory-only suffixes invalid."""
    return not path.endswith(("/", "/.")) and PurePosixPath(path) == PurePosixPath(expected)


def _render_argument_problems(tokens: list[str]) -> list[str]:
    """Require each documented path option once, in either order."""
    args = []
    for token in tokens:
        args.extend(token.split("=", 1) if token.startswith("--") else [token])
    if len(args) != 4:
        return [
            (
                f"render needs exactly `--template {LICENCE_TEMPLATE}` and `--context "
                "context.toml` before `> licence-check.yml`"
            )
        ]
    if args[0] == "--context":
        args = args[2:] + args[:2]
    if args[0] != "--template" or not _same_file(args[1], LICENCE_TEMPLATE):
        return [f"render must use `--template {LICENCE_TEMPLATE}`"]
    if args[2] != "--context" or not _same_file(args[3], "context.toml"):
        return ["render must use `--context context.toml`"]
    return []


def _caller_redirect(target: str) -> bool:
    """Read one shell word, then allow a comment only at the next word boundary."""
    lexer = shlex.shlex(target, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    output = lexer.get_token()
    remainder = lexer.instream.read().lstrip(" \t")
    return (
        output is not None
        and _same_file(output, "licence-check.yml")
        and (not remainder or remainder.startswith("#"))
    )


def _render_command_problems(step: str) -> list[str]:
    """Split at the literal redirect before shell tokenisation discards quotes and escapes."""
    command, _, target = step.partition(">")
    try:
        tokens = shlex.split(command)
        valid_redirect = _caller_redirect(target)
    except ValueError:
        return ["invalid quoting in render command or `> licence-check.yml`"]
    if not valid_redirect:
        return ["render must end with exactly one `> licence-check.yml`"]
    if tokens[:3] != [".venv/bin/python", "tools/render.py", "render"]:
        return ["README must render the caller with tools/render.py"]
    return _render_argument_problems(tokens[3:])


def _install_and_render_problems(commands: list[str]) -> list[str]:
    """Validate the shared command sequence independently of its shell spelling."""
    if len(commands) != 2 or commands[0] != "make tools":
        return ["README must run `make tools` and render the caller once"]
    return _render_command_problems(commands[1])


def _context_write_problems(steps: list[str]) -> list[str]:
    """Require one context write before any command that could read it."""
    if steps.count(CONTEXT_STEP) != 1:
        return ["README must write `context.toml` exactly once"]
    write = steps.index(CONTEXT_STEP)
    if any(step != "make tools" for step in steps[:write]):
        return ["README reads `context.toml` before it writes it"]
    return []


def _shell_steps(
    blocks: list[Fence], problems: list[str]
) -> tuple[list[str], list[str], slice, int | None]:
    """Collect commands, context, edit window and the first tool installation fence."""
    steps: list[str] = []
    heredoc_body: list[str] = []
    after_write = 0
    install_at = None
    render_at = None
    for start, lang, lines in blocks:
        if lang not in ("sh", "bash", "shell"):
            continue
        commands, body = _logical_shell_commands(lines, problems)
        if install_at is None and "make tools" in commands:
            install_at = start
        if CONTEXT_STEP in commands:
            after_write = start + 1
        if render_at is None and any(cmd not in (CONTEXT_STEP, "make tools") for cmd in commands):
            render_at = start
        steps.extend(commands)
        heredoc_body.extend(body)
    return steps, heredoc_body, slice(after_write, render_at), install_at


def _prerequisite_problems(
    lines: list[str], first_fence: int, guidance: str, install_at: int | None
) -> list[str]:
    """Context edits belong between creation and rendering. Actionlint setup can follow."""
    prose = " ".join(lines)
    before = " ".join(lines[:first_fence])
    before_install = " ".join(lines[:install_at])
    problems: list[str] = []
    if not re.search(r"\bPython 3\.12\b", before_install) or ADOPTION_MARKER not in before_install:
        problems.append("Name Python 3.12 and link the adoption guide before make tools")
    if CHECKOUT_GUIDANCE.replace("`", "") not in before:
        problems.append("README must identify the Horistes checkout before writing context.toml")
    if "Before rendering, edit context.toml" not in guidance:
        problems.append("README must explain the `context.toml` edit between creation and render")
    if COMMIT_LEAD.replace("`", "") + COMMIT_MARKER not in guidance:
        problems.append("README must explain commit replacement between creation and render")
    if "Set DefaultBranch to your default branch" not in guidance:
        problems.append("README must explain `DefaultBranch` between creation and render")
    if not all(
        term in prose
        for term in (
            "shared workflow check",
            "add ubuntu-26.04 to self-hosted-runner.labels",
            ".github/actionlint.yaml",
        )
    ):
        problems.append("README must explain the actionlint runner declaration")
    if ACTIONLINT_LICENCE.replace("\n", " ").replace("`", "") not in prose:
        problems.append("README must explain licence coverage for a new actionlint configuration")
    return problems


def start_command_problems(readme_text: str, adoption_text: str) -> list[str]:
    """Verify that README start commands run from a fresh checkout and match docs/adoption.md."""
    readme_sec = _visible_section(readme_text, "Use a workflow")
    adoption_sec = _visible_section(adoption_text, "Caller templates")
    if readme_sec is None:
        return ["README lacks `## Use a workflow`"]
    if adoption_sec is None:
        return ["docs/adoption.md lacks `## Caller templates`"]
    problems: list[str] = []
    prose, readme_blocks = readme_sec
    _, adoption_blocks = adoption_sec
    readme_steps, heredoc_body, edit_lines, install_at = _shell_steps(readme_blocks, problems)
    adoption_cmds, _, _, _ = _shell_steps(adoption_blocks, problems)
    first_fence = readme_blocks[0][0] if readme_blocks else len(prose)
    guidance = " ".join(prose[edit_lines])
    problems.extend(_prerequisite_problems(prose, first_fence, guidance, install_at))
    problems.extend(_context_write_problems(readme_steps))
    problems.extend(_context_problems(heredoc_body, adoption_blocks, guidance))
    readme_cmds = [step for step in readme_steps if step != CONTEXT_STEP]
    command_issues = _install_and_render_problems(readme_cmds)
    problems.extend(command_issues)
    if not readme_cmds or not adoption_cmds:
        return [*problems, "README or docs/adoption.md holds no start shell commands"]
    if readme_cmds != adoption_cmds and (
        command_issues or _install_and_render_problems(adoption_cmds)
    ):
        problems.append(
            f"start commands differ: README has {readme_cmds!r}, "
            f"docs/adoption.md has {adoption_cmds!r}"
        )
    if readme_cmds[0] != "make tools":
        problems.append("start commands do not run `make tools` before `.venv/bin/python`")
    return problems
