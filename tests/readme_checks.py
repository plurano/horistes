# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Checks on README.md against the shared README presentation standard."""

from __future__ import annotations

import re
import shlex
import tomllib
import urllib.parse
from collections.abc import Iterator
from html import unescape
from pathlib import Path, PurePosixPath
from typing import Protocol, Self

import ciwf
import links
import pins
import render
import yaml
from conftest import ROOT
from markdown import Markdown
from markdown.extensions.toc import run_postprocessors, strip_tags
from markdown.treeprocessors import Treeprocessor


class Element(Protocol):
    """The tree operations used on nodes supplied by Python Markdown."""

    tag: str
    text: str | None

    def __iter__(self) -> Iterator[Self]: ...
    def iter(self, tag: str) -> Iterator[Self]: ...
    def itertext(self) -> Iterator[str]: ...
    def get(self, key: str) -> str | None: ...


MAX_LINES = 4096
MAX_NODE_LINE_CHARS = 35
GFM_NEWLINE = re.compile(r"\r\n|\r|\n")
FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})([^\n]*)$")
Fence = tuple[int, str, list[str]]
BADGE_LINE = re.compile(r"^\[!\[[^\]]*\]\(([^)\s]+)\)\]\(([^)\s]+)\)$")
WORKFLOW_STATUS_URL = re.compile(
    r"^https://img\.shields\.io/github/actions/workflow/status/"
    r"([^/]+/[^/]+)/([^/?#]+)(?:\?.*)?$"
)
WORKFLOW_LINK_URL = re.compile(r"^https://github\.com/([^/]+/[^/]+)/actions/workflows/([^/?#]+)$")
NODE_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NODE_LABEL = re.compile(
    rf"\b({NODE_ID.pattern})"
    r"(?:"
    r'\(\["([^"]+)"\]\)'
    r"|\(\[([^\]\"\n]+)\]\)"
    r'|[\[>]"([^"]+)"\]'
    r"|[\[>]([^\]\"\n]+)\]"
    r'|\("([^"]+)"\)'
    r"|\(([^)\"\n]+)\)"
    r")"
    r"(?::::([A-Za-z_][A-Za-z0-9_]*))?"
)
NODE_EDGE = re.compile(r'-->(?:\|[^|\n]+\|)?|-\.(?:\s+"[^"]+"\s+\.)?->')
NODE_OR_EDGE = re.compile(rf"{NODE_LABEL.pattern}|{NODE_EDGE.pattern}")
HEREDOC_OPEN = re.compile(r"^cat[ \t]*>[ \t]*context\.toml[ \t]*<<('?)([A-Za-z0-9_]+)\1$")
COMMIT_PLACEHOLDER = "<full commit id>"
CONTEXT_STEP = "write context.toml"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
LICENCE_TEMPLATE = "templates/callers/licence.yml.tmpl"
PROJECT_REPO = "plurano/horistes"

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
    re.compile(r"\byour repositor(?:y|ies)\b", re.IGNORECASE),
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
# docs/adoption.md fills Shared.Version with the reviewed checkout's ref before a release.
CHECKOUT_REF = "main"
CHECKOUT_GUIDANCE = f"From a reviewed checkout of Horistes `{CHECKOUT_REF}`, write `context.toml`"
VERSION_SETTING = f'Version = "{CHECKOUT_REF}"'
COMMIT_LEAD = f"Replace `{COMMIT_PLACEHOLDER}` with the output of "
COMMIT_COMMAND = "git rev-parse HEAD"
COMMIT_GUIDANCE = f"{COMMIT_LEAD}`{COMMIT_COMMAND}`."
COMMIT_MARKER = f"\0{COMMIT_COMMAND}\0"
ADOPTION_LINK = "docs/adoption.md#caller-templates"
ADOPTION_MARKER = f"\0{ADOPTION_LINK}\0"
TOOLS_GUIDANCE = f"Use Python 3.12. See the [adoption guide]({ADOPTION_LINK})."
ACTIONLINT_LICENCE = (
    "If you create `.github/actionlint.yaml`, add your SPDX licence header or\n"
    "cover the file with a `REUSE.toml` annotation."
)
OPENING = "Reuse GitHub Actions workflows and Renovate presets in your repository."
ENTRY_LINKS = (
    "**[Documentation](https://plurano.github.io/horistes/)** · [Adopt](docs/adoption.md) · "
    "[Workflows](#workflows) · [Actions](#actions) · [Updates](#updates) · "
    "[Contribute](CONTRIBUTING.md)"
)

GOOD_README = f"""\
<div align="center">

  {TITLE}

  {OPENING}

  <!-- 1 release/version -->
  [![Release](https://img.shields.io/github/v/release/plurano/horistes?style=for-the-badge&labelColor=111a35&color=3b82f6&label=release)](https://github.com/plurano/horistes/releases)
  <!-- 2 CI/build -->
  [![Verification gate](https://img.shields.io/github/actions/workflow/status/plurano/horistes/ci.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Verification%20gate)](https://github.com/plurano/horistes/actions/workflows/ci.yml)
  <!-- 5 licence -->
  [![Licence](https://img.shields.io/badge/Licence-EUPL--1.2-3b82f6?style=for-the-badge&labelColor=111a35)](LICENSE)

</div>

{ENTRY_LINKS}

## How it works

```mermaid
{MERMAID_INIT}
flowchart TD
  {REQUIRED_CLASSDEFS[0]}
  {REQUIRED_CLASSDEFS[1]}
  {REQUIRED_CLASSDEFS[2]}

  repo["Your repository<br/>push or pull request"]:::input
  caller["Caller at a pinned commit<br/>thin workflow in .github/workflows"]:::step
  shared["Horistes workflow<br/>reusable job"]:::decide
  check["Check on the pull request<br/>reported status"]:::step
  renovate["Renovate<br/>proposes the next pin"]:::decide

  repo --> caller --> shared --> check
  renovate -. "pull request" .-> caller
```

## Use a workflow

{CHECKOUT_GUIDANCE}.

```sh
cat > context.toml <<'EOF'
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "<full commit id>"
{VERSION_SETTING}

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"
EOF
```

Before rendering, edit `context.toml`.
{COMMIT_GUIDANCE}
Keep `{VERSION_SETTING}` for this checkout.
Set `DefaultBranch` to your default branch so pushes trigger the check. Fill in `[Licence]`.
For the shared workflow check, add `ubuntu-26.04` to `self-hosted-runner.labels`
in `.github/actionlint.yaml`.
{ACTIONLINT_LICENCE}

{TOOLS_GUIDANCE}

```sh
make tools
{RENDER_COMMAND}
```

## Status

<div align="center">

  <!-- 2 CI/build -->
  [![Licence check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/licence-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35)](https://github.com/plurano/horistes/actions/workflows/licence-check.yml)
  <!-- 3 security/scorecard -->
  [![Code scanning](https://img.shields.io/github/actions/workflow/status/plurano/horistes/codeql.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Code%20scanning)](https://github.com/plurano/horistes/actions/workflows/codeql.yml)
  [![OSV scan check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/osv-scan-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=OSV%20scan%20check)](https://github.com/plurano/horistes/actions/workflows/osv-scan-check.yml)
  [![Scorecard check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/scorecard-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Scorecard%20check)](https://github.com/plurano/horistes/actions/workflows/scorecard-check.yml)
  [![OpenSSF Scorecard](https://img.shields.io/ossf-scorecard/github.com/plurano/horistes?style=for-the-badge&labelColor=111a35&label=OpenSSF%20Scorecard)](https://scorecard.dev/viewer/?uri=github.com/plurano/horistes)
  [![OpenSSF Best Practices](https://img.shields.io/cii/level/16453?style=for-the-badge&labelColor=111a35&label=OpenSSF%20Best%20Practices)](https://www.bestpractices.dev/projects/16453)
  [![Codacy](https://img.shields.io/badge/Analysis-Codacy-8b5cf6?style=for-the-badge&logo=codacy&logoColor=white&labelColor=111a35)](https://app.codacy.com/gh/plurano/horistes/dashboard)
  [![CodeRabbit](https://img.shields.io/badge/Reviews-CodeRabbit-8b5cf6?style=for-the-badge&logo=coderabbit&logoColor=white&labelColor=111a35)](https://coderabbit.ai)
  <!-- 4 standards -->
  [![HISS-21](https://img.shields.io/badge/Standards-HISS--21-06b6d4?style=for-the-badge&labelColor=111a35)](AGENTS.md)
  [![Power of 10](https://img.shields.io/badge/NASA_JPL-Power_of_10-3b82f6?style=for-the-badge&logo=nasa&labelColor=111a35)](CONTRIBUTING.md#modernized-nasa-jpl-power-of-10-rules)
  [![Conventional Commits](https://img.shields.io/badge/Commits-Conventional-8b5cf6?style=for-the-badge&logo=conventionalcommits&logoColor=white&labelColor=111a35)](CONTRIBUTING.md#commit-messages)
  [![REUSE](https://img.shields.io/badge/REUSE-compliant-06b6d4?style=for-the-badge&labelColor=111a35)](REUSE.toml)
  <!-- 6 support -->
  [![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-8b5cf6?style=for-the-badge&labelColor=111a35)](https://github.com/sponsors/lusoris)
  [![Ko-fi](https://img.shields.io/badge/Support-Ko--fi-8b5cf6?style=for-the-badge&labelColor=111a35)](https://ko-fi.com/lusoris)
  [![Discord](https://img.shields.io/badge/Discord-join-8b5cf6?style=for-the-badge&labelColor=111a35)](https://discord.gg/xrNmh56vb7)

</div>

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
    """Extract the leading centred block of a document or section."""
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


def _comment_end(line: str, start: int) -> int | None:
    """Return the position after the first HTML comment closer in one forward scan."""
    for pos in range(start, len(line)):
        if line.startswith("-->", pos):
            return pos + 3
        if line.startswith("--!>", pos):
            return pos + 4
    return None


def _visible_prose(line: str, in_comment: bool) -> tuple[str, bool]:
    """Keep text outside HTML comments and carry an open comment to the next line."""
    visible = []
    start = 0
    for _ in range(len(line) + 1):
        if not in_comment:
            opening = line.find("<!--", start)
            if opening < 0:
                visible.append(line[start:])
                break
            visible.append(line[start:opening])
            start = opening + 4
        end = _comment_end(line, start)
        if end is None:
            return "".join(visible), True
        start = end
        in_comment = False
    return "".join(visible), False


def _visible_source(text: str) -> tuple[list[str], list[Fence]]:
    """Keep prose and literal fences at their source indices, ignoring hidden examples."""
    lines = gfm_lines(text)
    prose = [""] * len(lines)
    blocks: list[Fence] = []
    in_comment = False
    start, fence_char, fence_len, lang, indent = 0, "", 0, "", 0
    current: list[str] | None = None
    for index, line in enumerate(lines[:MAX_LINES]):
        if current is None:
            match = None if in_comment else FENCE_OPEN.match(line)
            if match:
                start = index
                indent = match.start(1)
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                info = match.group(2).strip().split()
                lang = info[0].lower() if info else ""
                current = []
            else:
                prose[index], in_comment = _visible_prose(line, in_comment)
        elif re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
            blocks.append((start, lang, current))
            current = None
        else:
            current.append(line[min(indent, len(line) - len(line.lstrip(" "))) :])
    return prose, blocks


def fenced_blocks(text: str, wanted_lang: str | None = None) -> list[tuple[str, list[str]]]:
    """Extract fenced code blocks using GFM line endings."""
    _, blocks = _visible_source(text)
    return [(lang, body) for _, lang, body in blocks if wanted_lang is None or lang == wanted_lang]


def title_problems(readme_text: str) -> list[str]:
    """Check that the centred header opens with the project name as its only title."""
    block = header_lines(readme_text)
    if block is None:
        return ['README does not open with `<div align="center"> ... </div>`']
    text = [line.strip() for line in block[:MAX_LINES] if line.strip()]
    if not text or text[0] != TITLE:
        return [f"centred header does not open with `{TITLE}`"]
    if sum(line.strip() == TITLE for line in gfm_lines(without_governance(readme_text))) != 1:
        return [f"README repeats `{TITLE}`"]
    return []


def _badge_style_problems(image_url: str) -> list[str]:
    """Check that a badge uses style=for-the-badge and labelColor=111a35."""
    parsed = urllib.parse.urlsplit(image_url)
    params = urllib.parse.parse_qs(parsed.query)
    problems: list[str] = []
    if params.get("style") != ["for-the-badge"]:
        problems.append(f"badge `{image_url}` lacks `style=for-the-badge`")
    if params.get("labelColor") != ["111a35"]:
        problems.append(f"badge `{image_url}` lacks `labelColor=111a35`")
    return problems


def _group_comment(line: str) -> tuple[int, str] | None:
    """Read one complete numbered badge marker with its exact label."""
    if not line.startswith("<!--") or not line.endswith("-->"):
        return None
    if _comment_end(line, 4) != len(line):
        return None
    fields = line[4:-3].strip().split(maxsplit=1)
    if len(fields) != 2 or not fields[0].isdecimal():
        return None
    try:
        return int(fields[0]), fields[1]
    except ValueError:
        # A decimal field can exceed Python's integer conversion limit.
        return None


def _badge_block_problems(block: list[str], expected_counts: dict[int, int]) -> list[str]:
    """Check group labels, order, membership counts and style within a single block."""
    problems: list[str] = []
    group_counts: dict[int, int] = {}
    current_group: int | None = None
    for raw in block[:MAX_LINES]:
        line = raw.strip()
        group_match = _group_comment(line)
        if group_match:
            num, label = group_match
            if BADGE_GROUPS.get(num) != label:
                problems.append(f"unknown or mislabelled badge group comment `{line}`")
            if current_group is not None and num <= current_group:
                problems.append(f"badge group {num} does not follow {current_group} in order")
            group_counts.setdefault(num, 0)
            current_group = num
            continue
        badge_match = BADGE_LINE.match(line)
        if badge_match:
            if current_group is None:
                problems.append(f"badge `{line}` appears before any numbered group comment")
            else:
                group_counts[current_group] += 1
            problems.extend(_badge_style_problems(badge_match.group(1)))
    if group_counts != expected_counts:
        problems.append(f"badge groups contain {group_counts}, expected {expected_counts}")
    problems.extend(
        f"badge group {num} holds no badges" for num, count in group_counts.items() if count == 0
    )
    return problems


def _badge_destinations(lines: list[str]) -> list[str]:
    """List badge links in display order, retaining duplicates."""
    return [match[2] for line in lines if (match := BADGE_LINE.match(line.strip()))]


def badge_order_problems(readme_text: str) -> list[str]:
    """Keep the three primary badges in the header and the remaining groups in Status."""
    body = without_governance(readme_text)
    header = header_lines(body)
    prose, _ = _visible_source(body)
    bounds = _section_bounds(prose, "Status")
    status = header_lines("\n".join(gfm_lines(body)[bounds])) if bounds else None
    headings = [title for _, title in _section_headings(prose)]
    if header is None:
        return ["README lacks a centred header"]
    if status is None or headings.count("Status") != 1:
        return ["README needs one Status section with a centred badge block"]
    following = headings[headings.index("Status") + 1 :]
    if "Use a workflow" in following or "Maintenance" in following:
        return ["Status must follow the setup and maintenance instructions"]
    problems = _badge_block_problems(header, {1: 1, 2: 1, 5: 1})
    problems.extend(_badge_block_problems(status, {2: 1, 3: 7, 4: 4, 6: 3}))
    top = _badge_destinations(header)
    if len(top) != 3:
        problems.append("centred header must hold exactly three badges")
    destinations = top + _badge_destinations(status)
    if destinations != _badge_destinations(gfm_lines(GOOD_README)):
        problems.append("badge destinations differ from the expected inventory or order")
    if body.count("[![") != len(destinations):
        problems.append("malformed badge or badge outside the header and Status blocks")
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
    if img_repo != PROJECT_REPO or lnk_repo != PROJECT_REPO:
        problems.append(f"workflow badge names `{img_repo}` / `{lnk_repo}`, not {PROJECT_REPO}")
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
    """Require a labelled, classified declaration for every endpoint and check label widths."""
    problems: list[str] = []
    declared: set[str] = set()
    referenced: set[str] = set()

    def endpoint(match: re.Match[str]) -> str:
        """Keep edges intact and reduce each checked declaration to its identifier."""
        node_id = match.group(1)
        if node_id is None:
            return match.group()
        declared.add(node_id)
        label = next(part for part in match.group(2, 3, 4, 5, 6, 7) if part is not None)
        if match.group(8) not in ("input", "step", "decide"):
            problems.append(f"diagram node `{node_id}` lacks a standard `:::role` class")
        for part in label.split("<br/>"):
            if len(part) > MAX_NODE_LINE_CHARS:
                msg = f"node `{node_id}` line `{part}` exceeds {MAX_NODE_LINE_CHARS} chars"
                problems.append(msg)
        return node_id

    for raw in body_lines[:MAX_LINES]:
        line = raw.removesuffix(";").rstrip()
        comment = line.startswith("%%") and not line.startswith("%%{")
        if comment or line in REQUIRED_CLASSDEFS:
            continue
        edge = NODE_OR_EDGE.sub(endpoint, line)
        if NODE_LABEL.fullmatch(line):
            continue
        endpoints = [part.strip() for part in NODE_EDGE.split(edge)]
        if len(endpoints) < 2 or not all(NODE_ID.fullmatch(part) for part in endpoints):
            problems.append(f"unsupported Mermaid line `{line}`")
        else:
            referenced.update(endpoints)
    for node_id in sorted(referenced - declared):
        problems.append(f"diagram edge references undeclared node `{node_id}`")
    if not declared:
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
    problems.extend(_diagram_node_problems(non_empty[2:]))
    return problems


def opening_lines_problems(readme_text: str) -> list[str]:
    """Require one plain sentence between the title and badges, then the entry links."""
    header = header_lines(readme_text) or []
    lines = [line.strip() for line in header if line.strip()]
    if len(lines) < 2 or not re.fullmatch(r"[A-Z][A-Za-z0-9 ,'-]{1,98}\.", lines[1]):
        return ["title must be followed by a short plain sentence"]
    problems: list[str] = []
    if any(not (_group_comment(line) or BADGE_LINE.match(line)) for line in lines[2:]):
        problems.append("centred header must contain only one sentence before the badges")
    sentence = lines[1]
    if sum(term in sentence.lower() for term in WHAT_TERMS) < 2:
        problems.append("opening does not state what Horistes provides")
    if not any(pattern.search(sentence) for pattern in WHOM_PATTERNS):
        problems.append("opening does not state whom Horistes is for")
    after_header = without_governance(readme_text).partition("</div>")[2]
    prose, _ = _visible_source(after_header)
    end = next((idx for idx, title in _section_headings(prose) if title == "How it works"), None)
    if end is None or "\n".join(gfm_lines(after_header)[:end]).strip() != ENTRY_LINKS:
        problems.append("only the entry links should follow the header before How it works")
    return problems


def _section_headings(prose: list[str]) -> list[tuple[int, str]]:
    """Keep the original line numbers and titles of visible level-two headings."""
    headings = []
    for idx, line in enumerate(prose[:MAX_LINES]):
        match = links.HEADING.match(line.rstrip(" \t"))
        if match and line.split(maxsplit=1)[0] == "##":
            headings.append((idx, match[1].strip()))
    return headings


def _section_bounds(prose: list[str], heading: str) -> slice | None:
    """Locate a section between visible level-2 headings at the original line indices."""
    start = None
    for idx, title in _section_headings(prose):
        if start is not None:
            return slice(start, idx)
        if title == heading:
            start = idx + 1
    return slice(start, len(prose)) if start is not None else None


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
    for source, ctx in (("README", readme_ctx), ("docs/adoption.md", adoption_ctx)):
        shared = ctx.get("Shared")
        if not isinstance(shared, dict) or shared.get("Repository") != PROJECT_REPO:
            return [f"{source} must set Shared.Repository to `{PROJECT_REPO}`"]
    problems = _licence_caller_problems(readme_ctx)
    version = readme_ctx["Shared"].get("Version")
    if f'Keep \0Version = "{version}"\0 for this checkout' not in guidance:
        problems.append(f"README context.toml and 'Keep `{VERSION_SETTING}`' must agree")
    if readme_ctx.get("RunnerTag") != adoption_ctx.get("RunnerTag"):
        problems.append("README RunnerTag differs from docs/adoption.md Caller templates")
    return problems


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
