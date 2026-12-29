# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""README presentation and diagram regressions."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from conftest import ROOT
from readme_checks import (
    _diagram_node_problems,
    badge_order_problems,
    badge_workflow_problems,
    diagram_problems,
    fenced_blocks,
    gfm_lines,
    opening_lines_problems,
    title_problems,
    without_governance,
)
from readme_examples import (
    ENTRY_LINKS,
    GOOD_ADOPTION,
    GOOD_README,
    MAX_NODE_LINE_CHARS,
    OPENING,
    REQUIRED_CLASSDEFS,
    TITLE,
)
from readme_quickstart import start_command_problems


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


def test_planted_title_repeated_in_status_refused() -> None:
    """The second badge block must not introduce a second project title."""
    mutated = GOOD_README.replace("<!-- 6 support -->", f"{TITLE}\n  <!-- 6 support -->")
    assert any("repeats" in item for item in title_problems(mutated))


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (
            lambda text: (
                text.replace("<!-- 2 CI/build -->", "<!-- SWAP -->", 1)
                .replace("<!-- 5 licence -->", "<!-- 2 CI/build -->", 1)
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
    "marker",
    [
        "<!-- 1release/version -->",
        "<!-- +1 release/version -->",
        "<!-- 1 release/version --> extra",
        "<!-- 1 release/version --> <!-- extra -->",
        "<!-- 1 release/version --!> extra -->",
        pytest.param("<!-- 1 release/version" + " " * 4096 + "x", id="unterminated"),
    ],
)
def test_badge_group_comment_grammar(marker: str) -> None:
    """Only a standalone numbered marker may introduce the release badge."""
    original = "<!-- 1 release/version -->"
    edited = GOOD_README.replace(original, marker)
    assert edited != GOOD_README
    assert badge_order_problems(edited)
    assert any("one sentence" in issue for issue in opening_lines_problems(edited))


def test_badge_group_comment_spacing() -> None:
    """Only the separator between the number and label is mandatory."""
    compact = GOOD_README.replace("<!-- 1 release/version -->", "<!--1\trelease/version-->")
    assert compact != GOOD_README
    assert badge_order_problems(compact) == opening_lines_problems(compact) == []


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("## Status", "## Other", "Status"),
        ("## Status", "## Status\n\n## Other", "Status"),
        ("## Status", "##\tStatus ###\n\n## Status", "Status"),
        ("## Use a workflow", "## Use a workflow\n\n## Status", "Status"),
        ("<!-- 3 security/scorecard -->", "<!-- 3 other -->", "mislabelled"),
        ("<!-- 6 support -->", "<!-- 2 CI/build -->", "in order"),
        ("<!-- 4 standards -->", "", "groups"),
        ("HISS--21-06b6d4?style=for-the-badge", "HISS--21-06b6d4?style=flat", "style="),
        (
            "labelColor=111a35)](https://discord.gg",
            "labelColor=000000)](https://discord.gg",
            "labelColor=",
        ),
        ("](LICENSE)", "](AGENTS.md)", "destinations"),
        ("https://ko-fi.com/lusoris", "https://ko-fi.com/other", "destinations"),
        ("[![Code scanning]", "[Code scanning]", "destinations"),
        (ENTRY_LINKS, f"{ENTRY_LINKS}\n[![Extra](extra.svg)](LICENSE)", "outside"),
    ],
)
def test_planted_badge_section_violations_refused(before: str, after: str, expected: str) -> None:
    """Reject missing sections, damaged group markers, changed links and stray badges."""
    assert before in GOOD_README
    problems = badge_order_problems(GOOD_README.replace(before, after, 1))
    assert any(expected in item for item in problems), problems


def test_planted_status_before_instructions_refused() -> None:
    """Keep the secondary badges after the reader's getting-started instructions."""
    opening, instructions = GOOD_README.split("## Use a workflow")
    steps, status = instructions.split("## Status")
    mutated = f"{opening}## Status{without_governance(status)}## Use a workflow{steps}"
    assert any("Status" in item for item in badge_order_problems(mutated))


@pytest.mark.parametrize("copies", [0, 2])
def test_planted_wrong_header_badge_count_refused(copies: int) -> None:
    """Neither two nor four opening badges satisfy the three-badge limit."""
    licence = next(line for line in gfm_lines(GOOD_README) if "[![Licence]" in line)
    mutated = GOOD_README.replace(licence, "\n".join([licence] * copies))
    problems = badge_order_problems(mutated)
    assert any("exactly three" in item for item in problems), problems


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda text: text.replace("ci.yml", "no-such-workflow.yml"), "does not exist"),
        (lambda text: text.replace("ci.yml", "pins.yml"), "no `push` trigger"),
        (lambda text: text.replace("ci.yml", "licence.yml"), "no `push` trigger"),
        (lambda text: text.replace("ci.yml?", "licence-check.yml?", 1), "differs from link"),
        (lambda text: text.replace("codeql.yml?", "ci.yml?", 1), "differs from link"),
    ],
    ids=["missing-workflow", "non-push-workflow", "reusable-only-workflow", "header", "status"],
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
    "line",
    [
        "repo ==> missing",
        "repo ==> caller",
        "repo --!> caller",
        "repo --> caller ==> missing",
        "repo",
        "%%{init: {}}%%",
    ],
)
def test_unsupported_diagram_lines_refused(line: str) -> None:
    """An extra line must use the same grammar as the checked declarations and edges."""
    edited = GOOD_README.replace("flowchart TD", f"flowchart TD\n  {line}", 1)
    problems = diagram_problems(edited)
    assert any("unsupported" in issue and line in issue for issue in problems), problems


@pytest.mark.parametrize(
    "edge",
    ["repo -->|push| caller", "repo -->|push| caller;", "repo -->|update[bot]| caller --> check"],
)
def test_diagram_labelled_edge(edge: str) -> None:
    """A pipe label belongs to its edge, including text that looks like a node."""
    edited = GOOD_README.replace("repo --> caller --> shared --> check", edge)
    assert edited != GOOD_README
    assert diagram_problems(edited) == []


def test_diagram_trailing_semicolon() -> None:
    """Allow one terminator without swallowing a second statement."""
    edge = "repo --> caller --> shared --> check"
    assert edge in GOOD_README
    assert diagram_problems(GOOD_README.replace(edge, f"{edge};")) == []
    assert diagram_problems(GOOD_README.replace(edge, f"{edge}; repo --> missing"))


@pytest.mark.parametrize(
    "edge", ["missing -->|push| caller", "repo -->|push| missing;", "repo --> missing;"]
)
def test_diagram_unknown_edge_endpoints(edge: str) -> None:
    """A label or terminator must leave both endpoints subject to declaration checks."""
    edited = GOOD_README.replace("repo --> caller --> shared --> check", edge)
    problems = diagram_problems(edited)
    assert any("undeclared node `missing`" in issue for issue in problems), problems


@pytest.mark.parametrize("node", ["repo", "caller", "shared", "check", "renovate"])
def test_edge_requires_a_declared_node(node: str) -> None:
    """Keep the edges but remove a source, intermediate or destination declaration."""
    declaration = next(
        line for line in gfm_lines(GOOD_README) if line.strip().startswith(f"{node}[")
    )
    problems = diagram_problems(GOOD_README.replace(declaration, "", 1))
    assert any(f"`{node}`" in issue and "undeclared" in issue for issue in problems), problems


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (OPENING, "Reuse GitHub Actions workflows and Renovate presets.", "whom Horistes is for"),
        (OPENING, "Keep your repository up to date.", "what Horistes provides"),
        (OPENING, f"**{OPENING}**", "plain sentence"),
        (OPENING, f"*{OPENING}*", "plain sentence"),
        (OPENING, f"{OPENING} Start here.", "plain sentence"),
        (OPENING, OPENING.replace("Reuse", "Reuse " + "many " * 20), "plain sentence"),
        (OPENING, f"{OPENING}\n\n  Another line.", "one sentence"),
        (OPENING, "", "plain sentence"),
        (OPENING, f"<!-- 1 release/version -->\n  {OPENING}", "plain sentence"),
        (ENTRY_LINKS, f"{OPENING}\n\n{ENTRY_LINKS}", "entry links"),
        ("[Adopt](docs/adoption.md)", "", "entry links"),
    ],
)
def test_planted_opening_lines_violations_refused(before: str, after: str, expected: str) -> None:
    """Reject misplaced, formatted or vague introductions and displaced entry links."""
    assert before in GOOD_README
    problems = opening_lines_problems(GOOD_README.replace(before, after, 1))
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


@pytest.mark.parametrize(
    "node", ["ci[Build step]", 'ci(["Build step"])', "ci([Build step])", "ci>Build step]"]
)
def test_diagram_role_on_alternative_shapes(node: str) -> None:
    """An unclassified node cannot hide beside a valid one."""
    lines = ['ok["Known"]:::step', node]
    assert any("lacks a standard" in issue for issue in _diagram_node_problems(lines))
    assert _diagram_node_problems([lines[0], f"{node}:::step"]) == []


def test_diagram_ignores_comment_lines() -> None:
    """A full-line comment cannot declare nodes or reference endpoints."""
    edited = GOOD_README.replace("flowchart TD", "flowchart TD\n  %% helper(context) --> missing")
    assert diagram_problems(edited) == []


def test_dotted_edge_label_is_not_a_node() -> None:
    """Brackets in a quoted edge label do not declare a node."""
    edited = GOOD_README.replace('-. "pull request" .->', '-. "update[bot]" .->')
    assert edited != GOOD_README
    assert diagram_problems(edited) == []


def test_diagram_arrows_are_not_nodes() -> None:
    """Both kinds of arrows can touch their endpoints."""
    lines = ['a["A"]:::input-->b>"B"]:::step', "b-.->a"]
    assert _diagram_node_problems(lines) == []


def test_diagram_checks_the_seventeenth_label_line() -> None:
    """The width limit applies even after sixteen short lines."""
    label = "short<br/>" * 16 + "x" * MAX_NODE_LINE_CHARS
    assert _diagram_node_problems([f'ci["{label}"]:::step']) == []
    issues = _diagram_node_problems([f'ci["{label}x"]:::step'])
    assert any("exceeds 35 chars" in issue for issue in issues)
