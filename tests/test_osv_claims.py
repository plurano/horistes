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


REVIEWED = Reviewed("v2.8.1", "49ec7913b240", "55b2125a1ad8")
# A version counts with a leading v, or in any form right behind the scanner's name.
VERSION = re.compile(
    r"(?i)(?:(osv[-_ ]?scanner)[\W_]*(?:(?:version|release)[\W_]*)?v?|\bv)(\d+\.\d+\.\d+)"
)
# A commit counts from 7 digits behind a source name, and from 12 digits anywhere.
COMMIT = re.compile(
    r"(?i)(?:(osv-scalibr|scalibr|osv-schema|bindings/go)(?:[\W_]+(?:at|commit|blob|tree))?[\W_]+"
    r"([0-9a-f]{7,40})|\b([0-9a-f]{12,40}))\b"
)


def read_line(line: str) -> tuple[list[str], set[str]]:
    """Return the stale citations of one line and the reviewed facts it cites by source name."""
    stale: list[str] = []
    cited: set[str] = set()
    for match in VERSION.finditer(line):
        if f"v{match[2]}" != REVIEWED.scanner:
            stale.append(f"scanner v{match[2]} is not the reviewed {REVIEWED.scanner}")
        elif match[1]:
            cited.add(REVIEWED.scanner)
    for match in COMMIT.finditer(line):
        if match[1] is None:
            stale.append(f"commit {match[3]} follows no known source name")
            continue
        want = REVIEWED.scalibr if "scalibr" in match[1].lower() else REVIEWED.schema
        if match[2].lower().startswith(want):
            cited.add(want)
        else:
            stale.append(f"{match[1]} {match[2]} is not the reviewed {want}")
    return stale, cited


def stale_claims(running: str, sources: dict[str, str]) -> list[str]:
    """Name each citation that does not belong to the scanner release that runs."""
    found = []
    if running != REVIEWED.scanner:
        found.append(
            f"the workflow runs {running}, the facts were read for {REVIEWED.scanner}: "
            f"read the sources cited in {', '.join(sources) or 'tools/osv_*.py'} again"
        )
    in_comments: set[str] = set()
    for name, text in sources.items():
        for number, line in enumerate(text.splitlines(), 1):
            stale, cited = read_line(line)
            found += [f"{name}:{number}: {what}" for what in stale]
            if line.lstrip().startswith("#"):
                in_comments |= cited
    found += [f"no comment cites {fact}" for fact in REVIEWED if fact not in in_comments]
    return found


def test_the_cited_facts_belong_to_the_scanner_that_runs() -> None:
    running = ciwf.load(ROOT / ".github/workflows/osv-scan.yml")["env"]["OSV_SCANNER_VERSION"]
    tools = sorted((ROOT / "tools").glob("osv_*.py"))
    assert stale_claims(running, {path.name: path.read_text("utf-8") for path in tools}) == []


GOOD = """\
# OSV-Scanner v2.8.1 links ossf/osv-schema/bindings/go at 55b2125a1ad8.
# (ossf/osv-schema 55b2125a1ad8, vulnerability.pb.go:91-94)
# Scalibr 49ec7913b240 zip.go:245-247 drops a record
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
        pytest.param(GOOD.replace("49ec7913b240", "49ec7913b240" + "0a" * 14), id="full-commit"),
        pytest.param(GOOD.replace("49ec7913b240", "49EC7913B240"), id="upper-case-commit"),
        pytest.param(GOOD + "# Scalibr (commit 49ec7913b240)\n", id="commit-word"),
        pytest.param(GOOD + "# OSV-Scanner release 2.8.1, dev2.7.1\n", id="release-word"),
        pytest.param(GOOD + "# defaced on 20261223\n", id="short-hex-words"),
        pytest.param(GOOD + "LIMIT = 268435456  # pip 26.2.2, 2026.7.22\n", id="other-numbers"),
    ],
)
def test_reviewed_citations_pass(text: str) -> None:
    assert stale_claims("v2.8.1", {"osv_db.py": text}) == []


@pytest.mark.parametrize(
    ("running", "text", "findings"),
    [
        pytest.param("v2.9.0", GOOD, ["the workflow runs v2.9.0"], id="scanner-moved"),
        pytest.param("v2.8.1", GOOD + "# v2.7.1\n", ["osv_db.py:4: scanner v2.7.1"], id="version"),
        pytest.param(
            "v2.8.1",
            GOOD + "# Scalibr c80efcc25cd9 zip.go\n",
            ["osv_db.py:4: Scalibr c80efcc25cd9 is not the reviewed 49ec7913b240"],
            id="scalibr",
        ),
        pytest.param(
            "v2.8.1",
            GOOD + "# bindings/go at 6410c13304f9\n",
            ["osv_db.py:4: bindings/go 6410c13304f9 is not the reviewed 55b2125a1ad8"],
            id="schema",
        ),
        pytest.param(
            "v2.8.1",
            GOOD + "# osv-schema 49ec7913b240\n",
            ["osv_db.py:4: osv-schema 49ec7913b240 is not the reviewed 55b2125a1ad8"],
            id="commit-of-the-other-source",
        ),
        pytest.param(
            "v2.8.1",
            GOOD + "# see 348577b7ef16\n",
            ["osv_db.py:4: commit 348577b7ef16 follows no known source name"],
            id="unnamed-commit",
        ),
        pytest.param(
            "v2.8.1",
            "# nothing cited\n",
            [f"no comment cites {fact}" for fact in REVIEWED],
            id="citations-gone",
        ),
        pytest.param(
            "v2.8.1",
            UNREAD,
            [
                "osv_db.py:1: osv-schema 6410c13304f9",
                "osv_db.py:2: scanner v2.7.1",
                "osv_db.py:2: bindings/go 6410c13304f9",
                "osv_db.py:3: Scalibr c80efcc25cd9",
                "osv_db.py:4: osv-scalibr 348577b7ef16",
                *(f"no comment cites {fact}" for fact in REVIEWED),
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


@pytest.mark.parametrize(
    ("citation", "finding"),
    [
        ("OSV-Scanner 2.7.1", "scanner v2.7.1"),
        ("OSV-Scanner_v2.7.1", "scanner v2.7.1"),
        ("osv-scanner@V2.7.1", "scanner v2.7.1"),
        ("OSV-Scanner version 2.7.1", "scanner v2.7.1"),
        ("OSV-Scanner release 2.7.1", "scanner v2.7.1"),
        ("since v2.7.1beta", "scanner v2.7.1"),
        ("Scalibr c80efcc", "Scalibr c80efcc"),
        ("Scalibr commit c80efcc25c", "Scalibr c80efcc25c"),
        ("Scalibr (commit c80efcc)", "Scalibr c80efcc"),
        ("google/osv-scalibr/commit/c80efcc2", "osv-scalibr c80efcc2"),
        ("google/osv-scalibr/tree/c80efcc2", "osv-scalibr c80efcc2"),
        ("Scalibr C80EFCC25CD9", "Scalibr C80EFCC25CD9"),
        ("google/osv-scalibr@c80efcc2", "osv-scalibr c80efcc2"),
        ("google/osv-scalibr/blob/c80efcc2/zip.go", "osv-scalibr c80efcc2"),
        ("see 348577B7EF16", "commit 348577B7EF16"),
    ],
)
def test_other_spellings_of_a_stale_citation_are_named(citation: str, finding: str) -> None:
    found = stale_claims("v2.8.1", {"osv_db.py": f"{GOOD}# {citation}\n"})
    assert len(found) == 1, found
    assert found[0].startswith(f"osv_db.py:4: {finding} "), found


@pytest.mark.parametrize(
    "line",
    [
        pytest.param('NOTE = "OSV-Scanner v2.8.1"\n', id="code-string"),
        pytest.param("# v2.8.1\n", id="comment-without-the-name"),
    ],
)
def test_only_a_comment_that_names_the_scanner_cites_it(line: str) -> None:
    text = GOOD.replace("OSV-Scanner v2.8.1", "The scanner") + line
    assert stale_claims("v2.8.1", {"osv_db.py": text}) == ["no comment cites v2.8.1"]


def test_no_tool_to_read_is_a_finding() -> None:
    assert stale_claims("v2.8.1", {}) == [f"no comment cites {fact}" for fact in REVIEWED]
