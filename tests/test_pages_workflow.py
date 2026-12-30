# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The Pages workflow: when it starts, what it builds, what it publishes and its rights."""

from __future__ import annotations

import yaml
from conftest import ROOT


def test_pages_workflow_starts_from_main_and_uploads_only_the_built_site() -> None:
    """Only a push to main starts it, and it uploads the folder the build step filled.

    A start by hand on a branch "Main" would pass a condition on main, because the forge
    ignores case in expressions, so there is no such start.
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as true.
    assert workflow[True] == {"push": {"branches": ["main"]}}
    steps = workflow["jobs"]["build"]["steps"]
    builds = [step["run"] for step in steps if "mkdocs-build.sh" in step.get("run", "")]
    assert builds == ["bash scripts/ci/mkdocs-build.sh --site-dir site"]
    uploads = [
        step["with"]
        for step in steps
        if step.get("uses", "").startswith("actions/upload-pages-artifact@")
    ]
    assert [upload["path"] for upload in uploads] == ["site"]


def test_pages_workflow_queues_its_runs_and_cancels_none() -> None:
    """One queue for the runs of main, and no waiting run is cancelled by a running one."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    assert workflow["concurrency"] == {"group": "pages", "cancel-in-progress": False}


def test_pages_workflow_builds_what_main_holds_now() -> None:
    """A repeated older run builds the current pages, not those of its own commit."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    checkouts = [
        step["with"]["ref"]
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts == ["main"]


def test_pages_workflow_publishes_only_the_site_of_its_own_attempt() -> None:
    """A repeat of the failed jobs alone finds no site instead of publishing an older one."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    name = "github-pages-${{ github.run_attempt }}"
    upload = workflow["jobs"]["build"]["steps"][-1]
    assert upload["uses"].startswith("actions/upload-pages-artifact@")
    assert upload["with"]["name"] == name
    (publish,) = workflow["jobs"]["deploy"]["steps"]
    assert publish["uses"].startswith("actions/deploy-pages@")
    assert publish["with"] == {"artifact_name": name}


def test_pages_workflow_gives_each_job_only_its_own_rights() -> None:
    """The build job only reads, only the deploy job may publish, and no failure is ignored."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    assert workflow["permissions"] == {}
    rights = {name: job["permissions"] for name, job in workflow["jobs"].items()}
    assert rights == {
        "build": {"contents": "read"},
        "deploy": {"pages": "write", "id-token": "write"},
    }
    assert workflow["jobs"]["deploy"]["needs"] == "build"
    for job in workflow["jobs"].values():
        assert "continue-on-error" not in job
        assert not any("continue-on-error" in step for step in job["steps"])
