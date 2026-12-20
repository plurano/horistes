# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Pin the forge-login grammar across tools that ship as standalone Python files.

An isolated tool cannot import a shared validator. Check every string constant
under tools/ and .config/ after Python joins adjacent literals, including login
heads, bot suffixes and mentions. Exempt only named module-level assignment
values where hold triggers stay wide to fail closed. Tests and workflow YAML
run scripts are out of scope.
"""

import ast
import re
from itertools import islice

import pytest
from conftest import ROOT

LOGIN = "[A-Za-z0-9][A-Za-z0-9-]{0,38}"
HEAD = re.compile(re.escape(LOGIN.removesuffix("{0,38}")))
BOT = re.compile(r"(?:\(\?:|\()?" + re.escape(r"\[bot\]"))
MENTION = re.compile(r"(?<!\S)@(?=[(\[\\])(?:\(\?P<\w+>|\(\?:|\()?")
MAX_FINDINGS = 20
EXEMPTIONS = {
    ("tools/review_state.py", "LIMIT_NOTICE_RE"): (
        "hold trigger: a wider login match holds more reviews (fail-closed)"
    ),
}


def drifts(value: str) -> bool:
    """Check each occurrence against the grammar at its exact literal offset."""
    for head in islice(HEAD.finditer(value), len(value)):
        if not value.startswith(LOGIN, head.start()):
            return True
    for bot in islice(BOT.finditer(value), len(value)):
        if not value.endswith(LOGIN, 0, bot.start()):
            return True
    return any(
        not value.startswith(LOGIN, mention.end())
        for mention in islice(MENTION.finditer(value), len(value))
    )


def module_values(tree: ast.Module) -> dict[str, ast.expr]:
    """Index simple module-level assignments by name."""
    values = {}
    for statement in tree.body:
        match statement:
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                values[name] = value
    return values


def drift_lines(source: str, path: str = "") -> list[int]:
    """Report the first lines of offending string constants, bounded for diagnostics."""
    tree = ast.parse(source)
    exempt = {
        node
        for name, value in module_values(tree).items()
        if (path, name) in EXEMPTIONS
        for node in ast.walk(value)
        if isinstance(node, ast.Constant)
    }
    lines = (
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node not in exempt
        and drifts(node.value)
    )
    return list(islice(lines, MAX_FINDINGS))


@pytest.fixture(scope="module")
def login_scan() -> dict[str, list[int]]:
    """Keep a result even for clean files so the coverage test sees what ran."""
    paths = sorted([*(ROOT / "tools").rglob("*.py"), *(ROOT / ".config").rglob("*.py")])
    results = {}
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        results[relative] = drift_lines(path.read_text(encoding="utf-8"), relative)
    return results


@pytest.mark.parametrize(("path", "name"), EXEMPTIONS)
def test_exemption_names_existing_assignment(path, name):
    """Fail if a hold trigger moves or disappears."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    assert name in module_values(tree)


def test_exemption_only_skips_named_value():
    """Refuse the same drifting literal in a sibling assignment or another file."""
    source = r"""LIMIT_NOTICE_RE = re.compile(r"Hi @(\S+)")
OTHER_RE = re.compile(r"Hi @(\S+)")"""
    assert drift_lines(source, "tools/review_state.py") == [2]
    assert drift_lines(source, "tools/readback.py") == [1, 2]


def test_nested_assignment_cannot_keep_exemption_alive():
    """A local binding cannot replace a missing module-level hold trigger."""
    source = r"""def local():
    LIMIT_NOTICE_RE = re.compile(r"Hi @(\S+)")"""
    assert "LIMIT_NOTICE_RE" not in module_values(ast.parse(source))
    assert drift_lines(source, "tools/review_state.py") == [2]


def test_shipped_login_grammar(login_scan):
    """Name each drifting site by path and line."""
    findings = (f"{path}:{line}" for path, lines in login_scan.items() for line in lines)
    errors = list(islice(findings, MAX_FINDINGS))
    assert not errors, "\n".join(errors)


def test_scan_reaches_login_sites(login_scan):
    """Guard discovery of all five independently shipped copies."""
    assert {
        "tools/merge_train.py",
        "tools/release_plan.py",
        "tools/readback.py",
        "tools/commit_message.py",
        "tools/review_state.py",
    } <= login_scan.keys()
    assert any(path.startswith(".config/") for path in login_scan)


@pytest.mark.parametrize(
    "source",
    [
        repr(r"Hi @(?P<login>[\w-]+)! "),
        repr(r"Hi @(\S+)!"),
        repr(r"[A-Za-z0-9][A-Za-z0-9-]*/x"),
        repr(r"[A-Za-z0-9][A-Za-z0-9-]{0,39}/x"),
        repr(r"\d+\+[a-z0-9-]+\[bot\]@x"),
        repr(r"[A-Za-z0-9][A-Za-z0-9-]+(\[bot\])?"),
        r"""(r"Sorry @"
             r"(?P<budget>[^\s,]+, you've used your own review budget)")""",
        repr(r"@[\w-]+"),
        repr(r"@\S+"),
        repr(r"@(?:\S+)"),
        repr(f"@(({LOGIN}))"),
        repr(r"\w+(\[bot\])?"),
        repr(r"\w+(?:\[bot\])?"),
        repr(f"Hi @{LOGIN} or @" + r"(\S+)"),
    ],
)
def test_refuse_drift(source):
    """A malformed copy anywhere in a literal must fail the source scan."""
    assert drift_lines(source) == [1]


@pytest.mark.parametrize(
    "pattern",
    [
        LOGIN + r"(\[bot\])?",
        LOGIN + r"(?:\[bot\])?",
        f"Hi @(?P<login>{LOGIN})!",
        f"@({LOGIN})",
        f"@(?:{LOGIN})",
        f"@{LOGIN}",
        f"{LOGIN}/x",
        rf"\d+\+{LOGIN}\[bot\]@x",
        r"[^<>\s@]+@[^<>\s@]+",
        r"\S+)@(?P<ref>.+)",
        r"@sha256:",
    ],
)
def test_allow_login_and_unrelated_patterns(pattern):
    """Accept canonical copies and distinguish other uses of the at sign."""
    assert drift_lines(repr(pattern)) == []
