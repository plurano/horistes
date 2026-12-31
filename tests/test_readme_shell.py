# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Shell quoting and argument boundaries in the README."""

from __future__ import annotations

import pytest
from readme_checks import context_after_render
from readme_examples import (
    COMMIT_PLACEHOLDER,
    GOOD_ADOPTION,
    GOOD_README,
    LICENCE_TEMPLATE,
    RENDER_COMMAND,
)
from readme_quickstart import start_command_problems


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
