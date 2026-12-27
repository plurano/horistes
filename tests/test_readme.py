# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Checks on README.md against the shared README presentation standard."""

from __future__ import annotations

import re
import tomllib
import urllib.parse
from collections.abc import Callable
from pathlib import Path

import ciwf
import pytest
import render
from conftest import ROOT

MAX_LINES = 4096
MAX_NODE_LINE_CHARS = 35
GFM_NEWLINE = re.compile(r"\r\n|\r|\n")
FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})([^\n]*)$")
GROUP_COMMENT = re.compile(r"^<!--\s*(\d+)\s+(.+?)\s*-->$")
BADGE_LINE = re.compile(r"^\[!\[[^\]]*\]\(([^)\s]+)\)\]\(([^)\s]+)\)$")
WORKFLOW_STATUS_URL = re.compile(
    r"^https://img\.shields\.io/github/actions/workflow/status/"
    r"([^/]+/[^/]+)/([^/?#]+)(?:\?.*)?$"
)
WORKFLOW_LINK_URL = re.compile(r"^https://github\.com/([^/]+/[^/]+)/actions/workflows/([^/?#]+)$")
NODE_LABEL = re.compile(r'\b([A-Za-z_][A-Za-z0-9_]*)\["([^"]+)"\](?::::([A-Za-z_][A-Za-z0-9_]*))?')
HEREDOC_OPEN = re.compile(r"^cat\s*>\s*context\.toml\s*<<('?)([A-Za-z0-9_]+)\1$")
HEAD_EXPRESSION = "$(git rev-parse HEAD)"
CONTEXT_STEP = "write context.toml"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
LICENCE_TEMPLATE = "templates/callers/licence.yml.tmpl"

BADGE_GROUPS: dict[int, str] = {
    1: "release/version",
    2: "CI/build",
    3: "security/scorecard",
    4: "standards",
    5: "licence",
    6: "support",
}
MERMAID_INIT = (
    "%%{init: {'theme': 'base', 'themeVariables': {"
    "'fontFamily': 'ui-sans-serif, Segoe UI, Helvetica, Arial, sans-serif', "
    "'fontSize': '15px', 'primaryColor': '#111a35', 'primaryTextColor': '#e2e8f0', "
    "'primaryBorderColor': '#3b82f6', 'lineColor': '#3b82f6', "
    "'edgeLabelBackground': '#111a35', 'tertiaryColor': '#0b1020'}}}%%"
)
REQUIRED_CLASSDEFS: tuple[str, ...] = (
    "classDef input fill:#0b1020,stroke:#06b6d4,stroke-width:2px,color:#e2e8f0",
    "classDef step fill:#111a35,stroke:#3b82f6,stroke-width:2px,color:#e2e8f0",
    "classDef decide fill:#111a35,stroke:#8b5cf6,stroke-width:2px,color:#e2e8f0",
)
WHAT_TERMS: tuple[str, ...] = ("workflow", "caller", "renovate", "action")
WHOM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bfor\s+(?:the\s+)?(?:plurano|github|repositories|projects)\b", re.IGNORECASE),
    re.compile(r"\bshared\s+by\s+(?:plurano|github|repositories)\b", re.IGNORECASE),
)
GOVERNANCE_START = "<!-- praetor:readme-governance:start -->"

RENDER_COMMAND = (
    ".venv/bin/python tools/render.py render \\\n"
    "  --template templates/callers/licence.yml.tmpl \\\n"
    "  --context context.toml > licence-check.yml"
)
TITLE = "# Horistes"

GOOD_README = f"""\
<div align="center">

  {TITLE}

  <!-- badge block: one group, fixed order -->
  <!-- 1 release/version -->
  [![Release](https://img.shields.io/github/v/release/plurano/horistes?style=for-the-badge&labelColor=111a35&color=3b82f6&label=release)](https://github.com/plurano/horistes/releases)
  <!-- 2 CI/build -->
  [![Verification gate](https://img.shields.io/github/actions/workflow/status/plurano/horistes/ci.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Verification%20gate)](https://github.com/plurano/horistes/actions/workflows/ci.yml)
  <!-- 3 security/scorecard -->
  [![Code scanning](https://img.shields.io/github/actions/workflow/status/plurano/horistes/codeql.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Code%20scanning)](https://github.com/plurano/horistes/actions/workflows/codeql.yml)
  <!-- 4 standards -->
  [![HISS-21](https://img.shields.io/badge/Standards-HISS--21-06b6d4?style=for-the-badge&labelColor=111a35)](AGENTS.md)
  <!-- 5 licence -->
  [![Licence](https://img.shields.io/badge/Licence-EUPL--1.2-3b82f6?style=for-the-badge&labelColor=111a35)](LICENSE)
  <!-- 6 support -->
  [![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-8b5cf6?style=for-the-badge&labelColor=111a35)](https://github.com/sponsors/lusoris)

  **Shared GitHub Actions workflows, caller templates and Renovate presets**

  *For Plurano and other GitHub repositories that pin reusable CI checks by commit*

</div>

Horistes holds reusable GitHub Actions workflows for Plurano repositories.

## How it works

```mermaid
{MERMAID_INIT}
flowchart TD
  {REQUIRED_CLASSDEFS[0]}
  {REQUIRED_CLASSDEFS[1]}
  {REQUIRED_CLASSDEFS[2]}

  repo["Your repository<br/>push or pull request"]:::input
  caller["Caller at a pinned commit<br/>full commit SHA"]:::step
  shared["Horistes workflow<br/>reusable job"]:::decide
  check["Check on the pull request<br/>reported status"]:::step
  renovate["Renovate<br/>proposes the next pin"]:::decide

  repo --> caller --> shared --> check
  renovate -.-> caller
```

## Use a workflow

```sh
cat > context.toml <<EOF
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "$(git rev-parse HEAD)"
Version = "main"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"
EOF
```

```sh
make tools
{RENDER_COMMAND}
```

{GOVERNANCE_START}
"""

GOOD_ADOPTION = f"""\
# Adopting shared workflows

## Caller templates

```sh
make tools
{RENDER_COMMAND}
```

```toml
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "<full id>"
Version = "<tag>"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"
```
"""


def gfm_lines(text: str) -> list[str]:
    """Split Markdown text on GFM line endings only, bounded by MAX_LINES."""
    lines = GFM_NEWLINE.split(text)
    if len(lines) > MAX_LINES:
        raise ValueError(f"input has {len(lines)} lines, cap is {MAX_LINES}")
    return lines


def without_governance(text: str) -> str:
    """Return README content before the managed Praetor governance block."""
    idx = text.find(GOVERNANCE_START)
    return text if idx < 0 else text[:idx]


def header_lines(text: str) -> list[str] | None:
    """Extract the lines inside the opening centred header block."""
    lines = gfm_lines(without_governance(text))
    start = -1
    for idx, raw in enumerate(lines[:MAX_LINES]):
        stripped = raw.strip()
        if not stripped or stripped.startswith("<!--"):
            continue
        if stripped == '<div align="center">':
            start = idx + 1
        break
    if start < 0:
        return None
    for end in range(start, min(len(lines), MAX_LINES)):
        if lines[end].strip() == "</div>":
            return lines[start:end]
    return None


def fenced_blocks(text: str, wanted_lang: str | None = None) -> list[tuple[str, list[str]]]:
    """Extract fenced code blocks using GFM line endings."""
    lines = gfm_lines(text)
    blocks: list[tuple[str, list[str]]] = []
    fence_char, fence_len, lang = "", 0, ""
    current: list[str] | None = None
    for line in lines[:MAX_LINES]:
        if current is None:
            match = FENCE_OPEN.match(line)
            if match:
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                info = match.group(2).strip().split()
                lang = info[0].lower() if info else ""
                current = []
        elif re.match(rf"^\s{{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$", line):
            if wanted_lang is None or lang == wanted_lang:
                blocks.append((lang, current))
            current = None
        else:
            current.append(line)
    return blocks


def title_problems(readme_text: str) -> list[str]:
    """Check that the centred header opens with the project name as its only title."""
    block = header_lines(readme_text)
    if block is None:
        return ['README does not open with `<div align="center"> ... </div>`']
    text = [line.strip() for line in block[:MAX_LINES] if line.strip()]
    if not text or text[0] != TITLE:
        return [f"centred header does not open with `{TITLE}`"]
    if text.count(TITLE) != 1:
        return [f"centred header repeats `{TITLE}`"]
    return []


def _badge_style_problems(image_url: str) -> list[str]:
    """Check that a top badge uses style=for-the-badge and labelColor=111a35."""
    parsed = urllib.parse.urlsplit(image_url)
    params = urllib.parse.parse_qs(parsed.query)
    problems: list[str] = []
    if params.get("style") != ["for-the-badge"]:
        problems.append(f"badge `{image_url}` lacks `style=for-the-badge`")
    if params.get("labelColor") != ["111a35"]:
        problems.append(f"badge `{image_url}` lacks `labelColor=111a35`")
    return problems


def badge_order_problems(readme_text: str) -> list[str]:
    """Check that top badges sit in one block in fixed standard group order and style."""
    block = header_lines(readme_text)
    if block is None:
        return ['README does not open with `<div align="center"> ... </div>`']
    problems: list[str] = []
    seen_groups: list[int] = []
    group_counts: dict[int, int] = {}
    current_group: int | None = None
    badge_total = 0
    for raw in block[:MAX_LINES]:
        line = raw.strip()
        group_match = GROUP_COMMENT.match(line)
        if group_match:
            num, label = int(group_match.group(1)), group_match.group(2)
            if BADGE_GROUPS.get(num) != label:
                problems.append(f"unknown or mislabelled badge group comment `{line}`")
            if seen_groups and num <= seen_groups[-1]:
                problems.append(f"badge group {num} does not follow {seen_groups[-1]} in order")
            seen_groups.append(num)
            group_counts.setdefault(num, 0)
            current_group = num
            continue
        badge_match = BADGE_LINE.match(line)
        if badge_match:
            badge_total += 1
            if current_group is None:
                problems.append(f"badge `{line}` appears before any numbered group comment")
            else:
                group_counts[current_group] = group_counts.get(current_group, 0) + 1
            problems.extend(_badge_style_problems(badge_match.group(1)))
    if not seen_groups or badge_total == 0:
        problems.append("centred header holds no numbered badge block")
    problems.extend(
        f"badge group {num} holds no badges" for num, count in group_counts.items() if count == 0
    )
    return problems


def _one_workflow_badge_problems(image_url: str, link_url: str, root: Path) -> list[str]:
    """Verify repository, file existence and push trigger for one workflow badge."""
    status_match = WORKFLOW_STATUS_URL.match(image_url)
    link_match = WORKFLOW_LINK_URL.match(link_url)
    if status_match is None and link_match is None:
        return []
    if status_match is None or link_match is None:
        return [f"workflow badge pairs `{image_url}` with non-matching `{link_url}`"]
    img_repo, img_file = status_match.group(1), status_match.group(2)
    lnk_repo, lnk_file = link_match.group(1), link_match.group(2)
    problems: list[str] = []
    if img_repo != "plurano/horistes" or lnk_repo != "plurano/horistes":
        problems.append(f"workflow badge names `{img_repo}` / `{lnk_repo}`, not plurano/horistes")
    if img_file != lnk_file:
        problems.append(f"workflow badge image `{img_file}` differs from link `{lnk_file}`")
    wf_path = root / ".github" / "workflows" / img_file
    if not wf_path.is_file():
        return [*problems, f"workflow `{img_file}` does not exist under `.github/workflows/`"]
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(image_url).query)
    if params.get("event") == ["push"]:
        triggers = ciwf.triggers(ciwf.load(wf_path))
        if "push" not in triggers:
            problems.append(f"workflow `{img_file}` has no `push` trigger for `event=push` badge")
    return problems


def badge_workflow_problems(readme_text: str, root: Path) -> list[str]:
    """Check that every workflow named by a badge exists in .github/workflows/."""
    lines = gfm_lines(without_governance(readme_text))
    problems: list[str] = []
    checked = 0
    for raw in lines[:MAX_LINES]:
        match = BADGE_LINE.match(raw.strip())
        if match is None:
            continue
        if WORKFLOW_STATUS_URL.match(match.group(1)) or WORKFLOW_LINK_URL.match(match.group(2)):
            checked += 1
            problems.extend(_one_workflow_badge_problems(match.group(1), match.group(2), root))
    if checked == 0:
        problems.append("README holds no workflow status badges")
    return problems


def _diagram_node_problems(body_lines: list[str]) -> list[str]:
    """Verify node line widths <= 35 chars and class annotations on every node."""
    problems: list[str] = []
    nodes_found = 0
    for line in body_lines[:MAX_LINES]:
        for match in NODE_LABEL.finditer(line):
            nodes_found += 1
            node_id, label, role = match.group(1), match.group(2), match.group(3)
            if role not in ("input", "step", "decide"):
                problems.append(f"diagram node `{node_id}` lacks a standard `:::role` class")
            for part in label.split("<br/>")[:16]:
                if len(part) > MAX_NODE_LINE_CHARS:
                    msg = f"node `{node_id}` line `{part}` exceeds {MAX_NODE_LINE_CHARS} chars"
                    problems.append(msg)
    if nodes_found == 0:
        problems.append("diagram declares no labelled nodes")
    return problems


def diagram_problems(readme_text: str) -> list[str]:
    """Check that README holds one themed Mermaid flowchart readable at 830 px."""
    diagrams = fenced_blocks(without_governance(readme_text), "mermaid")
    if len(diagrams) != 1:
        return [f"README holds {len(diagrams)} Mermaid diagrams, expected 1"]
    non_empty = [line.strip() for line in diagrams[0][1][:MAX_LINES] if line.strip()]
    if not non_empty or non_empty[0] != MERMAID_INIT:
        return ["Mermaid diagram does not start with the README-STANDARD themed init line"]
    problems: list[str] = []
    if len(non_empty) < 2 or non_empty[1] != "flowchart TD":
        problems.append("Mermaid diagram does not use `flowchart TD`")
    problems.extend(
        f"Mermaid diagram lacks `{classdef}`"
        for classdef in REQUIRED_CLASSDEFS
        if classdef not in non_empty
    )
    problems.extend(_diagram_node_problems(non_empty))
    return problems


def first_two_text_lines(readme_text: str) -> list[str]:
    """Return the first two human-readable text lines of README.md."""
    lines = gfm_lines(without_governance(readme_text))
    found: list[str] = []
    for raw in lines[:MAX_LINES]:
        line = raw.strip()
        if not line or line.startswith(("<", "# ")) or BADGE_LINE.match(line):
            continue
        found.append(line)
        if len(found) == 2:
            break
    return found


def opening_lines_problems(readme_text: str) -> list[str]:
    """Check that the first two text lines state what Horistes is and for whom."""
    first_two = first_two_text_lines(readme_text)
    if len(first_two) < 2:
        return ["README has fewer than two opening text lines"]
    problems: list[str] = []
    if not (first_two[0].startswith("**") and first_two[0].endswith("**")):
        problems.append("first text line is not a bold tagline")
    if not (
        first_two[1].startswith("*")
        and first_two[1].endswith("*")
        and not first_two[1].startswith("**")
    ):
        problems.append("second text line is not an italic context line")
    joined = " ".join(first_two)
    lowered = joined.lower()
    if sum(term in lowered for term in WHAT_TERMS) < 2:
        problems.append("first two text lines do not state what Horistes provides")
    if not any(pattern.search(joined) for pattern in WHOM_PATTERNS):
        problems.append("first two text lines do not state whom Horistes is for")
    return problems


def section_markdown(markdown: str, heading: str) -> str | None:
    """Extract the Markdown body of one level-2 section."""
    lines = gfm_lines(markdown)
    target = f"## {heading}"
    start = -1
    for idx, line in enumerate(lines[:MAX_LINES]):
        if line.strip() == target:
            start = idx + 1
            break
    if start < 0:
        return None
    for end in range(start, min(len(lines), MAX_LINES)):
        if lines[end].startswith("## "):
            return "\n".join(lines[start:end])
    return "\n".join(lines[start:])


def _logical_shell_commands(block_lines: list[str]) -> tuple[list[str], list[str]]:
    """Split a shell block into its commands and the context.toml body as the shell writes it.

    CONTEXT_STEP stands in the commands where the heredoc opens. The shell expands an unquoted
    heredoc only, so a quoted one keeps the commit expression as text.
    """
    commands: list[str] = []
    heredoc_lines: list[str] = []
    heredoc_end = ""
    commit = HEAD_EXPRESSION
    carry = ""
    for raw in block_lines[:MAX_LINES]:
        if heredoc_end:
            if raw == heredoc_end:
                heredoc_end = ""
            else:
                heredoc_lines.append(raw.replace(HEAD_EXPRESSION, commit))
            continue
        stripped = raw.strip()
        if not carry and (not stripped or stripped.startswith("#")):
            continue
        heredoc = HEREDOC_OPEN.match(stripped) if not carry else None
        if heredoc:
            quote, heredoc_end = heredoc.groups()
            commit = HEAD_EXPRESSION if quote else render.SAMPLE["Shared"]["Commit"]
            commands.append(CONTEXT_STEP)
            continue
        if stripped.endswith("\\"):
            carry = f"{carry} {stripped[:-1].strip()}".strip()
        else:
            full = re.sub(r"\s+", " ", f"{carry} {stripped}".strip())
            commands.append(full)
            carry = ""
    if carry:
        commands.append(re.sub(r"\s+", " ", carry))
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


def _context_problems(heredoc_lines: list[str], adoption_section: str) -> list[str]:
    """Verify that README's context.toml has adoption.md's fields and renders the caller."""
    if not heredoc_lines:
        return ["README `Use a workflow` does not create `context.toml` for a fresh checkout"]
    toml_blocks = fenced_blocks(adoption_section, "toml")
    if not toml_blocks:
        return ["docs/adoption.md `Caller templates` holds no `toml` context example"]
    try:
        readme_ctx = tomllib.loads("\n".join(heredoc_lines))
        adoption_ctx = tomllib.loads("\n".join(toml_blocks[0][1]))
    except tomllib.TOMLDecodeError as err:
        return [f"context.toml example is not valid TOML: {err}"]
    if _toml_key_paths(readme_ctx) != _toml_key_paths(adoption_ctx):
        return ["README context.toml fields differ from docs/adoption.md Caller templates"]
    if not FULL_COMMIT.fullmatch(str(readme_ctx["Shared"]["Commit"])):
        return ["README context.toml does not hold a full commit after the shell wrote it"]
    template = (ROOT / LICENCE_TEMPLATE).read_text(encoding="utf-8")
    try:
        render.render(template, readme_ctx, LICENCE_TEMPLATE)
    except ciwf.ReadError as err:
        return [f"README context.toml does not render the caller: {err}"]
    return []


def _order_problems(steps: list[str]) -> list[str]:
    """Verify that context.toml is written before the first command that reads it."""
    readers = [at for at, step in enumerate(steps) if "--context context.toml" in step]
    if CONTEXT_STEP in steps and readers and steps.index(CONTEXT_STEP) > readers[0]:
        return ["README reads `context.toml` before it writes it"]
    return []


def start_command_problems(readme_text: str, adoption_text: str) -> list[str]:
    """Verify that README start commands run from a fresh checkout and match docs/adoption.md."""
    readme_sec = section_markdown(readme_text, "Use a workflow")
    adoption_sec = section_markdown(adoption_text, "Caller templates")
    if readme_sec is None:
        return ["README lacks `## Use a workflow`"]
    if adoption_sec is None:
        return ["docs/adoption.md lacks `## Caller templates`"]
    readme_steps: list[str] = []
    heredoc_body: list[str] = []
    for _, lines in fenced_blocks(readme_sec, "sh")[:16]:
        cmds, body = _logical_shell_commands(lines)
        readme_steps.extend(cmds)
        heredoc_body.extend(body)
    adoption_cmds: list[str] = []
    for _, lines in fenced_blocks(adoption_sec, "sh")[:16]:
        cmds, _ = _logical_shell_commands(lines)
        adoption_cmds.extend(cmds)
    problems = _context_problems(heredoc_body, adoption_sec) + _order_problems(readme_steps)
    readme_cmds = [step for step in readme_steps if step != CONTEXT_STEP]
    if not readme_cmds or not adoption_cmds:
        return [*problems, "README or docs/adoption.md holds no start shell commands"]
    if readme_cmds != adoption_cmds:
        problems.append(
            f"start commands differ: README has {readme_cmds!r}, "
            f"docs/adoption.md has {adoption_cmds!r}"
        )
    if readme_cmds[0] != "make tools":
        problems.append("start commands do not run `make tools` before `.venv/bin/python`")
    return problems


def test_good_fixture_passes_all_checks() -> None:
    """Positive baseline: the compliant fixture passes every README rule."""
    assert title_problems(GOOD_README) == []
    assert badge_order_problems(GOOD_README) == []
    assert badge_workflow_problems(GOOD_README, ROOT) == []
    assert diagram_problems(GOOD_README) == []
    assert opening_lines_problems(GOOD_README) == []
    assert start_command_problems(GOOD_README, GOOD_ADOPTION) == []


def test_committed_readme_meets_standard() -> None:
    """README.md and docs/adoption.md pass every presentation and start-command rule."""
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    adoption_text = (ROOT / "docs" / "adoption.md").read_text(encoding="utf-8")
    assert title_problems(readme_text) == []
    assert badge_order_problems(readme_text) == []
    assert badge_workflow_problems(readme_text, ROOT) == []
    assert diagram_problems(readme_text) == []
    assert opening_lines_problems(readme_text) == []
    assert start_command_problems(readme_text, adoption_text) == []


def test_gfm_lines_keeps_u2028_inside_line() -> None:
    """Boundary: U+2028 is not a GFM line ending and cannot split a fenced block."""
    sample = "```sh\necho 'a\u2028b'\n```\n"
    blocks = fenced_blocks(sample, "sh")
    assert blocks == [("sh", ["echo 'a\u2028b'"])]


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        ("", "does not open with"),
        ("**Horistes**", "does not open with"),
        ("## Horistes", "does not open with"),
        (f"{TITLE}\n\n  {TITLE}", "repeats"),
    ],
    ids=["no-title", "bold-text", "second-level", "twice"],
)
def test_planted_title_violations_refused(replacement: str, expected: str) -> None:
    """A missing, weaker or repeated title is refused."""
    assert GOOD_README.count(TITLE) == 1
    problems = title_problems(GOOD_README.replace(TITLE, replacement))
    assert any(expected in item for item in problems), problems


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (
            lambda text: (
                text.replace("<!-- 4 standards -->", "<!-- SWAP -->", 1)
                .replace("<!-- 5 licence -->", "<!-- 4 standards -->", 1)
                .replace("<!-- SWAP -->", "<!-- 5 licence -->", 1)
            ),
            "in order",
        ),
        (
            lambda text: text.replace("style=for-the-badge", "style=flat", 1),
            "style=for-the-badge",
        ),
        (
            lambda text: text.replace("labelColor=111a35", "labelColor=000000", 1),
            "labelColor=111a35",
        ),
        (
            lambda text: text.replace(
                "<!-- 1 release/version -->",
                "[![Early](https://img.shields.io/badge/a-b-3b82f6"
                "?style=for-the-badge&labelColor=111a35)](LICENSE)\n"
                "  <!-- 1 release/version -->",
                1,
            ),
            "before any numbered group comment",
        ),
    ],
    ids=["swapped-groups", "wrong-style", "wrong-label-color", "badge-before-group"],
)
def test_planted_badge_order_violations_refused(
    mutation: Callable[[str], str],
    expected: str,
) -> None:
    """Planted badge group ordering and styling defects are refused."""
    problems = badge_order_problems(mutation(GOOD_README))
    assert any(expected in item for item in problems), problems


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda text: text.replace("ci.yml", "no-such-workflow.yml"), "does not exist"),
        (lambda text: text.replace("ci.yml", "pins.yml"), "no `push` trigger"),
        (lambda text: text.replace("ci.yml", "licence.yml"), "no `push` trigger"),
        (lambda text: text.replace("ci.yml?", "licence-check.yml?", 1), "differs from link"),
    ],
    ids=["missing-workflow", "non-push-workflow", "reusable-only-workflow", "mismatched-link"],
)
def test_planted_badge_workflow_violations_refused(
    mutation: Callable[[str], str],
    expected: str,
) -> None:
    """Planted badges naming nonexistent, non-push or mismatched workflows are refused."""
    problems = badge_workflow_problems(mutation(GOOD_README), ROOT)
    assert any(expected in item for item in problems), problems


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda text: text.replace("'theme': 'base'", "'theme': 'default'", 1), "themed init"),
        (lambda text: text.replace("flowchart TD", "flowchart LR", 1), "flowchart TD"),
        (lambda text: text.replace(REQUIRED_CLASSDEFS[0], "", 1), "classDef input"),
        (
            lambda text: text.replace(
                "Your repository",
                "Your consuming repository with an excessively wide node label line",
                1,
            ),
            "exceeds 35 chars",
        ),
    ],
    ids=["wrong-init-theme", "left-to-right", "missing-classdef", "wide-node-label"],
)
def test_planted_diagram_violations_refused(
    mutation: Callable[[str], str],
    expected: str,
) -> None:
    """Planted Mermaid theme, direction, classDef and line-width defects are refused."""
    problems = diagram_problems(mutation(GOOD_README))
    assert any(expected in item for item in problems), problems


@pytest.mark.parametrize(
    ("planted_lines", "expected"),
    [
        (
            (
                "**Shared GitHub Actions workflows, caller templates and Renovate presets**",
                "*Pinned to a full commit SHA with hash-verified tools*",
            ),
            "whom Horistes is for",
        ),
        (
            (
                "**For Plurano and other GitHub repositories**",
                "*Used across repositories that pin every commit*",
            ),
            "what Horistes provides",
        ),
        (
            (
                "Shared GitHub Actions workflows and Renovate presets",
                "*For Plurano and other GitHub repositories*",
            ),
            "bold tagline",
        ),
    ],
    ids=["missing-for-whom", "missing-what", "unbolded-tagline"],
)
def test_planted_opening_lines_violations_refused(
    planted_lines: tuple[str, str],
    expected: str,
) -> None:
    """Planted opening lines omitting what, for whom, or tagline formatting are refused."""
    actual = first_two_text_lines(GOOD_README)
    assert len(actual) == 2
    mutated = GOOD_README.replace(actual[0], planted_lines[0], 1).replace(
        actual[1], planted_lines[1], 1
    )
    problems = opening_lines_problems(mutated)
    assert any(expected in item for item in problems), problems


def context_after_render(text: str) -> str:
    """Move the block that writes context.toml behind the block that reads it."""
    write, read = ("\n".join(["```sh", *body, "```"]) for _, body in fenced_blocks(text, "sh"))
    both = f"{write}\n\n{read}"
    assert text.count(both) == 1
    return text.replace(both, f"{read}\n\n{write}")


@pytest.mark.parametrize("branch", ["trunk", "release/1.x", "dev!"])
def test_a_custom_branch_name_in_the_start_passes(branch: str) -> None:
    """Every branch name the renderer takes is a valid start."""
    old = 'DefaultBranch = "main"'
    assert GOOD_README.count(old) == 1
    edited = GOOD_README.replace(old, f'DefaultBranch = "{branch}"')
    assert start_command_problems(edited, GOOD_ADOPTION) == []


@pytest.mark.parametrize(
    ("readme_edit", "adoption_edit", "expected"),
    [
        (
            lambda text: text.replace("--context context.toml", "--context other.toml", 1),
            lambda text: text,
            "start commands differ",
        ),
        (
            lambda text: text,
            lambda text: text.replace("> licence-check.yml", "> caller.yml", 1),
            "start commands differ",
        ),
        (
            lambda text: text.replace("make tools\n", "", 1),
            lambda text: text.replace("make tools\n", "", 1),
            "make tools",
        ),
        (
            lambda text: text.replace('DefaultBranch = "main"\n', "", 1),
            lambda text: text,
            "context.toml fields differ",
        ),
        (
            context_after_render,
            lambda text: text,
            "before it writes it",
        ),
        (
            lambda text: text.replace("<<EOF\n", "<<'EOF'\n", 1),
            lambda text: text,
            "does not hold a full commit",
        ),
        (
            lambda text: text.replace("\nEOF\n```\n", "\n EOF\n```\n", 1),
            lambda text: text,
            "not valid TOML",
        ),
        (
            lambda text: text.replace('DefaultBranch = "main"', 'DefaultBranch = ["main"]', 1),
            lambda text: text,
            "DefaultBranch must be a Git branch name",
        ),
        (
            lambda text: text.replace('RunnerTag = "ubuntu-26.04"', "RunnerTag = [1]", 1),
            lambda text: text,
            "field .RunnerTag is no text",
        ),
    ],
    ids=[
        "readme-flag-drift",
        "adoption-output-drift",
        "missing-make-tools",
        "context-key-drift",
        "context-after-render",
        "quoted-heredoc",
        "indented-heredoc-end",
        "branch-is-a-list",
        "runner-is-a-list",
    ],
)
def test_planted_start_command_violations_refused(
    readme_edit: Callable[[str], str],
    adoption_edit: Callable[[str], str],
    expected: str,
) -> None:
    """A start that drifts from docs/adoption.md or fails in a fresh checkout is refused."""
    edited = (readme_edit(GOOD_README), adoption_edit(GOOD_ADOPTION))
    assert edited != (GOOD_README, GOOD_ADOPTION)
    problems = start_command_problems(*edited)
    assert any(expected in item for item in problems), problems


def test_planted_pre_standard_readme_refused() -> None:
    """Planted pre-standard README without header, badges, diagram or fresh start fails."""
    legacy = (
        "# Horistes\n\nShared workflows.\n\n## Use a workflow\n\n"
        "```sh\n.venv/bin/python tools/render.py render --template x --context c > out.yml\n```\n\n"
    )
    assert title_problems(legacy) != []
    assert badge_order_problems(legacy) != []
    assert badge_workflow_problems(legacy, ROOT) != []
    assert diagram_problems(legacy) != []
    assert opening_lines_problems(legacy) != []
    assert start_command_problems(legacy, GOOD_ADOPTION) != []
