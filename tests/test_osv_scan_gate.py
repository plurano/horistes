# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Keep the shared OSV workflow and its caller wired to the offline gate."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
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
BASH_STEP = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the step runs with bash on a Linux runner"
)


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


# The step runs on a PATH that holds these tools and three stand-ins and nothing else.
STEP_TOOLS = ("awk", "bash", "cat", "chmod", "head", "rm", "sha256sum", "tr", "wc")
# Notes each wait of the step and returns at once. Any other sleep must be the one of a
# deadline watcher: if curl hangs it first lets the stand-in download start, otherwise it
# waits until the watcher is stopped. One that ends in another way is noted as stray.
SLEEP = """#!/bin/bash
if [[ "$PPID" == "$STEP_PID" || "$$" == "$STEP_PID" ]]; then
	echo "wait $*" >>"$LOG"
	exit
fi
for ((i = 0; i < HOLD * 20; i++)); do
	if [[ "$CURL" == hang && -s "$LIVE" ]] && kill -0 "$(<"$LIVE")" 2>/dev/null; then
		echo "wait $*" >>"$LOG"
		exit
	fi
	read -r -t 0.05 <>"$FIFO"
done
echo "stray $*" >>"$LOG"
"""
# CURL and GH say what each download does: hang, ignoring TERM until KILL ends it, fail
# like an HTTP error, or deliver these bytes.
DOWNLOAD = """#!/bin/bash
tool="${0##*/}" does="$CURL"
echo "start $tool" >>"$LOG"
[[ "$tool" == gh ]] && does="$GH"
if [[ "$does" == hang ]]; then
	trap "" TERM
	echo "$$" >"$LIVE"
	read -r -t "$HOLD" <>"$FIFO"
	echo "endless $tool" >>"$LOG"
	exit 1
fi
[[ "$does" == fail ]] && exit 22
output=/dev/stdout
while (($# > 1)); do
	[[ "$tool" == curl && "$1" == --output ]] && output="$2"
	shift
done
printf %s "$does" >"$output"
"""


def run_download(
    place: Path, run: str, library: str, env: dict, hold: int, curl: str, gh: str
) -> list[str]:
    """Run the download step on stand-ins and return the events it left."""
    tools, source = place / "bin", place / "osv-scan-source/actions/verified-download"
    tools.mkdir(parents=True)
    source.mkdir(parents=True)
    for name in STEP_TOOLS:
        (tools / name).symlink_to(str(shutil.which(name)))
    for name, text in {"sleep": SLEEP, "curl": DOWNLOAD, "gh": DOWNLOAD}.items():
        (tools / name).write_text(text, encoding="utf-8")
        (tools / name).chmod(0o755)
    (source / VERIFIED_DOWNLOAD_SH.name).write_text(library, encoding="utf-8")
    script, log = place / "step.sh", place / "log"
    script.write_text(f"export STEP_PID=$$\n{run}", encoding="utf-8")
    log.touch()
    os.mkfifo(place / "fifo")
    env = env | {
        "PATH": str(tools),
        "RUNNER_TEMP": str(place),
        "GITHUB_STEP_SUMMARY": str(place / "summary"),
        "OSV_SCANNER_SHA256": hashlib.sha256(b"asset").hexdigest(),
        "LOG": str(log),
        "LIVE": str(place / "live"),
        "FIFO": str(place / "fifo"),
        "CURL": curl,
        "GH": gh,
        "HOLD": str(hold),
    }
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=place,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    output = done.stdout + done.stderr
    assert "command not found" not in output, f"add the tool or a stand-in for it: {output}"
    passes = "asset" in (curl, gh)
    assert (done.returncode == 0) is passes, f"exit status {done.returncode}: {output}"
    return log.read_text(encoding="utf-8").splitlines()


def waited(events: list[str]) -> int:
    """Add up the noted waits and refuse a download that no deadline ends."""
    endless = [event for event in events if event.startswith("endless")]
    assert not endless, f"no deadline ends it: {endless}"
    stray = [event for event in events if event.startswith("stray")]
    assert not stray, f"a wait outside the step and its deadlines: {stray}"
    waits = [event.split(maxsplit=1)[1] for event in events if event.startswith("wait ")]
    assert all(re.fullmatch(r"[0-9]+", wait) for wait in waits), f"no whole seconds: {waits}"
    return sum(map(int, waits))


# The runs in which no download hangs, and the downloads that each may start: curl or
# the fallback delivers the asset, or one of them delivers other bytes.
ANSWERS = (
    ("asset", "fail", ["start curl"]),
    ("fail", "asset", ["start curl", "start gh"]),
    ("fail", "other", ["start curl", "start gh"]),
    ("other", "other", ["start curl"]),
)


def download_seconds(place: Path, run: str, library: str, env: dict, hold: int = 20) -> int:
    """Bound the scanner download from above by running its step on stand-ins.

    The outage run reaches every deadline and every wait between downloads. The
    longest of the runs in ANSWERS is added for the waits after a download, so a wait
    that both reach counts twice. Only waits through the command sleep on these paths
    are counted. Any other wait takes its real time here and ends in the timeout of
    run_download only if it is long.
    """
    seconds = waited(run_download(place / "outage", run, library, env, hold, "hang", "hang"))
    after = []
    for number, (curl, gh, allowed) in enumerate(ANSWERS):
        events = run_download(place / str(number), run, library, env, hold, curl, gh)
        starts = [event for event in events if event.startswith("start ")]
        assert starts == allowed, f"more than one download: {starts}"
        after.append(waited(events))
    return seconds + max(after)


def scan_job_seconds(scanner_seconds: int) -> int:
    """Add up the scanner download, one database, planted scans and both caller scans."""
    seconds = scanner_seconds + osv_db.DOWNLOAD_SECONDS
    return seconds + 5 * osv_scan.SCAN_SECONDS + 3 * osv_locks.LOCAL_IO_SECONDS


def download_sources(doc: dict | None = None) -> tuple[str, str, dict[str, str]]:
    """Return the run script that downloads the scanner, its library and its environment.

    An expression stays as it is written, so a limit taken from one is refused.
    """
    doc = doc or ciwf.load(WORKFLOW)
    job = doc["jobs"]["scan"]
    steps = [step for step in job["steps"] if "fetch_verified" in step.get("run", "")]
    assert len(steps) == 1, f"the time budget holds one download step, found {len(steps)}"
    levels = [level.get("env") or {} for level in (doc, job, steps[0])]
    env = {name: str(value) for level in levels for name, value in level.items()}
    return steps[0]["run"], VERIFIED_DOWNLOAD_SH.read_text(encoding="utf-8"), env


def job_seconds() -> int:
    return ciwf.load(WORKFLOW)["jobs"]["scan"]["timeout-minutes"] * 60


@BASH_STEP
def test_workflow_allows_both_scans(tmp_path: Path) -> None:
    """The job outlasts the scanner download, the database and all scans at their limits."""
    assert job_seconds() > scan_job_seconds(download_seconds(tmp_path, *download_sources()))


@pytest.fixture(scope="module")
def present_seconds(tmp_path_factory: pytest.TempPathFactory) -> int:
    """Measure the unedited download, which the edited ones are compared with."""
    return download_seconds(tmp_path_factory.mktemp("present"), *download_sources())


FALLBACK_CALL = 'run_with_deadline "$timeout_seconds" gh '
MISMATCH = "\t\tprintf 'archive digest mismatch"
FETCH = "fetch_verified \\\n"


def edited(source: int, old: str, new: str) -> list:
    """Plant one edit in the step (0) or in the library (1)."""
    sources = list(download_sources())
    assert sources[source].count(old) == 1, f"{old!r} is not there once"
    sources[source] = sources[source].replace(old, new)
    return sources


@BASH_STEP
@pytest.mark.parametrize(
    ("source", "old", "new", "added"),
    [
        pytest.param(0, " 67108864 120 ", " 67108864 900 ", 1560, id="longer timeout"),
        pytest.param(1, "grace_seconds=5", "grace_seconds=400", 790, id="longer grace"),
        pytest.param(1, "\tshift\n", "\tshift\n\t((seconds *= 9))\n", 1920, id="deadline times 9"),
        pytest.param(1, "\tshift\n", "\tshift\n\tlet seconds+=9\n", 18, id="deadline plus 9"),
        pytest.param(1, 'sleep "$grace_seconds"', "sleep 400", 790, id="grace not used"),
        pytest.param(1, 'timeout_seconds="$3"', "timeout_seconds=900", 780, id="fallback limit"),
        pytest.param(1, FALLBACK_CALL, "run_with_deadline 900 gh ", 780, id="own phase limit"),
        pytest.param(
            1, '"$url" || fetch', '"$url" || { sleep 60; false; } || fetch', 120, id="wait between"
        ),
        pytest.param(1, "\tactual=", "\tsleep 400\n\tactual=", 400, id="wait after a download"),
        pytest.param(0, "chmod +x", "sleep 20\nchmod +x", 20, id="wait in the step"),
        pytest.param(1, MISMATCH, "\t\tsleep 600\n" + MISMATCH, 600, id="wait on wrong bytes"),
        pytest.param(
            1,
            '"$url" || fetch',
            '"$url" || { [[ $? != 22 ]] || sleep 300; false; } || fetch',
            300,
            id="wait on an HTTP error",
        ),
        pytest.param(
            0,
            FETCH,
            "for i in 1 2 3; do fetch_verified u d 9 9 o || sleep 7; done\n" + FETCH,
            42,
            id="waits in a loop",
        ),
        pytest.param(
            1,
            '"$url" || fetch',
            '"$url" && sleep 900 || fetch',
            900,
            id="wait after curl worked",
        ),
        pytest.param(
            0, "chmod +x", 'echo ok >>"$GITHUB_STEP_SUMMARY"\nchmod +x', 0, id="summary line"
        ),
        pytest.param(0, "scanner=", 'echo "sleep 9 for this job"\nscanner=', 0, id="message"),
        pytest.param(0, "scanner=", "# fetch_verified, sleep 9\nscanner=", 0, id="comment"),
        pytest.param(1, "|| fetch_release", "|| \\\n\t\tfetch_release", 0, id="wrapped line"),
    ],
)
def test_the_download_bound_follows_the_code(
    tmp_path: Path, present_seconds: int, source: int, old: str, new: str, added: int
) -> None:
    """Every edit that waits longer raises the bound by at least that; wording does not."""
    assert download_seconds(tmp_path, *edited(source, old, new)) == present_seconds + added


@BASH_STEP
@pytest.mark.parametrize(
    ("source", "old", "new", "reason"),
    [
        pytest.param(
            1,
            '"$url" || fetch',
            '"$url" || curl --max-time 900 "$url" || fetch',
            "no deadline ends it",
            id="mirror without a deadline",
        ),
        pytest.param(1, FALLBACK_CALL, "gh ", "no deadline ends it", id="gh without a deadline"),
        pytest.param(
            0,
            "chmod +x",
            'fetch_verified "https://github.com/a/b/releases/download/c/d" '
            '"${OSV_SCANNER_SHA256}" 9 9 "$scanner"\nchmod +x',
            "more than one download",
            id="second download",
        ),
        pytest.param(
            1,
            MISMATCH,
            '\t\tfetch_release_fallback "$url" "$max_bytes" "$timeout_seconds" "$output"\n'
            + MISMATCH,
            "more than one download",
            id="second download on wrong bytes",
        ),
        pytest.param(
            1, "\tactual=", "\ttimeout 900 true\n\tactual=", "add the tool", id="unknown tool"
        ),
        pytest.param(
            1,
            "\tactual=",
            "\t(sleep 400; true)\n\tactual=",
            "a wait outside the step",
            id="hidden wait",
        ),
        pytest.param(0, " 67108864 120 ", " 67108864 ", "exit status", id="no timeout"),
        pytest.param(1, "grace_seconds=5", "grace_seconds=5m", "no whole seconds", id="minutes"),
    ],
)
def test_a_download_without_a_bound_is_refused(
    tmp_path: Path, source: int, old: str, new: str, reason: str
) -> None:
    """A download that the bound cannot count is an error, never a default."""
    with pytest.raises(AssertionError, match=reason):
        download_seconds(tmp_path, *edited(source, old, new), hold=3)


def with_env_grace(level: str, value: str) -> tuple[str, str, dict[str, str]]:
    """Let the library read its stop delay from a variable set at one level."""
    doc = ciwf.load(WORKFLOW)
    job = doc["jobs"]["scan"]
    step = next(step for step in job["steps"] if "fetch_verified" in step.get("run", ""))
    place = {"workflow": doc, "job": job, "step": step}[level]
    place["env"] = place.get("env", {}) | {"GRACE": value}
    run, library, env = download_sources(doc)
    assert library.count("grace_seconds=5") == 1
    return run, library.replace("grace_seconds=5", 'grace_seconds="${GRACE:-5}"'), env


@BASH_STEP
@pytest.mark.parametrize("level", ["workflow", "job", "step"])
def test_a_limit_from_the_environment_is_measured(
    tmp_path: Path, present_seconds: int, level: str
) -> None:
    """A limit set in the env of the workflow, the job or the step counts."""
    sources = with_env_grace(level, "900")
    assert download_seconds(tmp_path, *sources) == present_seconds + 2 * 895


def test_an_empty_environment_key_is_read_as_none_set() -> None:
    """An `env:` key without a value above the step changes nothing and is no crash."""
    doc = ciwf.load(WORKFLOW)
    expected = download_sources(doc)[2]
    assert not doc["jobs"]["scan"].get("env"), "the job sets values, so emptying it would lose them"
    doc["jobs"]["scan"]["env"] = None
    assert download_sources(doc)[2] == expected


@BASH_STEP
def test_a_limit_from_an_expression_is_refused(tmp_path: Path) -> None:
    """The test cannot know the value of an expression, so it never takes a default."""
    with pytest.raises(AssertionError, match="no whole seconds"):
        download_seconds(tmp_path, *with_env_grace("step", "${{ inputs.grace }}"), hold=3)


@BASH_STEP
def test_a_longer_download_no_longer_fits_the_job(tmp_path: Path) -> None:
    """A limit raised in the workflow raises the bound past the job limit."""
    sources = edited(0, " 67108864 120 ", " 67108864 900 ")
    assert scan_job_seconds(download_seconds(tmp_path, *sources)) >= job_seconds()


def test_only_pypi_downloaded() -> None:
    """Reject stale multi-ecosystem inputs or an oversized job timeout."""
    doc = ciwf.load(WORKFLOW)
    assert "ecosystems" not in ciwf.triggers(doc)["workflow_call"]["inputs"]
    for caller in (ciwf.load(CALLER), rendered_caller()):
        assert "ecosystems" not in caller["jobs"]["osv-scan"]["with"]
    assert doc["jobs"]["scan"]["timeout-minutes"] <= 40


def test_scan_job_sets_up_the_pinned_python_before_the_cli() -> None:
    """The CLI needs Python 3.12 or newer, whatever the caller's runner image holds.

    The update bot moves the version, so the test holds the floor of ADR-0048 and the
    exact form X.Y, not one number.
    """
    steps = list(scan_steps().values())
    names = [step["name"] for step in steps]
    setup = scan_steps()["Set up Python"]
    assert setup["uses"].startswith("actions/setup-python@")
    assert len(setup["uses"].split("@", 1)[1]) == 40
    assert set(setup["with"]) == {"python-version"}
    version = re.fullmatch(r"3\.(\d+)", setup["with"]["python-version"])
    assert version is not None
    assert int(version[1]) >= 12
    assert setup["if"] == READY_AND_ENABLED
    first_cli = next(i for i, step in enumerate(steps) if "python3 -I" in step.get("run", ""))
    assert names.index("Set up Python") < first_cli
