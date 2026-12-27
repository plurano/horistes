# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check generator configuration, command failures, timeouts and convergence."""

import json
import os
import time

import pytest
from test_regenerate_action import CONFIG, DECLARED, GENERATED, SCHEMA, checkout, command, invoke


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="requires POSIX process groups")
@pytest.mark.parametrize("code", [0, 4], ids=["success", "failure"])
def test_exit_stops_descendants(tmp_path, code):
    """A background writer must stop when its parent exits, even on success."""
    child = "from pathlib import Path; import time; time.sleep(2); Path('../late').touch()"
    cmd = command(
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"raise SystemExit({code})"
    )
    done = invoke(checkout(tmp_path, cmd))
    assert done.returncode == (2 if code else 0), done.stderr
    if code:
        assert f"exit status {code}" in done.stderr
    time.sleep(2.5)
    assert not (tmp_path / "late").exists()


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="requires POSIX process groups")
def test_timeout_stops_descendants(tmp_path):
    """A grandchild that outlives the deadline would write a second marker."""
    child = (
        "from pathlib import Path; import time; Path('started').touch(); "
        "time.sleep(2); Path('late').touch()"
    )
    cmd = command(
        f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\n"
        "time.sleep(30)",
        timeout=1,
    )
    root = checkout(tmp_path, cmd)
    done = invoke(root)
    assert done.returncode == 2 and "timed out" in done.stderr
    assert (root / "started").exists()
    time.sleep(2.1)
    assert not (root / "late").exists()


@pytest.mark.parametrize(
    ("cmd", "reason"),
    [
        (command("raise SystemExit(4)"), "exit status 4"),
        (command("import time\ntime.sleep(30)", 1), "timed out"),
        ({"argv": ["./nonexistent"], "timeout": 1}, "nonexistent"),
    ],
)
def test_command_error(tmp_path, cmd, reason):
    """Stop at a failed or timed-out command and leave later commands untouched."""
    root = checkout(tmp_path, cmd, command())
    done = invoke(root)
    assert done.returncode == 2 and reason in done.stderr
    assert (root / GENERATED).read_bytes() == b"old"
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"extra": 0}, "extra"),
        ({"schema": "wrong"}, "schema"),
        ({"passes": 0}, "passes"),
        ({"passes": 9}, "passes"),
        ({"passes": True}, "passes"),
        ({"passes": 1.0}, "passes"),
        ({"commands": None}, "commands"),
        ({"commands": []}, "commands"),
        ({"commands": [command()] * 65}, "commands"),
        ({"commands": ["shell"]}, "commands[0]"),
        ({"commands": [{**command(), "shell": True}]}, "shell"),
        ({"commands": [{"argv": ["tool"]}]}, "timeout"),
        ({"commands": [command(timeout=0)]}, "timeout"),
        ({"commands": [command(timeout=3601)]}, "timeout"),
        ({"commands": [command(timeout=True)]}, "timeout"),
        ({"commands": [command(timeout="1")]}, "timeout"),
        ({"commands": [{"argv": [], "timeout": 1}]}, "argv"),
        ({"commands": [{"argv": ["tool", 1], "timeout": 1}]}, "argv"),
        ({"commands": [{"argv": "tool", "timeout": 1}]}, "argv"),
        ({"commands": [{"argv": [""], "timeout": 1}]}, "argv"),
    ],
)
def test_bad_config(tmp_path, override, field):
    """Identify the bad field before any command runs."""
    root = checkout(tmp_path)
    data = {"schema": SCHEMA, "commands": [command()], **override}
    (root / CONFIG).write_text(json.dumps(data), encoding="utf-8")
    done = invoke(root, "check")
    assert done.returncode == 2 and field in done.stderr
    assert (root / GENERATED).read_bytes() == b"old"


def test_duplicate_key(tmp_path):
    """A second commands field must not shadow the first one."""
    root = checkout(tmp_path)
    (root / CONFIG).write_text('{"commands": [], "commands": []}', encoding="utf-8")
    done = invoke(root, "check")
    assert done.returncode == 2 and "duplicate key 'commands'" in done.stderr


def test_config_boundaries(tmp_path):
    """Check all inclusive upper bounds without running the generators."""
    root = checkout(tmp_path, *([command(timeout=3600)] * 64), passes=8, config="other.json")
    done = invoke(root, "check", "--config", "other.json")
    assert done.returncode == 0, done.stderr
    assert (root / GENERATED).read_bytes() == b"old"


@pytest.mark.parametrize(
    "path", ["../x", "a..b", "/abs", "a\\b", "dir/", "./x", "x\nx", "C:/file", ".github"]
)
def test_bad_declared_path(tmp_path, path):
    """Reject paths the train cannot accept, directories and duplicate declarations."""
    done = invoke(checkout(tmp_path, declared=path), "check")
    assert done.returncode == 2 and DECLARED in done.stderr


@pytest.mark.parametrize(("passes", "result"), [(3, 0), (2, 1)])
def test_settles_on_third_pass(tmp_path, passes, result):
    """Rerun the whole list in order until the bytes, not just status codes, agree."""
    first = command("p.write_bytes({b'old': b'a', b'b': b'c'}.get(p.read_bytes(), b'c'))")
    second = command("if p.read_bytes() == b'a': p.write_bytes(b'b')")
    root = checkout(tmp_path, first, second, passes=passes, config="other.json")
    done = invoke(root, "write", "--config", "other.json")
    assert done.returncode == result, done.stderr
    if result == 0:
        assert (tmp_path / "out/files" / GENERATED).read_bytes() == b"c"
    else:
        assert "did not settle" in done.stderr and not (tmp_path / "out").exists()


def test_never_settles(tmp_path):
    """An append on every pass must fail even at the maximum budget."""
    root = checkout(tmp_path, command("p.write_bytes(p.read_bytes() + b'x')"), passes=8)
    done = invoke(root)
    assert done.returncode == 1 and "did not settle" in done.stderr
    assert (root / GENERATED).read_bytes() == b"oldxxxxxxxx"
    assert not (tmp_path / "out").exists()
