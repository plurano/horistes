# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Keep the shared OSV workflow and its caller wired to the offline gate."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import ciwf
import interface
import osv_db
import osv_locks
import osv_scan
import pytest
import render
from conftest import ROOT

WORKFLOW = ROOT / ".github/workflows/osv-scan.yml"
CALLER = ROOT / ".github/workflows/osv-scan-check.yml"
TEMPLATE = ROOT / "templates/callers/osv-scan.yml.tmpl"
VERIFIED_DOWNLOAD_SH = ROOT / "actions/verified-download/verified-download.sh"
READY_AND_ENABLED = "github.event.pull_request.draft != true && inputs.outside_hosts"


def scan_steps() -> dict:
    return {step["name"]: step for step in ciwf.load(WORKFLOW)["jobs"]["scan"]["steps"]}


def test_drafts_and_disabled_hosts_fail_before_checkouts() -> None:
    doc = ciwf.load(WORKFLOW)
    inputs = ciwf.triggers(doc)["workflow_call"]["inputs"]
    assert inputs["outside_hosts"]["default"] is False
    steps = list(scan_steps().values())
    assert steps[0]["if"] == "github.event.pull_request.draft == true"
    assert steps[1]["if"] == "github.event.pull_request.draft != true && !inputs.outside_hosts"
    assert "outside_hosts is false" in steps[1]["env"]["MESSAGE"]
    assert all("exit 1" in step["run"] for step in steps[:2])
    assert all(step["if"] == READY_AND_ENABLED for step in steps[2:])


def test_scan_checks_out_the_caller_and_pinned_implementation() -> None:
    steps = scan_steps()
    caller = steps["Check out the caller"]["with"]
    source = steps["Check out the scan script"]["with"]
    assert caller["persist-credentials"] is source["persist-credentials"] is False
    assert caller["path"] != source["path"]
    assert source["repository"] == "${{ job.workflow_repository }}"
    assert source["ref"] == "${{ job.workflow_sha }}"
    assert source["sparse-checkout-cone-mode"] is False
    assert source["sparse-checkout"].splitlines() == [
        "actions/verified-download/verified-download.sh",
        "tools/osv_scan.py",
        "tools/osv_db.py",
        "tools/osv_locks.py",
        "tools/mel.py",
    ]


def test_scanner_binary_is_pinned_and_download_is_bounded() -> None:
    env = ciwf.load(WORKFLOW)["env"]
    assert re.fullmatch(r"v\d+\.\d+\.\d+", env["OSV_SCANNER_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", env["OSV_SCANNER_SHA256"])
    run = scan_steps()["Install the pinned OSV scanner"]["run"]
    assert ". osv-scan-source/actions/verified-download/verified-download.sh" in run
    assert "fetch_verified " in run and "osv-scanner_linux_amd64" in run
    assert '"${OSV_SCANNER_SHA256}" 67108864 120' in run
    assert "chmod +x" in run


def test_renovate_matches_the_version_and_digest_as_a_pair() -> None:
    config = json.loads((ROOT / "renovate.json").read_text(encoding="utf-8"))
    managers = [
        entry
        for entry in config["customManagers"]
        if entry.get("depNameTemplate") == "google/osv-scanner"
    ]
    assert len(managers) == 1
    manager = managers[0]
    assert manager["datasourceTemplate"] == "github-release-attachments"
    (path_pattern,) = manager["managerFilePatterns"]
    assert re.fullmatch(path_pattern[1:-1], WORKFLOW.relative_to(ROOT).as_posix())
    (pin_pattern,) = manager["matchStrings"]
    pattern = re.compile(pin_pattern.replace("(?<", "(?P<"))
    source = WORKFLOW.read_text(encoding="utf-8")
    (pin,) = pattern.finditer(source)
    assert pin["currentValue"] and pin["currentDigest"]
    assert not pattern.search(source.replace("OSV_SCANNER_SHA256:", "OTHER_SHA256:"))


def test_databases_and_self_test_precede_config_check_and_offline_scan() -> None:
    """Use one fixed database before both offline scan stages."""
    steps = scan_steps()
    sequence = [
        ("Fetch the PyPI database", "fetch"),
        ("Self-test on planted requirements", "self-test"),
        ("Check dated exceptions", "check-config"),
        ("Scan requirements offline", "scan"),
    ]
    assert list(steps)[-len(sequence) :] == [name for name, _ in sequence]
    for name, command in sequence:
        assert (
            f'python3 -I "$GITHUB_WORKSPACE/osv-scan-source/tools/osv_scan.py" {command}'
            in (steps[name]["run"])
        )
    assert (
        "--database-url https://osv-vulnerabilities.storage.googleapis.com"
        in (steps["Fetch the PyPI database"]["run"])
    )
    assert '"$RUNNER_TEMP/osv-scan-db"' in steps["Scan requirements offline"]["run"]
    # The planted cases read their own synthetic record, never the download.
    assert "osv-scan-db" not in steps["Self-test on planted requirements"]["run"]


def rendered_caller() -> dict:
    """Render the consumer workflow and validate its reusable call and result job."""
    source = TEMPLATE.read_text(encoding="utf-8")
    rendered = render.render(source, render.SAMPLE, str(TEMPLATE))
    assert render.caller_problems(rendered, ROOT) == []
    return ciwf.loads(rendered, TEMPLATE)


def reports_merge_group(workflow: dict) -> bool:
    """Require the unfiltered merge trigger and a result even on failure or skip."""
    call = workflow["jobs"]["osv-scan"]
    result = workflow["jobs"]["result"]
    return (
        ciwf.triggers(workflow).get("merge_group") == {}
        and call.get("if") == render.DRAFT_IF
        and call["name"] == result["name"] == "OSV scan"
        and result["needs"] == "osv-scan"
        and result["if"] == "always()"
    )


@pytest.mark.parametrize("path", [CALLER, TEMPLATE], ids=["repository", "consumer"])
def test_merge_group_reports_required_status(path: Path) -> None:
    """Dropping the trigger from either caller must break merge queue coverage."""
    workflow = ciwf.load(path) if path == CALLER else rendered_caller()
    assert reports_merge_group(workflow)
    planted = {**workflow, "on": dict(workflow["on"])}
    del planted["on"]["merge_group"]
    assert not reports_merge_group(planted)


def test_caller_and_template_request_osv_data_and_cover_the_two_lock_files() -> None:
    """Keep all triggers and both lock-file inputs aligned in the two callers."""
    caller = ciwf.load(CALLER)
    doc = rendered_caller()
    assert ciwf.triggers(doc) == ciwf.triggers(caller)
    assert set(ciwf.triggers(caller)) == {
        "pull_request",
        "push",
        "merge_group",
        "schedule",
        "workflow_dispatch",
    }
    for workflow in (caller, doc):
        inputs = workflow["jobs"]["osv-scan"]["with"]
        assert inputs["outside_hosts"] is True
        assert json.loads(inputs["lockfiles"]) == [
            "requirements.txt:requirements/tools.txt",
            "requirements.txt:requirements/fuzz.txt",
        ]


def test_osv_workflow_is_recorded_in_the_interface_lock() -> None:
    registry = ROOT / interface.LOCK
    lock = json.loads(registry.read_text(encoding="utf-8"))
    path = WORKFLOW.relative_to(ROOT).as_posix()
    assert lock["workflows"].get(path) == interface.describe(ROOT)["workflows"][path], (
        f"{interface.LOCK} needs to record {path}"
    )


def only_number(found: list[str], what: str) -> int:
    """Return the one plain number found, and refuse none, several or other text."""
    assert len(found) == 1, f"expected one {what}, found {found}"
    assert re.fullmatch(r"[1-9][0-9]*", found[0]), f"{what} is no plain number: {found[0]}"
    return int(found[0])


def fetch_timeout(run: str) -> int:
    """Read the timeout argument of the one fetch_verified call in a run script."""
    lines = run.replace("\\\n", " ").splitlines()
    calls = [words for line in lines if (words := shlex.split(line, comments=True))]
    calls = [words for words in calls if words[0] == "fetch_verified"]
    # fetch_verified <url> <expected-sha256> <max-bytes> <timeout-seconds> <output>
    assert all(len(words) == 6 for words in calls), f"unexpected arguments: {calls}"
    return only_number([words[4] for words in calls], "fetch_verified timeout")


def download_seconds(run: str, library: str) -> int:
    """Bound the scanner download: each phase gets the timeout and the grace after it."""
    grace = only_number(re.findall(r"\bgrace_seconds=(\S*)", library), "grace_seconds")
    phases = library.count('run_with_deadline "$timeout_seconds" ')
    assert phases > 0, "no download phase with a deadline"
    return phases * (fetch_timeout(run) + grace)


def scan_job_seconds(run: str, library: str) -> int:
    """Add up the scanner download, one database, planted scans and both caller scans."""
    seconds = download_seconds(run, library) + osv_db.DOWNLOAD_SECONDS
    return seconds + 5 * osv_scan.SCAN_SECONDS + 3 * osv_locks.LOCAL_IO_SECONDS


def download_sources() -> tuple[str, str]:
    """Return the run script that installs the scanner and the library it sources."""
    run = scan_steps()["Install the pinned OSV scanner"]["run"]
    return run, VERIFIED_DOWNLOAD_SH.read_text(encoding="utf-8")


def job_seconds() -> int:
    return ciwf.load(WORKFLOW)["jobs"]["scan"]["timeout-minutes"] * 60


def test_workflow_allows_both_scans() -> None:
    """The job outlasts every deadline that its steps can use up."""
    assert job_seconds() > scan_job_seconds(*download_sources())


FALLBACK_CALL = 'run_with_deadline "$timeout_seconds" gh '


@pytest.mark.parametrize(
    ("source", "old", "new"),
    [
        pytest.param(0, " 67108864 120 ", " 67108864 900 ", id="longer timeout"),
        pytest.param(1, "grace_seconds=5", "grace_seconds=400", id="longer grace"),
        pytest.param(1, FALLBACK_CALL, FALLBACK_CALL * 4, id="more phases"),
    ],
)
def test_a_longer_download_no_longer_fits_the_job(source: int, old: str, new: str) -> None:
    """A limit raised in the workflow or the library raises the bound past the job limit."""
    sources = list(download_sources())
    assert sources[source].count(old) == 1
    sources[source] = sources[source].replace(old, new)
    assert scan_job_seconds(*sources) >= job_seconds()


@pytest.mark.parametrize(
    ("source", "old", "new"),
    [
        pytest.param(0, "fetch_verified ", "fetch_other ", id="no call"),
        pytest.param(0, " 67108864 120 ", " 67108864 ", id="no timeout"),
        pytest.param(0, " 67108864 120 ", ' 67108864 "$LIMIT" ', id="timeout from a variable"),
        pytest.param(0, "chmod +x", "fetch_verified a b 1 2 c\nchmod +x", id="two calls"),
        pytest.param(1, "grace_seconds=5", "", id="no grace"),
        pytest.param(1, "grace_seconds=5", 'grace_seconds="$2"', id="grace from a variable"),
        pytest.param(1, "grace_seconds=5", "grace_seconds=5 grace_seconds=6", id="two graces"),
        pytest.param(1, '"$timeout_seconds" ', "120 ", id="no phase"),
    ],
)
def test_an_unreadable_download_limit_is_refused(source: int, old: str, new: str) -> None:
    """A limit that is missing, doubled or computed is an error, never a default."""
    sources = list(download_sources())
    assert old in sources[source]
    sources[source] = sources[source].replace(old, new)
    with pytest.raises(AssertionError):
        scan_job_seconds(*sources)


def test_only_pypi_downloaded() -> None:
    """Reject stale multi-ecosystem inputs or an oversized job timeout."""
    doc = ciwf.load(WORKFLOW)
    assert "ecosystems" not in ciwf.triggers(doc)["workflow_call"]["inputs"]
    for caller in (ciwf.load(CALLER), rendered_caller()):
        assert "ecosystems" not in caller["jobs"]["osv-scan"]["with"]
    assert doc["jobs"]["scan"]["timeout-minutes"] <= 40


def test_scan_job_sets_up_the_pinned_python_before_the_cli() -> None:
    """The CLI needs Python 3.12 (tomllib), whatever the caller's runner image holds."""
    steps = list(scan_steps().values())
    names = [step["name"] for step in steps]
    setup = scan_steps()["Set up Python"]
    assert setup["uses"].startswith("actions/setup-python@")
    assert len(setup["uses"].split("@", 1)[1]) == 40
    assert setup["with"] == {"python-version": "3.12"}
    assert setup["if"] == READY_AND_ENABLED
    first_cli = next(i for i, step in enumerate(steps) if "python3 -I" in step.get("run", ""))
    assert names.index("Set up Python") < first_cli
