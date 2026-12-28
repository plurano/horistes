# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check headings, badge groups and diagram references in a README."""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

import ciwf
import links
from readme_examples import (
    BADGE_GROUPS,
    BADGE_LINE,
    ENTRY_LINKS,
    FENCE_OPEN,
    GFM_NEWLINE,
    GOOD_README,
    GOVERNANCE_START,
    MAX_LINES,
    MAX_NODE_LINE_CHARS,
    MERMAID_INIT,
    NODE_EDGE,
    NODE_ID,
    NODE_LABEL,
    NODE_OR_EDGE,
    PROJECT_REPO,
    REQUIRED_CLASSDEFS,
    TITLE,
    WHAT_TERMS,
    WHOM_PATTERNS,
    WORKFLOW_LINK_URL,
    WORKFLOW_STATUS_URL,
    Fence,
)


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


def context_after_render(text: str) -> str:
    """Move the block that writes context.toml behind the block that reads it."""
    write, read = ("\n".join(["```sh", *body, "```"]) for _, body in fenced_blocks(text, "sh"))
    assert text.index(write) < text.index(read)
    return text.replace(write, "", 1).replace(read, f"{read}\n\n{write}", 1)
