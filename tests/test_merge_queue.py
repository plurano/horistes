# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Every required check has to report for a merge queue (decision record 0107)."""

from __future__ import annotations

import json

import ciwf
import pytest
import yaml
from conftest import ROOT

WORKFLOWS = ROOT / ".github/workflows"


def required_contexts() -> set[str]:
    """The checks the committed rule set requires before a change lands."""
    rules = json.loads((ROOT / ".github/rulesets/main.json").read_text(encoding="utf-8"))["rules"]
    return {
        check["context"]
        for rule in rules
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    }


def queue_contexts(workflows: list[dict]) -> set[str]:
    """The checks of the workflows that run, unfiltered, for a merge queue.

    A job that calls a shared workflow is left out: the forge reports the jobs
    inside it, never the calling job under its own name.
    """
    return {
        job.get("name", key)
        for workflow in workflows
        if ciwf.triggers(workflow).get("merge_group") == {}
        for key, job in workflow["jobs"].items()
        if "uses" not in job
    }


@pytest.fixture(scope="module")
def workflows() -> list[dict]:
    """Every workflow of this repository."""
    return [ciwf.load(path) for path in sorted(WORKFLOWS.glob("*.yml"))]


def test_every_required_check_reports_for_a_merge_queue(workflows: list[dict]) -> None:
    """A required check without the trigger would hold the queue to its time limit."""
    assert required_contexts()
    assert required_contexts() <= queue_contexts(workflows)


def test_a_dropped_trigger_is_seen_for_each_required_check(workflows: list[dict]) -> None:
    """Without the triggers no required check counts as covered."""
    planted = []
    for workflow in workflows:
        events = {k: v for k, v in ciwf.triggers(workflow).items() if k != "merge_group"}
        planted.append({**workflow, "on": events})
    assert not required_contexts() & queue_contexts(planted)


def test_a_calling_job_reports_no_check_of_its_own() -> None:
    """The forge names such a check after the job inside the shared workflow."""
    calling = {"on": {"merge_group": {}}, "jobs": {"a": {"name": "Sign-off", "uses": "x"}}}
    assert queue_contexts([calling]) == set()


def test_sign_off_is_required_on_the_pull_request(workflows: list[dict]) -> None:
    """The gate passes over landed commits because this check judged them before."""
    assert "Sign-off" in required_contexts()
    on_pull_request = {
        job.get("name", key)
        for workflow in workflows
        if "pull_request" in ciwf.triggers(workflow)
        for key, job in workflow["jobs"].items()
    }
    assert "Sign-off" in on_pull_request


def test_the_repository_declares_the_queue() -> None:
    """The engine writes the queue only where this key is set."""
    manifest = yaml.safe_load((ROOT / ".standards.yaml").read_text(encoding="utf-8"))
    assert manifest["overrides"]["branch_protection"]["merge_queue"] is True
