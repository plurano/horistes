# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the Renovate drift check against synthetic package schemas."""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ROOT
from renovate_defaults import MAX_BYTES, MAX_FACTS, main

FIXTURE = ROOT / "tests/fixtures/update-bot/renovate-defaults.json"


@pytest.fixture
def schema():
    """Give each test independent defaults, including an unrelated matching example."""
    return {
        "definitions": {
            "updateNotScheduled": {"default": True},
            "pin": {"default": {"groupName": "Pin Dependencies", "groupSlug": "pin-dependencies"}},
            "pinDigest": {
                "default": {"groupName": "Pin Dependencies", "groupSlug": "pin-dependencies"}
            },
        },
        "properties": {"updateNotScheduled": {"default": True}},
    }


def check(tmp_path: Path, source: str, fixture: Path = FIXTURE) -> SimpleNamespace:
    """Run the public command in process with a local, synthetic schema."""
    schema_file = tmp_path / "renovate-schema.json"
    schema_file.write_text(source, encoding="utf-8")
    stderr = io.StringIO()
    argv = ["renovate_defaults.py", "check", str(fixture), str(schema_file)]
    with contextlib.redirect_stderr(stderr), pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", argv)
        try:
            code = main()
        except SystemExit as stop:
            code = stop.code
    return SimpleNamespace(returncode=code, stderr=stderr.getvalue())


def check_fixture(tmp_path, schema, data):
    """Run a planted fixture against a synthetic schema."""
    planted = tmp_path / "defaults.json"
    planted.write_text(json.dumps(data), encoding="utf-8")
    return check(tmp_path, json.dumps(schema), planted)


def test_matching_defaults(tmp_path, schema):
    """All five recorded defaults match their own paths."""
    result = check(tmp_path, json.dumps(schema))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("value", [False, 1, "true", None, {"default": True}, [True]])
def test_changed_or_nonliteral_default(tmp_path, schema, value):
    """Even the number 1 must not match the boolean true."""
    schema["definitions"]["updateNotScheduled"]["default"] = value
    result = check(tmp_path, json.dumps(schema))
    assert result.returncode == 1, result.stderr
    assert "updateNotScheduled:" in result.stderr
    assert "definitions.updateNotScheduled.default" in result.stderr


@pytest.mark.parametrize("option", ["pin", "pinDigest"])
@pytest.mark.parametrize("field", ["groupName", "groupSlug"])
def test_changed_group_field(tmp_path, schema, option, field):
    """A change to either update type names only the affected fact."""
    schema["definitions"][option]["default"][field] = "changed"
    result = check(tmp_path, json.dumps(schema))
    assert result.returncode == 1, result.stderr
    assert f"{option}.{field}:" in result.stderr
    assert f"definitions.{option}.default.{field}" in result.stderr
    assert len(result.stderr.splitlines()) == 1


@pytest.mark.parametrize(
    "replacement",
    [
        None,
        {},
        {"default": []},
        {"default": {"nested": {"groupName": "Pin Dependencies", "groupSlug": "pin-dependencies"}}},
    ],
)
def test_missing_group_fields(tmp_path, schema, replacement):
    """Report both missing fields even if a nested object contains matching values."""
    schema["definitions"]["pin"] = replacement
    result = check(tmp_path, json.dumps(schema))
    assert result.returncode == 1, result.stderr
    for field in ("groupName", "groupSlug"):
        assert f"pin.{field}:" in result.stderr
        assert f"definitions.pin.default.{field}" in result.stderr


def test_missing_definition(tmp_path, schema):
    """A matching value under properties cannot supply a missing definition."""
    del schema["definitions"]["updateNotScheduled"]
    result = check(tmp_path, json.dumps(schema))
    assert result.returncode == 1, result.stderr
    assert "updateNotScheduled:" in result.stderr
    assert "definitions.updateNotScheduled.default" in result.stderr


@pytest.mark.parametrize("source", ["[]", "{}", '{"definitions":null}', '{"definitions":[]}'])
def test_missing_definitions_object(tmp_path, source):
    """Distinguish an unusable schema from drift within a definitions object."""
    result = check(tmp_path, source)
    assert result.returncode == 2, result.stderr
    assert "definitions" in result.stderr


@pytest.mark.parametrize("source", ['{"definitions":', "[" * 2000])
def test_malformed_schema(tmp_path, source):
    """Reject truncated and excessively nested JSON."""
    result = check(tmp_path, source)
    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("extra", ['"x":NaN', '"definitions":{}'])
def test_invalid_json_cannot_hide_behind_matching_defaults(tmp_path, schema, extra):
    """Reject nonstandard numbers and duplicate keys even if the last values match."""
    source = "{" + extra + "," + json.dumps(schema)[1:]
    result = check(tmp_path, source)
    assert result.returncode == 2, result.stderr
    assert "JSON" in result.stderr


def test_schema_size_limit(tmp_path, schema):
    """Accept exactly the byte limit and reject even one extra whitespace byte."""
    source = json.dumps(schema).ljust(MAX_BYTES)
    assert check(tmp_path, source).returncode == 0
    result = check(tmp_path, source + " ")
    assert result.returncode == 2
    assert "exceeds" in result.stderr


@pytest.mark.parametrize("field", ["version", "package", "file", "path"])
def test_missing_provenance(tmp_path, schema, field):
    """Keep the original package and each fact traceable after a fixture edit."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    record = data["facts"]["pinDigest.groupSlug"] if field == "path" else data
    del record[field]
    result = check_fixture(tmp_path, schema, data)
    assert result.returncode == 2
    assert field in result.stderr


def test_misdirected_path(tmp_path, schema):
    """Identical values at sibling paths cannot mask a mislabelled fact."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["facts"]["pin.groupName"]["path"] = "definitions.pinDigest.default.groupName"
    result = check_fixture(tmp_path, schema, data)
    assert result.returncode == 2
    assert "pin.groupName" in result.stderr


@pytest.mark.parametrize("name", ["", "pin.", ".groupName", "pin.group.name"])
def test_invalid_fact_name(tmp_path, schema, name):
    """Only an option and at most one direct field can identify a fact."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["facts"][name] = data["facts"].pop("pin.groupName")
    result = check_fixture(tmp_path, schema, data)
    assert result.returncode == 2
    assert "fact name" in result.stderr


@pytest.mark.parametrize("fact", [None, {"value": 1}, {"value": []}])
def test_invalid_fact_value(tmp_path, schema, fact):
    """A malformed fixture cannot redefine the types compared by the checker."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["facts"]["updateNotScheduled"] = fact
    result = check_fixture(tmp_path, schema, data)
    assert result.returncode == 2
    assert "value" in result.stderr


@pytest.mark.parametrize("count", [0, MAX_FACTS, MAX_FACTS + 1])
def test_fact_limit(tmp_path, schema, count):
    """Reject empty and oversized fact sets without silently skipping a fact."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["facts"] = {
        f"key{i}": {"value": True, "path": f"definitions.key{i}.default"} for i in range(count)
    }
    schema["definitions"] = {key: {"default": True} for key in data["facts"]}
    result = check_fixture(tmp_path, schema, data)
    assert result.returncode == (0 if count == MAX_FACTS else 2), result.stderr


def test_unreadable_fixture(tmp_path, schema):
    """An absent input is a command error."""
    result = check(tmp_path, json.dumps(schema), tmp_path / "absent.json")
    assert result.returncode == 2
    assert "absent.json" in result.stderr
