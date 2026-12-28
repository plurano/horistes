# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Checks on README.md against the shared README presentation standard."""

from __future__ import annotations

from collections.abc import Callable

import pytest
import render
from conftest import ROOT
from readme_checks import (
    ACTIONLINT_LICENCE,
    ADOPTION_LINK,
    CHECKOUT_GUIDANCE,
    COMMIT_COMMAND,
    COMMIT_GUIDANCE,
    COMMIT_PLACEHOLDER,
    ENTRY_LINKS,
    GOOD_ADOPTION,
    GOOD_README,
    LICENCE_TEMPLATE,
    MAX_NODE_LINE_CHARS,
    OPENING,
    PROJECT_REPO,
    RENDER_COMMAND,
    REQUIRED_CLASSDEFS,
    TITLE,
    TOOLS_GUIDANCE,
    VERSION_SETTING,
    _diagram_node_problems,
    _visible_prose,
    _visible_source,
    badge_order_problems,
    badge_workflow_problems,
    diagram_problems,
    fenced_blocks,
    gfm_lines,
    opening_lines_problems,
    start_command_problems,
    title_problems,
    without_governance,
)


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


def context_after_render(text: str) -> str:
    """Move the block that writes context.toml behind the block that reads it."""
    write, read = ("\n".join(["```sh", *body, "```"]) for _, body in fenced_blocks(text, "sh"))
    assert text.index(write) < text.index(read)
    return text.replace(write, "", 1).replace(read, f"{read}\n\n{write}", 1)


@pytest.mark.parametrize("branch", ["trunk", "release/1.x", "dev!", "release-$stable"])
def test_a_custom_branch_name_in_the_start_passes(branch: str) -> None:
    """Every branch name the renderer takes is a valid start."""
    old = 'DefaultBranch = "main"'
    assert GOOD_README.count(old) == 1
    edited = GOOD_README.replace(old, f'DefaultBranch = "{branch}"')
    assert start_command_problems(edited, GOOD_ADOPTION) == []


def test_unquoted_context_heredoc_refused() -> None:
    """Shell expansion would silently change a branch containing a dollar sign."""
    edited = GOOD_README.replace("<<'EOF'", "<<EOF").replace(
        'DefaultBranch = "main"', 'DefaultBranch = "release-$stable"'
    )
    assert any("quoted heredoc" in p for p in start_command_problems(edited, GOOD_ADOPTION))


@pytest.mark.parametrize(
    ("guidance", "expected"),
    [
        ("Before rendering, edit `context.toml`.", "edit"),
        (COMMIT_GUIDANCE, "commit"),
        (
            "Set `DefaultBranch` to your default branch so pushes trigger the check.",
            "DefaultBranch",
        ),
        (
            (
                "For the shared workflow check, add `ubuntu-26.04` to `self-hosted-runner.labels`\n"
                "in `.github/actionlint.yaml`."
            ),
            "actionlint",
        ),
        (ACTIONLINT_LICENCE, "licence"),
    ],
)
def test_workflow_prerequisites_must_be_explained(guidance: str, expected: str) -> None:
    """The example values alone cannot tell adopters what to configure."""
    assert GOOD_README.count(guidance) == 1
    problems = start_command_problems(GOOD_README.replace(guidance, ""), GOOD_ADOPTION)
    assert any(expected in issue for issue in problems), problems


@pytest.mark.parametrize(
    "replacement",
    [
        TOOLS_GUIDANCE.replace("Python 3.12", "Python 3.11"),
        TOOLS_GUIDANCE.replace("Python 3.12", "Python 3.120"),
        TOOLS_GUIDANCE.replace(ADOPTION_LINK, "docs/workflows.md"),
        f"<!-- {TOOLS_GUIDANCE} -->",
        "",
    ],
)
def test_python_prerequisite_before_make_tools(replacement: str) -> None:
    """Readers need the Python version and adoption link before installing tools."""
    edited = GOOD_README.replace(TOOLS_GUIDANCE, replacement)
    assert edited != GOOD_README
    if not replacement:
        edited = edited.replace("## Status", f"{TOOLS_GUIDANCE}\n\n## Status")
    issues = start_command_problems(edited, GOOD_ADOPTION)
    assert any("Python 3.12" in issue and "before make tools" in issue for issue in issues)


@pytest.mark.parametrize("guidance", [CHECKOUT_GUIDANCE, COMMIT_GUIDANCE])
def test_workflow_requires_visible_instructions(guidance: str) -> None:
    """GitHub hides inline and multiline HTML comments from adopters."""
    for replacement in (f"<!-- {guidance} -->", f"<!--\n{guidance}\n-->"):
        changed = GOOD_README.replace(guidance, replacement)
        assert start_command_problems(changed, GOOD_ADOPTION)


@pytest.mark.parametrize(
    "hidden",
    [
        '[unused]: docs/adoption.md "{}"',
        "  [unused]: <docs/adoption.md>\n  '{}'",
        "[unused]: docs/adoption.md ({})",
        '[Guide](docs/adoption.md "{}")',
    ],
)
@pytest.mark.parametrize(
    ("instruction", "expected"),
    [(f"{CHECKOUT_GUIDANCE}.", "Horistes checkout"), (COMMIT_GUIDANCE, "commit replacement")],
)
def test_link_titles_cannot_supply_instructions(
    hidden: str, instruction: str, expected: str
) -> None:
    """A link title alone leaves the checkout or edit step out of the page text."""
    changed = GOOD_README.replace(instruction, f"\n\n{hidden.format(instruction)}\n\n")
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any(expected in issue for issue in issues), issues


@pytest.mark.parametrize(
    "definition",
    ["[guide]: docs/adoption.md\n\n## Status", "## Status\n\n[guide]: docs/adoption.md"],
)
def test_visible_checkout_link_and_emphasis(definition: str) -> None:
    """A visible link can have its definition on either side of the next heading."""
    linked = CHECKOUT_GUIDANCE.replace("reviewed checkout", "**reviewed** [checkout][guide]")
    changed = GOOD_README.replace(CHECKOUT_GUIDANCE, linked)
    changed = changed.replace("## Status", definition)
    assert start_command_problems(changed, GOOD_ADOPTION) == []


def test_reference_image_cannot_supply_checkout_guidance() -> None:
    """A definition in a later section turns the checkout words into image alt text."""
    alt = CHECKOUT_GUIDANCE.replace("`", "")
    changed = GOOD_README.replace(CHECKOUT_GUIDANCE, f"![{alt}][guide]")
    changed = changed.replace("## Status", "## Status\n\n[guide]: docs/assets/call-flow.light.svg")
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("Horistes checkout" in issue for issue in issues), issues


@pytest.mark.parametrize(
    "heading", ["# Other", "##\tOther", "   ##  Other ###", "## Other", "Other\n-----"]
)
def test_context_must_stay_in_workflow_section(heading: str) -> None:
    """A peer or higher heading ends the instructions before the context fence."""
    changed = GOOD_README.replace("```sh", f"{heading}\n\n```sh", 1)
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("does not create `context.toml`" in issue for issue in issues), issues


def test_alternate_section_headings_and_subsection() -> None:
    """Tabs and closing hashes preserve section names, and a subsection keeps its commands."""
    changed = GOOD_README.replace("## Use a workflow", "  ##\tUse a workflow ##")
    changed = changed.replace("```sh", "###\tContext\n\n```sh", 1)
    changed = changed.replace("## Status", "##\tStatus").replace("## How", "##\tHow")
    guide = GOOD_ADOPTION.replace("## Caller templates", "##  Caller templates ###")
    assert start_command_problems(changed, guide) == []
    assert badge_order_problems(changed) == []
    assert opening_lines_problems(changed) == []


def test_context_write_must_be_visible() -> None:
    """A commented-out shell fence leaves the reader without context.toml."""
    changed = GOOD_README.replace("```sh", "<!--\n```sh", 1)
    changed = changed.replace("EOF\n```", "EOF\n```\n-->", 1)
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("does not create `context.toml`" in issue for issue in issues), issues


def test_nonbreaking_space_prevents_context_fence_closure() -> None:
    """A nonbreaking space after the backticks leaves the edit instructions in code."""
    changed = GOOD_README.replace("EOF\n```", "EOF\n```\u00a0", 1)
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("commit replacement" in issue for issue in issues), issues


def test_workflow_heading_and_context_write_must_be_visible() -> None:
    """A comment opened before the heading hides the checkout and its context write."""
    heading = "## Use a workflow"
    end = "EOF\n```"
    assert GOOD_README.index(heading) < GOOD_README.index(end)
    changed = GOOD_README.replace(heading, f"<!--\n{heading}", 1).replace(end, f"{end}\n-->", 1)
    assert start_command_problems(changed, GOOD_ADOPTION) == ["README lacks `## Use a workflow`"]


@pytest.mark.parametrize("closer", ["-->", "--!>"])
def test_visible_comment_delimiters(closer: str) -> None:
    """Preserve line numbers, text after each closer and literal shell content."""
    text = (
        "before<!-- hidden\n```sh\nsecret\n```\n"
        f"{closer}after<!-- first --!> and <!-- second -->last\n"
        "```sh\n<!-- literal --!>\n```\nend<!-- unfinished"
    )
    prose, fences = _visible_source(text)
    assert prose == ["before", "", "", "", "after and last", "", "", "", "end"]
    assert fences == [(5, "sh", ["<!-- literal --!>"])]
    assert _visible_prose("<!--" * 4096, False) == ("", True)


def test_comment_opener_in_context_is_literal() -> None:
    """A TOML comment inside a fence cannot hide the following instructions."""
    changed = GOOD_README.replace("\nEOF\n", "\n# <!--\nEOF\n")
    assert changed != GOOD_README
    assert start_command_problems(changed, GOOD_ADOPTION) == []


def test_checkout_must_precede_context_write() -> None:
    """A consumer checkout or a late correction yields the wrong commit."""
    for replacement in ("From the consumer checkout", ""):
        changed = GOOD_README.replace(CHECKOUT_GUIDANCE, replacement)
        assert start_command_problems(changed, GOOD_ADOPTION)
    without_checkout = GOOD_README.replace(CHECKOUT_GUIDANCE, "")
    late = without_checkout.replace(COMMIT_GUIDANCE, f"{CHECKOUT_GUIDANCE}. {COMMIT_GUIDANCE}")
    assert start_command_problems(late, GOOD_ADOPTION)


@pytest.mark.parametrize(
    "guidance",
    [
        "Before rendering, edit `context.toml`.",
        COMMIT_GUIDANCE,
        "Set `DefaultBranch` to your default branch so pushes trigger the check.",
    ],
)
def test_edit_guidance_must_follow_context_creation(guidance: str) -> None:
    """Instructions before the write would have the reader edit a nonexistent file."""
    assert GOOD_README.count(guidance) == 1
    edited = GOOD_README.replace(guidance, "").replace("```sh", f"{guidance}\n\n```sh", 1)
    issues = start_command_problems(edited, GOOD_ADOPTION)
    assert any("between creation and render" in issue for issue in issues), issues


def test_commit_guidance_must_precede_render() -> None:
    """Moving just the commit instruction below the render fence is too late."""
    end = f"{RENDER_COMMAND}\n```"
    edited = GOOD_README.replace(COMMIT_GUIDANCE, "").replace(end, f"{end}\n\n{COMMIT_GUIDANCE}")
    assert edited.index(RENDER_COMMAND) < edited.index(COMMIT_GUIDANCE)
    assert any("commit" in issue for issue in start_command_problems(edited, GOOD_ADOPTION))


@pytest.mark.parametrize(
    "replacement",
    [
        "`git rev-parse HEAD^{tree}`",
        "git rev-parse HEAD",
        "`git rev-parse HEAD~1`. See `git rev-parse HEAD`",
    ],
)
def test_commit_guidance_requires_exact_inline_command(replacement: str) -> None:
    """Only the instructed command may supply the commit, even beside a correct example."""
    changed = GOOD_README.replace(f"`{COMMIT_COMMAND}`", replacement)
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("commit replacement" in issue for issue in issues), issues


@pytest.mark.parametrize(
    ("change_readme", "change_guide"), [(True, False), (False, True), (True, True)]
)
def test_examples_must_call_the_project_repository(change_readme: bool, change_guide: bool) -> None:
    """Matching examples can still send the licence job to a different project."""
    original = 'Repository = "plurano/horistes"'
    other = 'Repository = "plurano/horistes-fork"'
    assert GOOD_README.count(original) == GOOD_ADOPTION.count(original) == 1
    readme = GOOD_README.replace(original, other) if change_readme else GOOD_README
    guide = GOOD_ADOPTION.replace(original, other) if change_guide else GOOD_ADOPTION
    issues = start_command_problems(readme, guide)
    assert any("plurano/horistes" in issue for issue in issues), issues


def test_context_runner_must_match_adoption() -> None:
    """The licence workflow requires Linux even when its uses target is correct."""
    runner = 'RunnerTag = "ubuntu-26.04"'
    assert GOOD_README.count(runner) == GOOD_ADOPTION.count(runner) == 1
    changed = GOOD_README.replace(runner, 'RunnerTag = "windows-latest"')
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("RunnerTag" in issue for issue in issues), issues


def test_version_guidance_must_match_reviewed_checkout() -> None:
    """Changing only the edit instruction would leave readers with the wrong update ref."""
    changed = GOOD_README.replace(f"Keep `{VERSION_SETTING}`", 'Keep `Version = "unrelated"`')
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("Keep" in issue and VERSION_SETTING in issue for issue in issues), issues


def test_empty_licence_pin_comment_refused() -> None:
    """An empty version leaves the correct commit without a usable update ref."""
    version = f"{VERSION_SETTING}\n"
    assert GOOD_README.count(version) == 1
    changed = GOOD_README.replace(version, 'Version = ""\n', 1)
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("version comment must name one bare ref" in issue for issue in issues), issues


def test_licence_pin_must_match_reviewed_checkout() -> None:
    """An unrelated bare ref points Renovate at a different checkout."""
    changed = GOOD_README.replace(f"{VERSION_SETTING}\n", 'Version = "unrelated"\n', 1)
    issues = start_command_problems(changed, GOOD_ADOPTION)
    assert any("version comment" in issue and "main" in issue for issue in issues), issues


def test_rendered_licence_pin_must_match_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the effective job comment even when the context says main."""
    commit = render.SAMPLE["Shared"]["Commit"]
    target = f"{PROJECT_REPO}/.github/workflows/licence.yml@{commit}"
    caller = f"jobs:\n  licence:\n    uses: {target} # unrelated\n"
    monkeypatch.setattr(render, "render", lambda *_: caller)
    issues = start_command_problems(GOOD_README, GOOD_ADOPTION)
    assert any("version comment" in issue and "main" in issue for issue in issues), issues


def test_rendered_licence_job_must_call_the_project(monkeypatch: pytest.MonkeyPatch) -> None:
    """A correct context cannot compensate for a template calling the wrong repository."""
    commit = render.SAMPLE["Shared"]["Commit"]
    wrong = f"plurano/horistes-fork/.github/workflows/licence.yml@{commit}"
    monkeypatch.setattr(render, "render", lambda *_: f"jobs:\n  licence:\n    uses: {wrong}\n")
    issues = start_command_problems(GOOD_README, GOOD_ADOPTION)
    assert any("plurano/horistes" in issue for issue in issues), issues


@pytest.mark.parametrize("command", ["make\u00a0tools", "\u00a0make tools", "make tools\u00a0"])
def test_make_tools_rejects_non_shell_whitespace(command: str) -> None:
    """A non-breaking space stays part of the command name or argument."""
    readme = GOOD_README.replace("make tools", command)
    guide = GOOD_ADOPTION.replace("make tools", command)
    issues = start_command_problems(readme, guide)
    assert any("make tools" in issue for issue in issues), issues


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
            lambda text: text.replace(COMMIT_PLACEHOLDER, "$(git rev-parse HEAD)", 1),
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
        "literal-commit-expression",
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


@pytest.mark.parametrize("suffix", [" ", "\t"])
def test_shell_continuation_needs_immediate_newline(suffix: str) -> None:
    """The backslash escapes the next character, including a space."""
    changed = GOOD_README.replace("\\\n", f"\\{suffix}\n", 1)
    assert changed != GOOD_README
    assert start_command_problems(changed, GOOD_ADOPTION)


def test_context_filename_rejects_nonbreaking_space() -> None:
    """Nonbreaking space is part of the shell filename."""
    changed = GOOD_README.replace("context.toml <<", "context.toml\N{NO-BREAK SPACE}<<")
    assert changed != GOOD_README
    assert start_command_problems(changed, GOOD_ADOPTION)


def test_shell_comments_are_literal_in_heredoc() -> None:
    """The shell must see the exact terminator, even when it resembles HTML."""
    changed = GOOD_README.replace("\nEOF\n", "\nEOF<!-- end -->\n", 1)
    assert start_command_problems(changed, GOOD_ADOPTION)


def test_checkout_pin_is_editable() -> None:
    """A fixed hash leaves the reader no placeholder to replace."""
    changed = GOOD_README.replace(COMMIT_PLACEHOLDER, "0" * 40, 1)
    assert start_command_problems(changed, GOOD_ADOPTION)


@pytest.mark.parametrize("quote", ["", '"'])
def test_context_filename_continuation(quote: str) -> None:
    """Unquoted and double-quoted words can cross a backslash-newline pair."""
    changed = RENDER_COMMAND.replace("context.toml", f"{quote}context.\\\ntoml{quote}")
    assert not start_command_problems(
        GOOD_README.replace(RENDER_COMMAND, changed), GOOD_ADOPTION.replace(RENDER_COMMAND, changed)
    )


@pytest.mark.parametrize(
    "filename",
    ["'context.\\\ntoml'", "context.\\\\\ntoml", '"context.\\\\\ntoml"'],
    ids=["single-quoted", "escaped", "double-quoted-escaped"],
)
def test_quoted_context_continuation_refused(filename: str) -> None:
    """A single-quoted or escaped backslash cannot join the filename."""
    changed = RENDER_COMMAND.replace("context.toml", filename)
    problems = start_command_problems(
        GOOD_README.replace(RENDER_COMMAND, changed), GOOD_ADOPTION.replace(RENDER_COMMAND, changed)
    )
    assert any("continuation inside" in issue for issue in problems)


def test_indented_render_fence_removes_separator() -> None:
    """Fence indentation cannot separate the command and its first option."""
    changed = GOOD_README.replace("```sh\nmake tools", "  ```sh\nmake tools")
    changed = changed.replace("render \\", "render\\")
    problems = start_command_problems(changed, GOOD_ADOPTION)
    assert any("render--template" in issue for issue in problems)


@pytest.mark.parametrize("left", ["", " "])
@pytest.mark.parametrize("right", ["", "  "])
def test_continuation_preserves_only_existing_spaces(left: str, right: str) -> None:
    """Only a space on either side keeps render and --template separate."""
    original = "render \\\n  --template"
    assert GOOD_README.count(original) == 1
    changed = GOOD_README.replace(original, f"render{left}\\\n{right}--template")
    problems = start_command_problems(changed, GOOD_ADOPTION)
    if left or right:
        assert not problems
    else:
        assert any("render--template" in issue for issue in problems), problems


@pytest.mark.parametrize("separator", ["", "```\n\n```sh\n"])
def test_empty_second_heredoc_refused(separator: str) -> None:
    """A second write truncates the context even across shell fences."""
    assert GOOD_README.count("\nEOF\n") == 1
    changed = GOOD_README.replace("\nEOF\n", f"\nEOF\n{separator}cat > context.toml <<'EOF'\nEOF\n")
    problems = start_command_problems(changed, GOOD_ADOPTION)
    assert any("exactly once" in issue for issue in problems), problems


def test_interleaved_shell_fences() -> None:
    """Keep the install before render in both documents and catch a bash overwrite."""
    install = "```sh\nmake tools"
    readme = GOOD_README.replace(install, "```bash\nmake tools\n```\n\n```sh")
    guide = GOOD_ADOPTION.replace("make tools\n", "make tools\n```\n\n```bash\n")
    assert start_command_problems(readme, guide) == []

    overwrite = "```bash\ncat > context.toml <<'EOF'\nEOF\n```"
    edited = GOOD_README.replace(install, f"{overwrite}\n\n{install}")
    problems = start_command_problems(edited, GOOD_ADOPTION)
    assert any("exactly once" in issue for issue in problems), problems


def test_context_must_end_in_its_own_fence() -> None:
    """A subsequent shell block cannot complete the first block."""
    changed = GOOD_README.replace("\nEOF\n", "\n", 1)
    assert changed != GOOD_README
    assert start_command_problems(changed, GOOD_ADOPTION)


@pytest.mark.parametrize(
    "options",
    [
        f"--context context.toml --template {LICENCE_TEMPLATE}",
        f'--context="./context.toml" --template={LICENCE_TEMPLATE}',
        f"--template={LICENCE_TEMPLATE} --context=context.toml",
    ],
)
def test_render_option_order(options: str) -> None:
    """Equivalent option order and spelling can differ between the two documents."""
    command = f".venv/bin/python tools/render.py render {options} > licence-check.yml"
    readme = GOOD_README.replace(RENDER_COMMAND, command)
    guide = GOOD_ADOPTION.replace(RENDER_COMMAND, command)
    assert start_command_problems(readme, GOOD_ADOPTION) == []
    assert start_command_problems(GOOD_README, guide) == []
    assert start_command_problems(readme, guide) == []
    issues = start_command_problems(context_after_render(readme), guide)
    assert any("before it writes" in issue for issue in issues), issues


@pytest.mark.parametrize(
    "options",
    [
        "--context=context.toml",
        "--context=context.toml --template",
        "--context=context.toml --template=wrong",
        f"--context=wrong --template={LICENCE_TEMPLATE}",
        f"--context=context.toml --context context.toml --template {LICENCE_TEMPLATE}",
        f"--context context.toml --template {LICENCE_TEMPLATE} --template={LICENCE_TEMPLATE}",
        f"--context=context.toml --template={LICENCE_TEMPLATE} --extra",
    ],
)
def test_render_option_errors(options: str) -> None:
    """Matching examples still need exactly one correct value for each option."""
    command = f".venv/bin/python tools/render.py render {options} > licence-check.yml"
    readme = GOOD_README.replace(RENDER_COMMAND, command)
    guide = GOOD_ADOPTION.replace(RENDER_COMMAND, command)
    issues = start_command_problems(readme, guide)
    assert any("--template" in issue or "--context" in issue for issue in issues), issues


@pytest.mark.parametrize(
    "reader",
    [
        "--context=context.toml > licence-check.yml",
        "--context ./context.toml > licence-check.yml",
        "--context=./context.toml > licence-check.yml",
        '--context "context.toml" > licence-check.yml',
        '--context="context.toml">licence-check.yml',
        "--context context.toml> './licence-check.yml'",
        '--context ./context.toml  >"./licence-check.yml"',
        "--context=context.toml\t>\t./licence-check.yml",
    ],
)
def test_context_order_with_quoted_and_attached_options(reader: str) -> None:
    """The context write must precede its use for every supported path spelling."""
    original = "--context context.toml > licence-check.yml"
    assert GOOD_README.count(original) == GOOD_ADOPTION.count(original) == 1
    readme = GOOD_README.replace(original, reader)
    guide = GOOD_ADOPTION.replace(original, reader)
    assert not start_command_problems(readme, guide)
    issues = start_command_problems(context_after_render(readme), guide)
    assert any("before it writes" in issue for issue in issues)


@pytest.mark.parametrize(
    "option",
    [
        '--context="missing.toml"',
        "--context other.toml",
        "--context context.toml/",
        "",
        "--context context.toml --context missing.toml",
    ],
)
def test_matching_commands_must_use_written_context(option: str) -> None:
    """Matching instructions can still pass a missing file or omit the option."""
    original = "--context context.toml"
    readme = GOOD_README.replace(original, option)
    guide = GOOD_ADOPTION.replace(original, option)
    issues = start_command_problems(readme, guide)
    assert any("--context" in issue and "context.toml" in issue for issue in issues), issues


@pytest.mark.parametrize(
    "target",
    ["licence-check.yml # caller", "'./licence-check.yml'\t# don't redirect > elsewhere"],
)
def test_redirect_trailing_comment(target: str) -> None:
    """A shell comment can contain unmatched quotes or apparent redirects."""
    command = RENDER_COMMAND.replace("licence-check.yml", target)
    readme = GOOD_README.replace(RENDER_COMMAND, command)
    assert start_command_problems(readme, GOOD_ADOPTION) == []


@pytest.mark.parametrize(
    "target",
    [
        "licence-check.yml#attached",
        "'licence-check.yml'#attached",
        '"licence-check.yml # quoted"',
        "licence-check.yml '#quoted'",
        r"licence-check.yml \#escaped",
        r"licence-check.yml\ #attached",
    ],
)
def test_redirect_literal_hash(target: str) -> None:
    """An attached, quoted or escaped hash remains part of a word."""
    command = RENDER_COMMAND.replace("licence-check.yml", target)
    readme = GOOD_README.replace(RENDER_COMMAND, command)
    guide = GOOD_ADOPTION.replace(RENDER_COMMAND, command)
    issues = start_command_problems(readme, guide)
    assert any("licence-check.yml" in issue for issue in issues), issues


@pytest.mark.parametrize(
    "reader",
    [
        '--context="context.toml">context.toml',
        "--context context.toml",
        "--context context.toml >> licence-check.yml",
        "--context context.toml > context.toml > licence-check.yml",
        "--context context.toml > licence-check.yml > licence-check.yml",
        "--context context.toml > licence-check.yml extra",
        "--context context.toml 2> licence-check.yml",
        "--context context.toml '>' licence-check.yml",
        r"--context context.toml \> licence-check.yml",
        "--context context.toml # > licence-check.yml",
        "--context context.toml > $output",
        "--context context.toml > licence-check.yml/",
    ],
)
def test_matching_commands_must_redirect_to_caller(reader: str) -> None:
    """Even matching examples must end with one literal redirect to the caller file."""
    original = "--context context.toml > licence-check.yml"
    assert GOOD_README.count(original) == GOOD_ADOPTION.count(original) == 1
    readme = GOOD_README.replace(original, reader)
    guide = GOOD_ADOPTION.replace(original, reader)
    issues = start_command_problems(readme, guide)
    assert any("licence-check.yml" in issue for issue in issues), issues


@pytest.mark.parametrize(
    "command",
    ["", f"{RENDER_COMMAND}\n{RENDER_COMMAND}", RENDER_COMMAND.replace(LICENCE_TEMPLATE, "other")],
)
def test_matching_commands_must_render(command: str) -> None:
    """The examples must render the licence template exactly once."""
    readme = GOOD_README.replace(RENDER_COMMAND, command)
    guide = GOOD_ADOPTION.replace(RENDER_COMMAND, command)
    assert any("render" in issue for issue in start_command_problems(readme, guide))


def test_matching_commands_accept_relative_template_path() -> None:
    """Quoted local paths are equivalent with an explicit current directory."""
    option = f"--template {LICENCE_TEMPLATE}"
    relative = f'--template="./{LICENCE_TEMPLATE}"'
    readme = GOOD_README.replace(option, relative)
    guide = GOOD_ADOPTION.replace(option, relative)
    assert start_command_problems(readme, guide) == []
