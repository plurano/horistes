# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the Renovate drift check against synthetic option declarations."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT

FIXTURE = ROOT / "tests/fixtures/update-bot/renovate-defaults.json"
TOOL = ROOT / "tools/renovate_defaults.py"
OPTIONS = """\
const options = [
  { name: "updateNotScheduled", description: "ignore } and default: false", default: true },
  { name: 'pin', default: {
      groupName: 'Pin Dependencies', groupSlug: 'pin-dependencies',
      example: { groupSlug: 'ignore' },
    } },
  { name: 'pinDigest', /* default: {} */ default: {
      groupSlug: 'pin-dependencies',
      groupName: 'Pin Dependencies',
    } },
  { name: 'unrelated', default: true },
];
"""


def check(tmp_path: Path, source: str, fixture: Path = FIXTURE) -> subprocess.CompletedProcess[str]:
    """Invoke the public command with a local, synthetic index.ts."""
    index = tmp_path / "index.ts"
    index.write_text(source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-B", TOOL, "check", fixture, index],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def test_matching_defaults_ignore_line_moves(tmp_path):
    """Source lines locate the original facts but may move in another release."""
    result = check(tmp_path, OPTIONS)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("field", ["version", "file", "line"])
def test_missing_provenance_fails_even_when_values_match(tmp_path, field):
    """Keep the original source traceable after a fixture edit."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    record = data["facts"]["pinDigest.groupSlug"] if field == "line" else data
    del record[field]
    planted = tmp_path / "defaults.json"
    planted.write_text(json.dumps(data), encoding="utf-8")
    result = check(tmp_path, OPTIONS, planted)
    assert result.returncode == 2
    assert field in result.stderr


@pytest.mark.parametrize(
    ("before", "after", "fact"),
    [
        ("default: true", "default: false", "updateNotScheduled"),
        ('"updateNotScheduled"', '"other"', "updateNotScheduled"),
        ("default: true", "other: true", "updateNotScheduled"),
        ("default: true", "default: 'true'", "updateNotScheduled"),
        ("default: true", "default: true && flag", "updateNotScheduled"),
        ("groupName: 'Pin Dependencies'", "groupName: 'New'", "pin.groupName"),
        ("groupSlug: 'pin-dependencies'", "groupSlug: 'new'", "pin.groupSlug"),
        (
            "groupSlug: 'pin-dependencies'",
            "other: { groupSlug: 'pin-dependencies' }",
            "pin.groupSlug",
        ),
        ("default: true", "default: true, ...overrides", "updateNotScheduled"),
        ("default: true", "default: true, default: false", "updateNotScheduled"),
        ("'pinDigest'", "'other'", "pinDigest.groupName"),
    ],
)
def test_planted_change_or_missing_default(tmp_path, before, after, fact):
    """Reject missing, nonliteral and changed defaults without borrowing a nearby value."""
    result = check(tmp_path, OPTIONS.replace(before, after, 1))
    assert result.returncode == 1, result.stderr
    assert fact in result.stderr


def test_all_drifting_facts_are_named(tmp_path):
    """Both update types have independent defaults, even when their values agree."""
    source = OPTIONS.replace("Pin Dependencies", "New").replace("pin-dependencies", "new")
    result = check(tmp_path, source)
    assert result.returncode == 1, result.stderr
    for kind in ("pin", "pinDigest"):
        for key in ("groupName", "groupSlug"):
            assert f"{kind}.{key}" in result.stderr


@pytest.mark.parametrize("suffix", ["}", "[", "(]"])
def test_malformed_source_cannot_pass(tmp_path, suffix):
    """Do not accept an incomplete download despite matching declarations."""
    result = check(tmp_path, OPTIONS + suffix)
    assert result.returncode == 2
    assert "TypeScript" in result.stderr


def test_source_size_limit(tmp_path):
    """Accept exactly the byte limit and reject a valid-looking prefix past it."""
    source = OPTIONS.ljust(1_048_576)
    assert check(tmp_path, source).returncode == 0
    result = check(tmp_path, source + " ")
    assert result.returncode == 2
    assert "exceeds" in result.stderr
