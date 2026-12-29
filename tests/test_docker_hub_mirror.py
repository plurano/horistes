# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for the shared Docker Hub mirror composite action and daemon.json merge script."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import ROOT

ACTION = ROOT / "actions/docker-hub-mirror/action.yml"
SCRIPT = ROOT / "actions/docker-hub-mirror/docker-hub-mirror.sh"
DEFAULT_MIRROR = "https://mirror.gcr.io"
MIRROR_DESCRIPTION = "Registry mirror URL; empty uses the script's default mirror"


def require_jq() -> None:
    """Skip a --print test case only when jq is absent from PATH."""
    if shutil.which("jq") is None:
        pytest.skip("jq is not installed")


def run_mirror(*args: str, mirror: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run docker-hub-mirror.sh under bash with an isolated DOCKER_HUB_MIRROR setting."""
    env = os.environ.copy()
    env.pop("DOCKER_HUB_MIRROR", None)
    if mirror is not None:
        env["DOCKER_HUB_MIRROR"] = mirror
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def check_action_manifest(doc: object) -> None:
    """Verify action.yml composite structure, mirror input default, env and script path."""
    assert isinstance(doc, dict)
    assert doc.get("name") == "Configure Docker Hub mirror"
    assert doc.get("description") == "Pull Docker Hub images through a pull-through mirror"
    assert "outputs" not in doc
    assert doc.get("inputs") == {
        "mirror": {
            "description": MIRROR_DESCRIPTION,
            "required": False,
            "default": "",
        }
    }
    runs = doc.get("runs")
    assert isinstance(runs, dict)
    assert runs.get("using") == "composite"
    steps = runs.get("steps")
    assert isinstance(steps, list) and len(steps) == 1
    step = steps[0]
    assert isinstance(step, dict)
    assert step.get("name") == "Configure Docker daemon mirror"
    assert step.get("shell") == "bash"
    assert step.get("env") == {"DOCKER_HUB_MIRROR": "${{ inputs.mirror }}"}
    assert step.get("run") == 'bash "$GITHUB_ACTION_PATH/docker-hub-mirror.sh"'


def test_print_preserves_existing_daemon_keys(tmp_path: Path) -> None:
    """Merging into a runner daemon.json preserves cgroup keys and adds the default mirror."""
    require_jq()
    runner = tmp_path / "runner.json"
    runner.write_text(
        '{"exec-opts":["native.cgroupdriver=cgroupfs"],"cgroup-parent":"/actions_job"}',
        encoding="utf-8",
    )
    res = run_mirror("--print", str(runner))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {
        "exec-opts": ["native.cgroupdriver=cgroupfs"],
        "cgroup-parent": "/actions_job",
        "registry-mirrors": [DEFAULT_MIRROR],
    }


def test_print_is_idempotent_and_keeps_existing_mirrors(tmp_path: Path) -> None:
    """A second merge adds no duplicate entry and existing mirrors in daemon.json remain."""
    require_jq()
    first = tmp_path / "first.json"
    first.write_text(
        '{"exec-opts":["native.cgroupdriver=cgroupfs"],"cgroup-parent":"/actions_job"}',
        encoding="utf-8",
    )
    merged = run_mirror("--print", str(first))
    assert merged.returncode == 0, merged.stderr

    twice = tmp_path / "twice.json"
    twice.write_text(merged.stdout, encoding="utf-8")
    again = run_mirror("--print", str(twice))
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout) == json.loads(merged.stdout)
    assert json.loads(again.stdout)["registry-mirrors"] == [DEFAULT_MIRROR]

    other = tmp_path / "other.json"
    other.write_text('{"registry-mirrors":["https://other.example"]}', encoding="utf-8")
    kept = run_mirror("--print", str(other))
    assert kept.returncode == 0, kept.stderr
    assert json.loads(kept.stdout) == {
        "registry-mirrors": ["https://other.example", DEFAULT_MIRROR]
    }


def test_print_keeps_existing_mirror_order(tmp_path: Path) -> None:
    """Existing mirrors keep their order (Docker tries them in order); the default is appended."""
    require_jq()
    ordered = tmp_path / "ordered.json"
    ordered.write_text(
        '{"registry-mirrors":["https://z-primary.example","https://a-backup.example"]}',
        encoding="utf-8",
    )
    kept = run_mirror("--print", str(ordered))
    assert kept.returncode == 0, kept.stderr
    assert json.loads(kept.stdout)["registry-mirrors"] == [
        "https://z-primary.example",
        "https://a-backup.example",
        DEFAULT_MIRROR,
    ]


def test_print_whitespace_only_file_starts_from_empty_object(tmp_path: Path) -> None:
    """Whitespace-only daemon.json, which Docker reads as empty, starts from {}."""
    require_jq()
    blank = tmp_path / "blank.json"
    blank.write_text(" \n\t\n", encoding="utf-8")
    merged = run_mirror("--print", str(blank))
    assert merged.returncode == 0, merged.stderr
    assert json.loads(merged.stdout) == {"registry-mirrors": [DEFAULT_MIRROR]}


def test_print_missing_or_empty_file_starts_from_empty_object(tmp_path: Path) -> None:
    """A missing or zero-byte daemon.json starts from {} and yields the default mirror."""
    require_jq()
    absent = run_mirror("--print", str(tmp_path / "absent.json"))
    assert absent.returncode == 0, absent.stderr
    assert json.loads(absent.stdout) == {"registry-mirrors": [DEFAULT_MIRROR]}

    empty_file = tmp_path / "empty.json"
    empty_file.write_text("", encoding="utf-8")
    empty = run_mirror("--print", str(empty_file))
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty.stdout) == {"registry-mirrors": [DEFAULT_MIRROR]}


def test_print_empty_input_uses_script_default(tmp_path: Path) -> None:
    """An empty DOCKER_HUB_MIRROR (the action's default input) yields the script default."""
    require_jq()
    empty = run_mirror("--print", str(tmp_path / "absent.json"), mirror="")
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty.stdout) == {"registry-mirrors": [DEFAULT_MIRROR]}


SUDO_STUB = """#!/usr/bin/env bash
case "$1" in
test | cat) exit 1 ;;
dockerd)
	cp "$4" "$STUB_DIR/validated.json"
	[[ "$STUB_VALIDATE" == ok ]] && exit 0
	printf 'unable to configure the Docker daemon\\n' >&2
	exit 1
	;;
tee) cat >"$STUB_DIR/installed.json" ;;
systemctl) printf '%s\\n' "$*" >>"$STUB_DIR/calls" ;;
*) exit 99 ;;
esac
"""
DOCKER_STUB = """#!/usr/bin/env bash
if [[ "$1" == info && "${2:-}" == --format ]]; then
	printf '["https://mirror.gcr.io/"]\\n'
fi
"""


def run_apply(tmp_path: Path, validate: str) -> subprocess.CompletedProcess[str]:
    """Run apply mode on a stubbed Linux runner; sudo, dockerd and docker are recording stubs."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, text in {
        "uname": "#!/usr/bin/env bash\nprintf 'Linux\\n'\n",
        "sudo": SUDO_STUB,
        "docker": DOCKER_STUB,
    }.items():
        stub = stubs / name
        stub.write_text(text, encoding="utf-8")
        stub.chmod(0o755)
    env = os.environ.copy()
    env.pop("DOCKER_HUB_MIRROR", None)
    env.update(
        PATH=f"{stubs}{os.pathsep}{env.get('PATH', '')}",
        STUB_DIR=str(tmp_path),
        STUB_VALIDATE=validate,
    )
    return subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30, check=False
    )


def test_apply_installs_only_a_validated_configuration(tmp_path: Path) -> None:
    """dockerd validates the merged candidate before it replaces the live daemon.json."""
    require_jq()
    done = run_apply(tmp_path, "ok")
    assert done.returncode == 0, done.stderr
    validated = json.loads((tmp_path / "validated.json").read_text(encoding="utf-8"))
    installed = json.loads((tmp_path / "installed.json").read_text(encoding="utf-8"))
    assert validated == installed == {"registry-mirrors": [DEFAULT_MIRROR]}
    assert (tmp_path / "calls").read_text(encoding="utf-8") == "systemctl restart docker\n"
    assert "docker.io pulls go through https://mirror.gcr.io" in done.stdout


def test_apply_rejected_configuration_leaves_daemon_untouched(tmp_path: Path) -> None:
    """A candidate dockerd rejects is never installed and Docker is never restarted."""
    require_jq()
    done = run_apply(tmp_path, "reject")
    assert done.returncode == 1, done.stdout
    assert (tmp_path / "validated.json").exists()
    assert not (tmp_path / "installed.json").exists()
    assert not (tmp_path / "calls").exists()
    assert "dockerd rejected the merged configuration" in done.stdout


def test_print_respects_docker_hub_mirror_override(tmp_path: Path) -> None:
    """Setting DOCKER_HUB_MIRROR overrides the default mirror URL in the merged output."""
    require_jq()
    custom = run_mirror(
        "--print",
        str(tmp_path / "absent.json"),
        mirror="https://mirror.example",
    )
    assert custom.returncode == 0, custom.stderr
    assert json.loads(custom.stdout) == {"registry-mirrors": ["https://mirror.example"]}


def test_print_malformed_json_fails_without_output(tmp_path: Path) -> None:
    """Malformed daemon.json fails in jq with non-zero status and no standard output."""
    require_jq()
    broken = tmp_path / "broken.json"
    broken.write_text('{"exec-opts": [', encoding="utf-8")
    res = run_mirror("--print", str(broken))
    assert res.returncode not in (0, 2, 126, 127), res.stderr
    assert res.stdout == ""
    assert "jq:" in res.stderr


@pytest.mark.parametrize(
    "bad_args",
    [
        ("--print",),
        ("--print", "one.json", "two.json"),
        ("extra",),
    ],
    ids=["missing-file", "extra-print-arg", "unknown-arg"],
)
def test_wrong_usage_exits_2(bad_args: tuple[str, ...]) -> None:
    """Missing --print file, extra --print operand, or unknown argument exits with status 2."""
    res = run_mirror(*bad_args)
    assert res.returncode == 2
    assert res.stdout == ""
    assert "usage:" in res.stderr


def test_action_manifest_wires_mirror_input_and_script_path(tmp_path: Path) -> None:
    """Composite action declares mirror input default, DOCKER_HUB_MIRROR env and script run."""
    doc = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    check_action_manifest(doc)

    uname_stub = tmp_path / "uname"
    uname_stub.write_text("#!/usr/bin/env bash\nprintf 'Darwin\\n'\n", encoding="utf-8")
    uname_stub.chmod(0o755)
    sudo_stub = tmp_path / "sudo"
    sudo_stub.write_text("#!/usr/bin/env bash\nexit 99\n", encoding="utf-8")
    sudo_stub.chmod(0o755)
    step = doc["runs"]["steps"][0]
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}",
        "GITHUB_ACTION_PATH": str(SCRIPT.parent),
        "DOCKER_HUB_MIRROR": DEFAULT_MIRROR,
    }
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "docker-hub-mirror: skip: Darwin runners" in done.stdout


@pytest.mark.parametrize(
    "defect",
    ["bad-using", "bad-default", "bad-env", "bad-run"],
)
def test_planted_action_manifest_defect_is_refused(defect: str) -> None:
    """Planted defects in composite kind, mirror default, env or script path fail the check."""
    planted = copy.deepcopy(yaml.safe_load(ACTION.read_text(encoding="utf-8")))
    if defect == "bad-using":
        planted["runs"]["using"] = "node20"
    elif defect == "bad-default":
        planted["inputs"]["mirror"]["default"] = "https://wrong.example"
    elif defect == "bad-env":
        planted["runs"]["steps"][0]["env"] = {"DOCKER_HUB_MIRROR": "literal"}
    else:
        planted["runs"]["steps"][0]["run"] = "bash docker-hub-mirror.sh"
    with pytest.raises(AssertionError):
        check_action_manifest(planted)
