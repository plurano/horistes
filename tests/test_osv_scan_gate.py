# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Keep the shared OSV workflow and its caller wired to the offline gate."""

from __future__ import annotations

import json
import re

import ciwf
import interface
import render
import yaml
from conftest import ROOT

WORKFLOW = ROOT / ".github/workflows/osv-scan.yml"
CALLER = ROOT / ".github/workflows/osv-scan-check.yml"
TEMPLATE = ROOT / "templates/callers/osv-scan.yml.tmpl"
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
    steps = scan_steps()
    sequence = [
        ("Fetch ecosystem databases", "fetch"),
        ("Self-test on planted requirements", "self-test"),
        ("Check dated exceptions", "check-config"),
        ("Scan lock files offline", "scan"),
    ]
    assert list(steps)[-len(sequence) :] == [name for name, _ in sequence]
    for name, command in sequence:
        assert (
            f'python3 -I "$GITHUB_WORKSPACE/osv-scan-source/tools/osv_scan.py" {command}'
            in (steps[name]["run"])
        )
    assert (
        "--database-url https://osv-vulnerabilities.storage.googleapis.com"
        in (steps["Fetch ecosystem databases"]["run"])
    )
    assert '"$RUNNER_TEMP/osv-scan-db"' in steps["Scan lock files offline"]["run"]


def test_caller_and_template_request_osv_data_and_cover_the_two_lock_files() -> None:
    source = TEMPLATE.read_text(encoding="utf-8")
    rendered = render.render(source, render.SAMPLE, str(TEMPLATE))
    assert render.caller_problems(rendered, ROOT) == []
    caller = ciwf.load(CALLER)
    doc = yaml.load(rendered, Loader=ciwf.StrictLoader)
    assert ciwf.triggers(doc) == ciwf.triggers(caller)
    assert set(ciwf.triggers(caller)) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    assert doc["jobs"]["result"]["name"] == "OSV scan"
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
