# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The outside linters still refuse what the gate relies on them to refuse.

They run here as the Makefile runs them. A missing linter fails the test:
a skipped linter would read as a green gate.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from conftest import ACTION, CHECKOUT, REUSABLE, ROOT, external, rooted

sys.path.insert(0, str(ROOT / "tools"))
import pins

WORKFLOW = ".github/workflows/licence.yml"
UNPINNED = REUSABLE.replace(CHECKOUT, "actions/checkout@v7")
INJECTION = REUSABLE.replace('test -d "$TARGET"', 'echo "${{ github.event.pull_request.title }}"')
CREDENTIALS = REUSABLE.replace("        with:\n          persist-credentials: false\n", "")
NO_JOB = REUSABLE.replace("    runs-on: ubuntu-24.04\n", "")
IMAGE = "docker://docker.io/library/alpine"
BY_DIGEST = f"{REUSABLE}      - name: Tool\n        uses: {IMAGE}@sha256:{'0123456789abcdef' * 4}\n"
BY_TAG = f"{REUSABLE}      - name: Tool\n        uses: {IMAGE}:3\n"
YAML_GOOD = "---\nkey: value\n"
YAML_BROKEN_SYNTAX = "---\nkey: [unclosed\n"
YAML_RULE_VIOLATION = "---\nkey: " + '"' + "a" * 130 + '"\n'
PY_GOOD = "VALUE: int = 1\n"
PY_LINT_FINDING = "import sys\n"
PY_ISC_GOOD = """\
ITEMS = [
    (
        "a"
        "b"
    ),
]
"""
PY_ISC_FINDING = """\
ITEMS = [
    "a"
    "b",
]
"""
PY_ISORT_BLOCK = """\
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

try:
    from yaml import YAMLError, safe_load_all
except ImportError:
    safe_load_all = None
    YAMLError = Exception
"""


def actionlint(tree, name=WORKFLOW, *options):
    """Run actionlint against the workflow file in the tree."""
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-03-09 category D: runs actionlint
    return subprocess.run(
        [*external("ACTIONLINT", "actionlint"), *options, str(tree.root / name)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def zizmor(tree):
    """Run zizmor offline in pedantic mode against the planted tree root."""
    command = [
        *external("ZIZMOR", "zizmor"),
        "--offline",
        "--strict-collection",
        "--persona",
        "pedantic",
        str(tree.root),
    ]
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-03-09 category D: runs zizmor on tree
    return subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=60, env=pins.offline_env()
    )


def yamllint(tree, *args):
    """Run yamllint in strict mode against the given targets in the tree."""
    cmd = rooted(external("YAMLLINT", "yamllint"))
    target = list(args) if args else ["."]
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-03-09 category D: runs yamllint on tree
    return subprocess.run(
        [*cmd, "--strict", *target],
        cwd=tree.root,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def ruff(tree, *args):
    """Run ruff against the planted tree."""
    cmd = rooted(external("RUFF", "ruff"))
    subcommand = list(args) if args else ["check", "."]
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-03-09 category D: runs ruff on tree
    return subprocess.run(
        [*cmd, *subcommand],
        cwd=tree.root,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_planted_fixtures_differ_from_the_good_one():
    """Planted defect fixtures differ from the baseline passing fixtures."""
    assert len({REUSABLE, UNPINNED, INJECTION, CREDENTIALS, NO_JOB, BY_DIGEST, BY_TAG}) == 7
    assert len({YAML_GOOD, YAML_BROKEN_SYNTAX, YAML_RULE_VIOLATION}) == 3
    assert len({PY_GOOD, PY_LINT_FINDING}) == 2
    assert len({PY_ISC_GOOD, PY_ISC_FINDING}) == 2


def test_good_workflow_and_action_pass_both_linters(tree):
    tree.write({WORKFLOW: REUSABLE, "actions/draft-stop/action.yml": ACTION})
    assert actionlint(tree).returncode == 0, actionlint(tree).stdout
    done = zizmor(tree)
    assert done.returncode == 0, done.stdout
    assert "No findings to report" in done.stdout


def test_image_named_by_digest_passes_both_linters(tree):
    tree.write({WORKFLOW: BY_DIGEST})
    assert actionlint(tree).returncode == 0, actionlint(tree).stdout
    done = zizmor(tree)
    assert done.returncode == 0, done.stdout
    assert "No findings to report" in done.stdout


def test_zizmor_runs_offline_under_an_empty_token(tree, monkeypatch):
    """An empty GH_TOKEN or GITHUB_TOKEN in the caller's shell does not stop the offline run."""
    monkeypatch.setenv("GH_TOKEN", "")
    monkeypatch.setenv("GITHUB_TOKEN", "")
    done = zizmor(tree.write({WORKFLOW: REUSABLE}))
    assert "cannot be empty" not in done.stderr, done.stderr
    assert done.returncode == 0, done.stdout + done.stderr
    assert "No findings to report" in done.stdout


def test_zizmor_finding_survives_an_empty_token(tree, monkeypatch):
    """The token names are dropped, not the check: a planted finding is still refused."""
    monkeypatch.setenv("GH_TOKEN", "")
    done = zizmor(tree.write({WORKFLOW: UNPINNED}))
    assert done.returncode in pins.FINDING_CODES[1:], done.stderr
    assert "[unpinned-uses]" in done.stdout


@pytest.mark.parametrize(
    ("workflow", "finding"),
    [
        (UNPINNED, "unpinned-uses"),
        (INJECTION, "template-injection"),
        (CREDENTIALS, "artipacked"),
        (BY_TAG, "unpinned-images"),
    ],
    ids=["tag-pinned-action", "script-injection", "persisted-credentials", "tag-pinned-image"],
)
def test_zizmor_refuses(tree, workflow, finding):
    done = zizmor(tree.write({WORKFLOW: workflow}))
    assert done.returncode != 0
    assert f"[{finding}]" in done.stdout


@pytest.mark.parametrize(
    ("workflow", "finding"),
    [(INJECTION, "potentially untrusted"), (NO_JOB, '"runs-on" section is missing')],
    ids=["script-injection", "job-without-runner"],
)
def test_actionlint_refuses(tree, workflow, finding):
    done = actionlint(tree.write({WORKFLOW: workflow}))
    assert done.returncode != 0
    assert finding in done.stdout


@pytest.mark.parametrize(
    ("content", "finding"),
    [
        (YAML_BROKEN_SYNTAX, "syntax error"),
        (YAML_RULE_VIOLATION, "line-length"),
    ],
    ids=["broken-yaml-syntax", "config-rule-violation"],
)
def test_yamllint_refuses_planted_defects(tree, content, finding):
    """yamllint fails on broken syntax and rule violations, and passes clean YAML."""
    tree.write({".yamllint.yaml": (ROOT / ".yamllint.yaml").read_text(encoding="utf-8")})
    good = yamllint(tree.write({"doc.yml": YAML_GOOD}))
    assert good.returncode == 0, good.stdout
    bad = yamllint(tree.write({"doc.yml": content}))
    assert bad.returncode != 0
    assert finding in bad.stdout


def test_ruff_refuses_a_planted_lint_finding(tree):
    """ruff check fails on a planted lint defect and passes clean Python source."""
    tree.write({"ruff.toml": (ROOT / "ruff.toml").read_text(encoding="utf-8")})
    good = ruff(tree.write({"sample.py": PY_GOOD}))
    assert good.returncode == 0, good.stdout + good.stderr
    bad = ruff(tree.write({"sample.py": PY_LINT_FINDING}))
    assert bad.returncode != 0
    assert "F401" in bad.stdout


def _check_mccabe(tree, *paths: str):
    return ruff(
        tree,
        "check",
        "--isolated",
        "--no-cache",
        "--select",
        "C901",
        "--config",
        "lint.mccabe.max-complexity=10",
        "--output-format",
        "concise",
        *paths,
    )


def test_owned_files_stay_under_mccabe_cap(tree):
    """Keep the required-checks judge and its integration within the HISS-04 cap."""
    owned = (
        "tools/required_checks.py",
        "tools/required_checks_config.py",
        "tools/required_checks_selftest.py",
        "tools/required_checks_session.py",
        "tools/required_checks_snapshot.py",
        "tools/render.py",
        "tools/forge.py",
        "tests/test_required_checks.py",
    )
    done = _check_mccabe(tree, *(str(ROOT / path) for path in owned))
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("branches", "expected_exit"),
    [(0, 0), (9, 0), (10, 1)],
    ids=["plain-function", "at-cap", "above-cap"],
)
def test_ruff_mccabe_cap_accepts_and_rejects_planted_functions(tree, branches, expected_exit):
    """A function over the cap produces a C901 diagnostic naming that function."""
    decisions = "".join(f"    if value == {i}:\n        return {i}\n" for i in range(branches))
    tree.write({"sample.py": f"def planted(value):\n{decisions}    return -1\n"})
    done = _check_mccabe(tree, "sample.py")
    assert done.returncode == expected_exit, done.stdout + done.stderr
    if expected_exit:
        assert "C901 `planted` is too complex (11 > 10)" in done.stdout


def test_ruff_isort_force_sort_within_sections_both_directions(tree):
    """The try/except import block passes with false and fails with true."""
    base = (ROOT / "ruff.toml").read_text(encoding="utf-8")
    assert "force-sort-within-sections = false" in base

    tree.write({"ruff.toml": base, "sample.py": PY_ISORT_BLOCK})
    passes = ruff(tree, "check", "--select", "I001", ".")
    assert passes.returncode == 0, passes.stdout + passes.stderr

    forced = base.replace(
        "force-sort-within-sections = false",
        "force-sort-within-sections = true",
    )
    tree.write({"ruff.toml": forced})
    fails = ruff(tree, "check", "--select", "I001", ".")
    assert fails.returncode != 0
    assert "I001" in fails.stdout


def test_ruff_isc_select_both_directions(tree):
    """PY_ISC_GOOD passes and PY_ISC_FINDING fails under ISC; passes without ISC."""
    base = (ROOT / "ruff.toml").read_text(encoding="utf-8")
    select_line = ""
    for line in base.splitlines():
        if line.startswith("select ="):
            select_line = line
            break
    assert '"ISC"' in select_line

    tree.write({"ruff.toml": base, "sample.py": PY_ISC_GOOD})
    good = ruff(tree)
    assert good.returncode == 0, good.stdout + good.stderr

    bad = ruff(tree.write({"sample.py": PY_ISC_FINDING}))
    assert bad.returncode != 0
    assert "ISC004" in bad.stdout

    without_isc = base.replace(select_line, select_line.replace(', "ISC"', ""))
    tree.write({"ruff.toml": without_isc})
    passed = ruff(tree)
    assert passed.returncode == 0, passed.stdout + passed.stderr


def test_ruff_config_flag_overrides_nested_and_dot_configs(tree):
    """The --config flag forces ruff.toml over nested pyproject.toml and root .ruff.toml."""
    base = (ROOT / "ruff.toml").read_text(encoding="utf-8")
    tree.write(
        {
            "ruff.toml": base,
            "sub/pyproject.toml": (
                '[tool.ruff]\nline-length = 100\n[tool.ruff.lint]\nselect = ["E"]\n'
            ),
            "sub/sample.py": PY_ISC_FINDING,
        }
    )
    passes_nested = ruff(tree, "check", ".")
    assert passes_nested.returncode == 0, passes_nested.stdout + passes_nested.stderr
    fails_nested = ruff(tree, "check", "--config", "ruff.toml", ".")
    assert fails_nested.returncode != 0
    assert "ISC004" in fails_nested.stdout

    (tree.root / "sub" / "pyproject.toml").unlink()
    tree.write({".ruff.toml": '[lint]\nselect = ["E"]\n'})
    passes_dot = ruff(tree, "check", ".")
    assert passes_dot.returncode == 0, passes_dot.stdout + passes_dot.stderr
    fails_dot = ruff(tree, "check", "--config", "ruff.toml", ".")
    assert fails_dot.returncode != 0
    assert "ISC004" in fails_dot.stdout


def _recipe(makefile: str, target: str) -> list[str]:
    """The recipe lines of target (lines starting with a tab after the line starting <target>:)."""
    recipe: list[str] = []
    found = False
    for line in makefile.splitlines():
        if not found:
            if line.startswith(f"{target}:"):
                found = True
        else:
            if line.startswith("\t"):
                recipe.append(line.removeprefix("\t"))
            else:
                break
    return recipe


def test_makefile_runs_zizmor_without_the_token_names():
    """The gate's zizmor line drops exactly the names tools/pins.py drops, in its order."""
    recipe = _recipe((ROOT / "Makefile").read_text(encoding="utf-8"), "lint-workflows")
    found = [at for at, line in enumerate(recipe) if "/zizmor --offline" in line]
    assert len(found) == 1, recipe
    at = found[0]
    joined = recipe[at - 1] + recipe[at] if at and recipe[at - 1].endswith("\\") else recipe[at]
    words = joined.replace("\\", " ").split()
    assert words[0] == "env", words
    dropped = tuple(words[n + 1] for n, word in enumerate(words[:-1]) if word == "-u")
    assert dropped == pins.TOKENS, words


def test_makefile_lint_python_recipe_passes_config_flag():
    """Makefile lint-python recipe passes --config ruff.toml to ruff check and format."""
    content = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = _recipe(content, "lint-python")
    assert "$(BIN)/ruff check --config ruff.toml tools tests fuzz" in recipe
    assert "$(BIN)/ruff format --check --config ruff.toml tools tests fuzz" in recipe
    verify_prereqs: list[str] = []
    lines = content.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("verify:"):
            curr = line
            idx = i
            verify_prereqs.extend(curr.split(":", 1)[1].removesuffix("\\").split())
            while curr.endswith("\\") and idx + 1 < len(lines):
                idx += 1
                curr = lines[idx]
                verify_prereqs.extend(curr.removesuffix("\\").split())
            break
    assert "lint-python" in verify_prereqs
    for line in content.splitlines():
        if "$(BIN)/ruff check" in line or "$(BIN)/ruff format" in line:
            assert "--config ruff.toml" in line


def test_rooted_reads_a_relative_tool_path_from_the_checkout() -> None:
    """Positive: a Makefile path such as `.venv/bin/ruff` is read from the checkout."""
    assert rooted([".venv/bin/ruff", "check"]) == [str(ROOT / ".venv/bin/ruff"), "check"]


@pytest.mark.parametrize(
    "head", ["ruff", os.path.abspath("bin/ruff")], ids=["bare-name", "absolute"]
)
def test_rooted_keeps_a_bare_name_or_absolute_path(head: str) -> None:
    """Negative: a name found on PATH, or an absolute path, is passed through."""
    assert rooted([head, "check"]) == [head, "check"]


def test_rooted_reads_the_makefile_separator_under_a_backslash_sep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boundary: where `os.sep` is a backslash, the Makefile's `/` path is still rooted."""
    monkeypatch.setattr(os, "sep", "\\")
    assert rooted([".venv/bin/ruff"]) == [str(ROOT / ".venv/bin/ruff")]
    assert rooted(["ruff"]) == ["ruff"]
