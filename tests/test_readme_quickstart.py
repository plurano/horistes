# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Workflow adoption and caller verification cases."""

from __future__ import annotations

from collections.abc import Callable

import pytest
import render
from readme_checks import (
    _visible_prose,
    _visible_source,
    badge_order_problems,
    context_after_render,
    opening_lines_problems,
)
from readme_examples import (
    ACTIONLINT_LICENCE,
    ADOPTION_LINK,
    CHECKOUT_GUIDANCE,
    COMMIT_COMMAND,
    COMMIT_GUIDANCE,
    COMMIT_PLACEHOLDER,
    GOOD_ADOPTION,
    GOOD_README,
    PROJECT_REPO,
    RENDER_COMMAND,
    TOOLS_GUIDANCE,
    VERSION_SETTING,
)
from readme_quickstart import start_command_problems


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


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Required = '[\"Licence\"]'", 'Required = \'["Licence", "Sign-off"]\''),
        ('NotOwed = "[]"', "NotOwed = '[\"Licence\"]'"),
        ('Apps = "{}"', 'Apps = \'{"Licence": "other-app"}\''),
    ],
    ids=["required-list", "not-owed", "apps"],
)
def test_context_required_checks_must_match_adoption(before: str, after: str) -> None:
    """README without [RequiredChecks] or with different [RequiredChecks] values is refused."""
    table = '\n[RequiredChecks]\nRequired = \'["Licence"]\'\nNotOwed = "[]"\nApps = "{}"'
    assert GOOD_README.count(table) == GOOD_ADOPTION.count(table) == 1
    without_readme = GOOD_README.replace(table, "", 1)
    without_both = (without_readme, GOOD_ADOPTION.replace(table, "", 1))
    assert any(
        "context.toml fields differ" in issue
        for issue in start_command_problems(without_readme, GOOD_ADOPTION)
    )
    assert any(
        ".RequiredChecks.Required" in issue for issue in start_command_problems(*without_both)
    )
    drifted = GOOD_README.replace(before, after, 1)
    issues = start_command_problems(drifted, GOOD_ADOPTION)
    assert any("RequiredChecks" in issue for issue in issues), issues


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
