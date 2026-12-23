# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Turn a scanner update red until the upstream facts the OSV tools cite are read again.

The tools work around what one OSV-Scanner release does with a record. Their comments name
the sources that were read. Read the cited files at the commits the new release links,
correct code and comments, and only then move REVIEWED (ADR-0136).
"""

from __future__ import annotations

import re
from typing import NamedTuple

import ciwf
import pytest
from conftest import ROOT


class Reviewed(NamedTuple):
    """The sources that were read for one OSV-Scanner release, from its go.mod."""

    scanner: str
    scalibr: str
    schema: str


REVIEWED = Reviewed("v2.8.0", "5246807f6ff8", "55b2125a1ad8")
VERSION = re.compile(r"\bv\d+\.\d+\.\d+\b")
COMMIT = re.compile(r"\b[0-9a-f]{12,40}\b")
SOURCE = re.compile(r"(Scalibr|osv-scalibr|osv-schema|bindings/go)(?: at)? $")
SCALIBR = {"Scalibr", "osv-scalibr"}


def stale_commits(line: str) -> list[str]:
    """Each commit on this line that is not the reviewed commit of the source before it."""
    found = []
    for match in COMMIT.finditer(line):
        source = SOURCE.search(line[: match.start()])
        if source is None:
            found.append(f"commit {match[0]} follows no known source name")
            continue
        want = REVIEWED.scalibr if source[1] in SCALIBR else REVIEWED.schema
        if not match[0].startswith(want):
            found.append(f"{source[1]} {match[0]} is not the reviewed {want}")
    return found


def stale_claims(running: str, sources: dict[str, str]) -> list[str]:
    """Name each citation that does not belong to the scanner release that runs."""
    found = []
    if running != REVIEWED.scanner:
        found.append(
            f"the workflow runs {running}, the facts were read for {REVIEWED.scanner}: "
            f"read the sources cited in {', '.join(sources) or 'tools/osv_*.py'} again"
        )
    for name, text in sources.items():
        for number, line in enumerate(text.splitlines(), 1):
            stale = [
                f"scanner {version} is not the reviewed {REVIEWED.scanner}"
                for version in VERSION.findall(line)
                if version != REVIEWED.scanner
            ]
            found += [f"{name}:{number}: {what}" for what in stale + stale_commits(line)]
    text = "\n".join(sources.values())
    found += [f"no source cites {fact}" for fact in REVIEWED if fact not in text]
    return found


def test_the_cited_facts_belong_to_the_scanner_that_runs() -> None:
    running = ciwf.load(ROOT / ".github/workflows/osv-scan.yml")["env"]["OSV_SCANNER_VERSION"]
    tools = sorted((ROOT / "tools").glob("osv_*.py"))
    assert stale_claims(running, {path.name: path.read_text("utf-8") for path in tools}) == []


GOOD = """\
# OSV-Scanner v2.8.0 links ossf/osv-schema/bindings/go at 55b2125a1ad8.
# (ossf/osv-schema 55b2125a1ad8, vulnerability.pb.go:91-94)
# Scalibr 5246807f6ff8 zip.go:245-247 drops a record
"""
# The comments of main after the scanner moved to v2.8.0 and nobody read the sources.
UNREAD = """\
# (ossf/osv-schema 6410c13304f9, vulnerability.pb.go:85-88).
# OSV-Scanner v2.7.1 links ossf/osv-schema/bindings/go at 6410c13304f9.
    # Scalibr c80efcc25cd9 vulnerability.go:77-90 ends a range only at fixed or
    # (google/osv-scalibr 348577b7ef16, 2026-12-06).
"""


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(GOOD, id="as-reviewed"),
        pytest.param(GOOD.replace("5246807f6ff8", "5246807f6ff8" + "0a" * 14), id="full-commit"),
        pytest.param(GOOD + "# defaced on 20261223\n", id="short-hex-words"),
    ],
)
def test_reviewed_citations_pass(text: str) -> None:
    assert stale_claims("v2.8.0", {"osv_db.py": text}) == []


@pytest.mark.parametrize(
    ("running", "text", "findings"),
    [
        pytest.param("v2.9.0", GOOD, ["the workflow runs v2.9.0"], id="scanner-moved"),
        pytest.param("v2.8.0", GOOD + "# v2.7.1\n", ["osv_db.py:4: scanner v2.7.1"], id="version"),
        pytest.param(
            "v2.8.0",
            GOOD + "# Scalibr c80efcc25cd9 zip.go\n",
            ["osv_db.py:4: Scalibr c80efcc25cd9 is not the reviewed 5246807f6ff8"],
            id="scalibr",
        ),
        pytest.param(
            "v2.8.0",
            GOOD + "# bindings/go at 6410c13304f9\n",
            ["osv_db.py:4: bindings/go 6410c13304f9 is not the reviewed 55b2125a1ad8"],
            id="schema",
        ),
        pytest.param(
            "v2.8.0",
            GOOD + "# osv-schema 5246807f6ff8\n",
            ["osv_db.py:4: osv-schema 5246807f6ff8 is not the reviewed 55b2125a1ad8"],
            id="commit-of-the-other-source",
        ),
        pytest.param(
            "v2.8.0",
            GOOD + "# see 348577b7ef16\n",
            ["osv_db.py:4: commit 348577b7ef16 follows no known source name"],
            id="unnamed-commit",
        ),
        pytest.param(
            "v2.8.0",
            "# nothing cited\n",
            [f"no source cites {fact}" for fact in REVIEWED],
            id="citations-gone",
        ),
        pytest.param(
            "v2.8.0",
            UNREAD,
            [
                "osv_db.py:1: osv-schema 6410c13304f9",
                "osv_db.py:2: scanner v2.7.1",
                "osv_db.py:2: bindings/go 6410c13304f9",
                "osv_db.py:3: Scalibr c80efcc25cd9",
                "osv_db.py:4: osv-scalibr 348577b7ef16",
                *(f"no source cites {fact}" for fact in REVIEWED),
            ],
            id="update-without-reading",
        ),
    ],
)
def test_stale_citations_are_named(running: str, text: str, findings: list[str]) -> None:
    found = stale_claims(running, {"osv_db.py": text})
    assert len(found) == len(findings), found
    for line, start in zip(found, findings, strict=True):
        assert line.startswith(start), found


def test_no_tool_to_read_is_a_finding() -> None:
    assert stale_claims("v2.8.0", {}) == [f"no source cites {fact}" for fact in REVIEWED]
