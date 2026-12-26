# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Funding entries match the pinned upstream mapping while retaining REUSE metadata."""

from __future__ import annotations

import re
from pathlib import Path

import ciwf
import pytest
import yaml

FUNDING = Path(__file__).resolve().parents[1] / ".github" / "FUNDING.yml"
# vidiko/vmafx .github/FUNDING.yml, commit 1750188f7c8d2b37c23740e5c010cd8344811cb0,
# blob 199ec452d8642bcb24d6556f2dde73eb7bdad016; verbatim bytes for offline tests.
VMAFX_FUNDING = "ko_fi: lusoris\ngithub: [Lusoris]\npatreon: Lusoris\n"
EXPECTED = {"ko_fi": "lusoris", "github": ["Lusoris"], "patreon": "Lusoris"}
GFM_NEWLINE = re.compile(r"\r\n|\r|\n")


def read_funding(path: Path) -> dict[str, object]:
    """Read a strict YAML mapping, giving the input path for read, syntax and shape errors."""
    try:
        entries = yaml.load(path.read_text(encoding="utf-8"), Loader=ciwf.StrictLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise ValueError(f"{path}: cannot read funding mapping: {error}") from error
    if not isinstance(entries, dict):
        raise ValueError(f"{path}: funding must be a mapping")
    return entries


@pytest.fixture
def vmafx_entries(tmp_path: Path) -> dict[str, object]:
    """Parse the upstream snapshot through the same reader as the repository file."""
    path = tmp_path / "vmafx-FUNDING.yml"
    path.write_text(VMAFX_FUNDING, encoding="utf-8")
    return read_funding(path)


def test_funding_entries_match_vmafx(vmafx_entries: dict[str, object]) -> None:
    """Both parsed files equal each other and the independently pinned mapping."""
    assert read_funding(FUNDING) == vmafx_entries == EXPECTED


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        ("ko_fi: lusoris", "ko_fi: Other"),
        ("github: [Lusoris]", "github: [Other]"),
        ("patreon: Lusoris", "patreon: Other"),
        ("patreon: Lusoris\n", ""),
        ("patreon: Lusoris\n", "patreon: Lusoris\ncustom: https://example.com\n"),
    ],
    ids=["changed-ko-fi", "changed-github", "changed-patreon", "removed-entry", "added-entry"],
)
def test_planted_entry_drift_fails(
    tmp_path: Path,
    vmafx_entries: dict[str, object],
    original: str,
    replacement: str,
) -> None:
    """Changed, missing and additional entries fail the positive comparison on copies."""
    source = FUNDING.read_text(encoding="utf-8")
    assert source.count(original) == 1
    path = tmp_path / "FUNDING.yml"
    path.write_text(source.replace(original, replacement, 1), encoding="utf-8")
    assert read_funding(path) != vmafx_entries


def test_funding_header_and_key_boundary() -> None:
    """The REUSE header and document start remain present with exactly three keys."""
    lines = GFM_NEWLINE.split(FUNDING.read_text(encoding="utf-8"))
    prefix = "# SPDX-"
    assert lines[:3] == [
        f"{prefix}FileCopyrightText: 2026 Lusoris <lusoris@pm.me>",
        f"{prefix}License-Identifier: EUPL-1.2",
        "---",
    ]
    assert len(read_funding(FUNDING)) == 3


@pytest.mark.parametrize("text", ["", "[]\n", "Lusoris\n"])
def test_planted_non_mapping_refused(tmp_path: Path, text: str) -> None:
    """Empty, sequence and scalar documents report the offending file path."""
    path = tmp_path / "FUNDING.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="funding must be a mapping") as caught:
        read_funding(path)
    assert str(path) in str(caught.value)


@pytest.mark.parametrize("text", [None, "github: [\n", "ko_fi: a\nko_fi: b\n"])
def test_planted_unreadable_or_invalid_yaml_has_context(
    tmp_path: Path,
    text: str | None,
) -> None:
    """Missing files, malformed YAML and duplicate keys retain their path and cause."""
    path = tmp_path / "FUNDING.yml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="cannot read funding mapping") as caught:
        read_funding(path)
    assert str(path) in str(caught.value)
    assert caught.value.__cause__ is not None
