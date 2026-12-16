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


@pytest.mark.parametrize("decoy", ["const examples = [OBJECT];", "const base = OBJECT;"])
def test_decoy_cannot_supply_missing_option(tmp_path, decoy):
    """Only direct elements of options can supply a recorded default."""
    other = decoy.replace("OBJECT", "{ name: 'updateNotScheduled', default: true }")
    result = check(tmp_path, other + OPTIONS.replace("updateNotScheduled", "other"))
    assert result.returncode == 1, result.stderr
    assert "updateNotScheduled" in result.stderr
    assert "missing" in result.stderr


def test_typed_options_ignore_unrelated_objects(tmp_path):
    """Ignore other declarations, nested examples and unrecorded options with spreads."""
    typed = OPTIONS.replace("options =", "options: Readonly<RenovateOptions>[] =")
    other = "{ name: 'pin', default: false }"
    source = f"const examples = [{other}]; const base = {other};" + typed.replace(
        "'unrelated'", f"'unrelated', ...extra, example: {other}"
    )
    assert check(tmp_path, source).returncode == 0


@pytest.mark.parametrize(
    "source",
    [
        OPTIONS.replace("const options", "const examples"),
        "function local() {" + OPTIONS + "}",
        OPTIONS + "const options = [];",
        "const options = makeOptions();" + OPTIONS.replace("const options", "const examples"),
        OPTIONS.replace("];", "].concat(extra);"),
    ],
    ids=["missing", "nested", "repeated", "call", "chained"],
)
def test_require_one_top_level_options_array(tmp_path, source):
    """Reject missing, nested, repeated and indirect array initializers."""
    result = check(tmp_path, source)
    assert result.returncode == 2, result.stderr
    assert "const options" in result.stderr


@pytest.mark.parametrize("element", ["...more", "base", "makeOption()", "{},, {}", "{} || base"])
def test_non_object_element(tmp_path, element):
    """Every element must be a complete object literal."""
    result = check(tmp_path, OPTIONS.replace("];", f"{element}];"))
    assert result.returncode == 2, result.stderr
    assert "non-object" in result.stderr


@pytest.mark.parametrize("override", ["...overrides", "[field]: false"])
def test_recorded_option_override(tmp_path, override):
    """A dynamic property could replace a recorded literal."""
    result = check(tmp_path, OPTIONS.replace("default: true", f"default: true, {override}", 1))
    assert result.returncode == 2, result.stderr
    assert "updateNotScheduled" in result.stderr
    assert "spread or computed" in result.stderr


@pytest.mark.parametrize("entry", ["...base, ...{ default: false }", "[field]: 'pin'"])
def test_unknown_option_override(tmp_path, entry):
    """A shared object outside the array cannot establish a dynamic element's value."""
    base = "const base = { name: 'updateNotScheduled', default: true };"
    source = OPTIONS.replace("updateNotScheduled", "other").replace("];", f"{{ {entry} }}];")
    result = check(tmp_path, base + source)
    assert result.returncode == 2, result.stderr
    assert "spread or computed" in result.stderr


@pytest.mark.parametrize("name", ["updateNotScheduled", "pin"])
def test_duplicate_recorded_option(tmp_path, name):
    """Even identical recorded declarations are ambiguous."""
    duplicate = f"{{ name: '{name}', default: true }}"
    result = check(tmp_path, OPTIONS.replace("];", duplicate + "];"))
    assert result.returncode == 1, result.stderr
    assert "duplicate" in result.stderr
    assert name in result.stderr
    assert "missing" not in result.stderr


@pytest.mark.parametrize(
    ("suffix", "kind"),
    [
        ("const extra = [ /* ]", "block comment"),
        ("const extra = 'unfinished", "string"),
        ('const extra = "unfinished', "string"),
        ("const extra = `unfinished", "template literal"),
    ],
)
def test_unterminated_token(tmp_path, suffix, kind):
    """Reject incomplete tokens even after a complete declaration."""
    result = check(tmp_path, OPTIONS + suffix)
    assert result.returncode == 2, result.stderr
    assert f"unterminated {kind}" in result.stderr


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
