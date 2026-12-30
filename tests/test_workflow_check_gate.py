# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Workflow-check gate: reusable workflow structure, pinned tools, callers render correctly."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
import render

WORKFLOW = ROOT / ".github/workflows/workflow-check.yml"
TEMPLATE = ROOT / "templates/callers/workflow-check.yml.tmpl"


def test_workflow_permissions_and_shape() -> None:
    doc = ciwf.load(WORKFLOW)
    assert doc.get("permissions") == {}
    assert doc["jobs"]["check"]["permissions"] == {"contents": "read"}
    assert doc["jobs"]["check"]["timeout-minutes"] == 10
    assert doc["jobs"]["check"]["name"] == "Workflow check"


def test_workflow_actionlint_pins_match_ci() -> None:
    doc = ciwf.load(WORKFLOW)
    ci_doc = ciwf.load(ROOT / ".github/workflows/ci.yml")
    assert doc["env"]["ACTIONLINT_VERSION"] == ci_doc["env"]["ACTIONLINT_VERSION"]
    assert doc["env"]["ACTIONLINT_SHA256"] == ci_doc["env"]["ACTIONLINT_SHA256"]


QUEUE_ENDPOINTS = ["https://proxy.golang.org", "https://sum.golang.org"]


def test_queue_lint_uses_the_workflow_owners_locked_module() -> None:
    doc = ciwf.load(WORKFLOW)
    option = ciwf.triggers(doc)["workflow_call"]["inputs"]["queue-aware"]
    assert option["type"] == "boolean" and option["default"] is False
    steps = doc["jobs"]["check"]["steps"]
    install = next(s for s in steps if s.get("name") == "Install the pinned actionlint")
    assert install["env"]["QUEUE_AWARE"] == "${{ inputs.queue-aware }}"
    assert "tools/actionlint.sum" in _sparse_paths()
    script = install["run"]
    assert 'if [ "$QUEUE_AWARE" = true ]; then' in script
    urls = " ".join(QUEUE_ENDPOINTS)
    assert (
        f'bash workflow-check-source/tools/install-actionlint.sh "$RUNNER_TEMP/bin" \\\n    {urls}'
        in script
    )
    verify = ciwf.load(ROOT / ".github/workflows/ci.yml")["jobs"]["verify"]
    ci = verify["steps"]
    check = next(s for s in ci if s.get("name") == "Verify the queue-aware actionlint lock")
    scan = next(s for s in ci if s.get("name") == "Scan every commit for secrets")
    gate = next(s for s in ci if s.get("name") == "Verification gate")
    assert ci.index(scan) < ci.index(gate) < ci.index(check)
    assert scan["id"] == "history_scan"
    assert gate["timeout-minutes"] == 20
    assert check["timeout-minutes"] == 5
    # The suite cannot use up the minutes of the probe: 5 more are left for the setup.
    assert verify["timeout-minutes"] >= gate["timeout-minutes"] + check["timeout-minutes"] + 5
    assert check["if"] == "${{ !cancelled() && steps.history_scan.outcome == 'success' }}"
    assert "continue-on-error" not in gate
    assert check["run"].splitlines() == [
        f'bash tools/install-actionlint.sh "$RUNNER_TEMP/queue-check" {urls}',
        'bash tools/check-actionlint-queue.sh "$RUNNER_TEMP/queue-check/actionlint"',
    ]
    assert "if" not in gate and "continue-on-error" not in check
    assert script.index("exit 0") < script.index("fetch_verified")
    lock = (ROOT / "tools/actionlint.sum").read_text(encoding="utf-8").splitlines()
    assert lock == sorted(set(lock))
    assert sum(line.startswith("github.com/astral-sh/actionlint ") for line in lock) == 1
    assert all(re.fullmatch(r"\S+ v\S+ h1:[a-zA-Z0-9+/]{43}=", line) for line in lock)


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
@pytest.mark.parametrize(
    "drift,install_status,metadata_status",
    [
        (None, 0, 0),
        ("changed", 0, 0),
        ("missing", 0, 0),
        ("extra", 0, 0),
        (None, 3, 0),
        (None, 0, 3),
    ],
)
def test_queue_lint_checks_the_installed_dependencies(
    tmp_path: Path, drift: str | None, install_status: int, metadata_status: int
) -> None:
    if shutil.which("bash") is None:
        pytest.skip("bash executable not found")
    steps = ciwf.load(WORKFLOW)["jobs"]["check"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Install the pinned actionlint")
    target = tmp_path / "workflow-check-source/tools/actionlint.sum"
    target.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "tools/install-actionlint.sh", target.parent / "install-actionlint.sh")
    lock = (ROOT / "tools/actionlint.sum").read_text(encoding="utf-8")
    target.write_text(lock, encoding="utf-8")
    rows = lock.splitlines()
    last = rows[-1]
    if drift == "changed":
        rows[-1] = last.split(" h1:")[0] + " h1:wrong"
    elif drift == "missing":
        rows.pop()
    elif drift == "extra":
        rows.append("zz.example/extra v1.0.0 h1:extra")
    (tmp_path / "modules").write_text(
        "".join(f"{'mod' if i == 0 else 'dep'} {row}\n" for i, row in enumerate(rows)),
        encoding="utf-8",
    )
    stub = """
RUNNER_TEMP=$PWD
QUEUE_AWARE=true
go() {
  case "$1" in
    -C) test "$3" = install && touch "$GOBIN/actionlint" && return "$INSTALL_STATUS" ;;
    version) cat modules && return "$METADATA_STATUS" ;;
    *) exit 5 ;;
  esac
}
export -f go
"""
    done = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", stub + script],
        env=dict(
            os.environ, INSTALL_STATUS=str(install_status), METADATA_STATUS=str(metadata_status)
        ),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    expected = install_status or metadata_status or int(drift is not None)
    assert done.returncode == expected, done.stderr
    assert (tmp_path / "bin/actionlint").exists() == (expected == 0)
    if drift:
        report = {"changed": "h1:wrong", "missing": f"-{last}", "extra": "+zz.example/extra"}
        assert report[drift] in done.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
@pytest.mark.parametrize(
    "refused,report,expected",
    [
        ("queue: wrong|queue: max,", "[syntax-check]", 0),
        ("queue: max|queue: wrong", "[syntax-check]", 1),
        ("queue: wrong", "[syntax-check]", 1),
        ("queue: wrong|queue: max,", "crashed", 1),
    ],
    ids=["queue-aware", "queue-unknown", "accepts-invalid", "other-error"],
)
def test_probe_judges_the_linter(tmp_path: Path, refused: str, report: str, expected: int) -> None:
    """A stand-in linter with queue support passes; each wrong one fails the probe."""
    if shutil.which("bash") is None:
        pytest.skip("Bash unavailable")
    linter = tmp_path / "actionlint"
    linter.write_text(
        f"#!/bin/sh\nif grep -Eq '{refused}' \"$1\"; then echo '{report}'; exit 1; fi\n",
        encoding="utf-8",
    )
    linter.chmod(0o755)
    done = subprocess.run(
        ["bash", str(ROOT / "tools/check-actionlint-queue.sh"), str(linter)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert done.returncode == expected, done.stdout + done.stderr
    assert ("expected status" in done.stderr) == (expected == 1)


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
def test_partial_refresh_write_preserves_lock(tmp_path: Path) -> None:
    lock = tmp_path / "actionlint.sum"
    original = (ROOT / "tools/actionlint.sum").read_bytes()
    lock.write_bytes(original)
    shutil.copyfile(ROOT / "tools/install-actionlint.sh", tmp_path / "install-actionlint.sh")
    script = """
go() {
  case "$1" in
    -C) touch "$GOBIN/actionlint" ;;
    version) awk '{print (NR == 1 ? "mod" : "dep"), $0}' actionlint.sum ;;
    *) return 5 ;;
  esac
}
cp() { printf 'partial' >"$2"; return 7; }
export -f go cp
bash install-actionlint.sh --refresh "$@"
"""
    done = subprocess.run(
        ["bash", "-c", script, "refresh", *QUEUE_ENDPOINTS],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert done.returncode == 7, done.stderr
    assert lock.read_bytes() == original
    assert not list(tmp_path.glob("actionlint.sum.tmp.*"))


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
def test_installer_keeps_checksum_verification_on(tmp_path: Path) -> None:
    """Go gets the proxy and checksum database, whatever the caller's environment says."""
    if shutil.which("bash") is None:
        pytest.skip("Bash unavailable")
    names = ("GOTOOLCHAIN", "GOPROXY", "GOSUMDB", "GONOPROXY", "GONOSUMDB", "GOWORK")
    go = tmp_path / "go"
    lines = "".join(f'echo "{name}=${name}"\n' for name in names)
    go.write_text(f"#!/bin/sh\n{{\n{lines}}} >go-env\nexit 9\n", encoding="utf-8")
    go.chmod(0o755)
    weak = {"GOPROXY": "direct", "GOSUMDB": "off", "GOPRIVATE": "*", "GOTOOLCHAIN": "auto"}
    weak |= {"GONOPROXY": "github.com", "GONOSUMDB": "github.com", "GOWORK": "auto"}
    done = subprocess.run(
        ["bash", str(ROOT / "tools/install-actionlint.sh"), "out", *QUEUE_ENDPOINTS],
        cwd=tmp_path,
        env=dict(os.environ, **weak, PATH=f"{tmp_path}:{os.environ['PATH']}"),
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert done.returncode == 9, done.stderr
    assert (tmp_path / "go-env").read_text(encoding="utf-8").splitlines() == [
        "GOTOOLCHAIN=local",
        "GOPROXY=https://proxy.golang.org",
        "GOSUMDB=sum.golang.org",
        "GONOPROXY=none",
        "GONOSUMDB=none",
        "GOWORK=off",
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
@pytest.mark.parametrize(
    "endpoints",
    [
        [],
        QUEUE_ENDPOINTS[:1],
        ["direct", QUEUE_ENDPOINTS[1]],
        [QUEUE_ENDPOINTS[0], "off"],
        [*QUEUE_ENDPOINTS, "extra"],
    ],
)
def test_invalid_endpoints_stop_before_go(tmp_path: Path, endpoints: list[str]) -> None:
    if shutil.which("bash") is None:
        pytest.skip("Bash unavailable")
    go = tmp_path / "go"
    go.write_text("#!/bin/sh\ntouch invoked\nexit 99\n", encoding="utf-8")
    go.chmod(0o755)
    done = subprocess.run(
        ["bash", str(ROOT / "tools/install-actionlint.sh"), "out", *endpoints],
        cwd=tmp_path,
        env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}"),
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert done.returncode == 2, done.stderr
    assert not (tmp_path / "invoked").exists()
    assert not (tmp_path / "out").exists()


def test_workflow_steps_guarded_after_draft_stop() -> None:
    doc = ciwf.load(WORKFLOW)
    steps = doc["jobs"]["check"]["steps"]
    assert steps[0]["name"] == "Stop on a draft pull request"
    assert steps[0]["if"] == "github.event.pull_request.draft == true"
    for step in steps[1:]:
        guard = "github.event.pull_request.draft != true"
        needs = {
            "Install the pinned actionlint": "pin_tools",
            "Run actionlint on caller workflows": "lint_install",
        }
        if step["name"] in needs:
            required = needs[step["name"]]
            guard = (
                "${{ !cancelled() && " + guard + f" && steps.{required}.outcome == 'success' }}}}"
            )
        assert step.get("if") == guard


def test_workflow_tools_checkout_parameters() -> None:
    doc = ciwf.load(WORKFLOW)
    steps = doc["jobs"]["check"]["steps"]
    checkout = [s for s in steps if s.get("name") == "Check out the check tools"]
    assert len(checkout) == 1
    with_block = checkout[0]["with"]
    assert with_block["repository"] == "${{ job.workflow_repository }}"
    assert with_block["ref"] == "${{ job.workflow_sha }}"
    assert with_block["path"] == "workflow-check-source"
    assert with_block["persist-credentials"] is False
    assert with_block["sparse-checkout-cone-mode"] is False

    sparse_paths = [p.strip() for p in with_block["sparse-checkout"].splitlines() if p.strip()]
    assert "tools/pins.py" in sparse_paths
    assert "tools/ciwf.py" in sparse_paths
    assert "tools/forge.py" in sparse_paths
    assert "tools/results.py" in sparse_paths
    assert "requirements/tools.txt" in sparse_paths
    for rel in sparse_paths:
        assert (ROOT / rel).is_file(), f"sparse-checkout path {rel} must exist"


def _sparse_paths() -> list[str]:
    steps = ciwf.load(WORKFLOW)["jobs"]["check"]["steps"]
    checkout = next(s for s in steps if s.get("name") == "Check out the check tools")
    return [p.strip() for p in checkout["with"]["sparse-checkout"].splitlines() if p.strip()]


def _local_imports_missing(sparse: list[str]) -> set[str]:
    """Modules of tools/ that pins.py needs, directly or through each other, outside `sparse`."""
    seen: set[str] = set()
    todo = ["pins"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        tree = ast.parse((ROOT / "tools" / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            heads = [n.split(".")[0] for n in names]
            todo += [n for n in heads if (ROOT / "tools" / f"{n}.py").is_file()]
    return {f"tools/{n}.py" for n in seen} - set(sparse)


def test_sparse_checkout_holds_every_module_pins_needs() -> None:
    assert _local_imports_missing(_sparse_paths()) == set()


def test_planted_dropped_module_is_found() -> None:
    planted = [p for p in _sparse_paths() if p != "tools/forge.py"]
    assert _local_imports_missing(planted) == {"tools/forge.py"}


def test_workflow_caller_checkout_parameters() -> None:
    doc = ciwf.load(WORKFLOW)
    steps = doc["jobs"]["check"]["steps"]
    checkout = [s for s in steps if s.get("name") == "Check out the caller"]
    assert len(checkout) == 1
    assert checkout[0]["with"]["persist-credentials"] is False


def _picker() -> str:
    steps = ciwf.load(WORKFLOW)["jobs"]["check"]["steps"]
    install = [s for s in steps if s.get("name") == "Install the pinned zizmor and PyYAML"]
    assert len(install) == 1
    script = install[0]["run"]
    assert "--require-hashes" in script
    return script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]


def _pick(tmp_path: Path, requirements: str) -> subprocess.CompletedProcess[str]:
    source = tmp_path / "tools.txt"
    source.write_text(requirements, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", "-", str(source), str(tmp_path / "picked.txt")],
        input=_picker(),
        capture_output=True,
        text=True,
        check=False,
    )


def test_install_picks_the_hashed_zizmor_and_pyyaml_entries(tmp_path: Path) -> None:
    result = _pick(tmp_path, (ROOT / "requirements/tools.txt").read_text(encoding="utf-8"))
    assert result.returncode == 0, result.stderr
    picked = (tmp_path / "picked.txt").read_text(encoding="utf-8")
    heads = [line for line in picked.splitlines() if not line.startswith((" ", "#"))]
    assert sorted(h.split("==")[0] for h in heads) == ["pyyaml", "zizmor"]
    assert picked.count("--hash=sha256:") >= 2


def test_planted_missing_pyyaml_entry_fails(tmp_path: Path) -> None:
    text = (ROOT / "requirements/tools.txt").read_text(encoding="utf-8")
    planted = text.replace("\npyyaml==", "\nnot-pyyaml==")
    result = _pick(tmp_path, planted)
    assert result.returncode != 0
    assert "pyyaml" in result.stderr


def test_workflow_actionlint_installed_and_run() -> None:
    doc = ciwf.load(WORKFLOW)
    steps = doc["jobs"]["check"]["steps"]
    install = [s for s in steps if s.get("name") == "Install the pinned actionlint"]
    assert len(install) == 1
    assert "${ACTIONLINT_SHA256}" in install[0]["run"]
    assert "fetch_verified" in install[0]["run"]

    lint_step = [s for s in steps if s.get("name") == "Run actionlint on caller workflows"]
    assert len(lint_step) == 1
    assert "$RUNNER_TEMP/bin/actionlint" in lint_step[0]["run"]


def test_workflow_pins_check_invocation() -> None:
    doc = ciwf.load(WORKFLOW)
    steps = doc["jobs"]["check"]["steps"]
    check_step = [s for s in steps if s.get("name") == "Check action pins and comments"]
    assert len(check_step) == 1
    step = check_step[0]
    tools = next(s for s in steps if s.get("name") == "Install the pinned zizmor and PyYAML")
    install = next(s for s in steps if s.get("name") == "Install the pinned actionlint")
    lint = next(s for s in steps if s.get("name") == "Run actionlint on caller workflows")
    assert steps.index(tools) < steps.index(step) < steps.index(install) < steps.index(lint)
    assert install["id"] == "lint_install"
    assert all("continue-on-error" not in check for check in (install, lint))
    assert tools["id"] == "pin_tools"
    assert "continue-on-error" not in step
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert step["env"]["ZIZMOR"] == "${{ runner.temp }}/bin/zizmor"
    command = '"$RUNNER_TEMP/venv/bin/python" -I workflow-check-source/tools/pins.py check --root .'
    assert command in step["run"]


def test_caller_template_renders_and_reports_required_name() -> None:
    source = TEMPLATE.read_text(encoding="utf-8")
    rendered = render.render(source, render.SAMPLE, str(TEMPLATE))
    problems = render.caller_problems(rendered, ROOT)
    assert problems == []

    doc = yaml.load(rendered, Loader=ciwf.StrictLoader)
    assert doc["name"] == "Workflow check"
    assert "result" in doc["jobs"]
    assert doc["jobs"]["result"]["name"] == "Workflow check"
    assert doc["jobs"]["result"]["needs"] == "workflow-check"
    assert doc["jobs"]["workflow-check"]["name"] == "Workflow check"


def test_caller_template_planted_missing_result_job_fails() -> None:
    source = TEMPLATE.read_text(encoding="utf-8")
    rendered = render.render(source, render.SAMPLE, str(TEMPLATE))
    doc = yaml.load(rendered, Loader=ciwf.StrictLoader)
    del doc["jobs"]["result"]
    mutilated = yaml.dump(doc)
    problems = render.caller_problems(mutilated, ROOT)
    assert any("result" in p for p in problems)


# A path the job reads from its sparse checkout: literal characters only, so a
# reference this scan cannot resolve (a variable, a glob, quotes inside the path)
# is refused rather than read as a shorter path.
SOURCE_PATH = re.compile(r"workflow-check-source(/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)?(.?)")
PATH_END = frozenset(" \t\n'\";|&)<>")


def _sourced_tool_paths(steps: list[dict]) -> set[str]:
    """Paths under workflow-check-source/ that any run step of the job reads.

    Raises ValueError for a reference whose path this scan cannot resolve.
    """
    found: set[str] = set()
    for step in steps:
        for match in SOURCE_PATH.finditer(str(step.get("run", ""))):
            path, after = match.groups()
            if not path or (after and after not in PATH_END):
                raise ValueError(f"unresolved workflow-check-source reference: {match.group(0)!r}")
            found.add(path.removeprefix("/"))
    return found


def test_sparse_checkout_holds_every_file_a_step_reads() -> None:
    steps = ciwf.load(WORKFLOW)["jobs"]["check"]["steps"]
    read = _sourced_tool_paths(steps)
    assert "actions/verified-download/verified-download.sh" in read
    assert read - set(_sparse_paths()) == set()


def test_planted_dropped_sourced_script_is_found() -> None:
    steps = ciwf.load(WORKFLOW)["jobs"]["check"]["steps"]
    dropped = "actions/verified-download/verified-download.sh"
    planted = [p for p in _sparse_paths() if p != dropped]
    assert _sourced_tool_paths(steps) - set(planted) == {dropped}


@pytest.mark.parametrize(
    ("run", "path"),
    [
        (". 'workflow-check-source/tools/extra.sh'", "tools/extra.sh"),
        ('tool="workflow-check-source/tools/extra.sh"; . "$tool"', "tools/extra.sh"),
        ("python3 workflow-check-source/tools/extra.py|tee log", "tools/extra.py"),
    ],
    ids=["single-quoted", "assigned", "piped"],
)
def test_planted_quoted_or_embedded_path_is_found(run: str, path: str) -> None:
    assert _sourced_tool_paths([{"run": run}]) == {path}


@pytest.mark.parametrize(
    "run",
    [
        '. "workflow-check-source/$TOOL"',
        ". workflow-check-source/tools/${NAME}.sh",
        ". workflow-check-source/tools/*.sh",
        'src=workflow-check-source; . "$src/tools/extra.sh"',
        '. workflow-check-source"/tools/extra.sh"',
    ],
    ids=["variable", "braced-variable", "glob", "bare-directory", "quote-split"],
)
def test_planted_unresolved_reference_is_refused(run: str) -> None:
    with pytest.raises(ValueError, match="unresolved workflow-check-source reference"):
        _sourced_tool_paths([{"run": run}])
