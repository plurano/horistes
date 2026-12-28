# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check generator configuration, command failures, timeouts and convergence."""

import importlib.util
import json
import os
import secrets
import subprocess
import sys
import time

import pytest
from test_regenerate_action import (
    ACTION,
    CONFIG,
    DECLARED,
    GENERATED,
    SCHEMA,
    SCRIPT,
    checkout,
    command,
    invoke,
    isolated_env,
)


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
        (
            {"commands": [{"argv": ["tool"], "builtin": "tool-digests", "timeout": 1}]},
            "commands[0]",
        ),
        ({"commands": [{"timeout": 1}]}, "commands[0]"),
        ({"commands": [{"builtin": "unknown", "timeout": 1}]}, "commands[0]"),
        ({"commands": [{"builtin": 1, "timeout": 1}]}, "commands[0]"),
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


def _load_regenerate():
    """Load actions/regenerate/regenerate.py by path for unit checks."""
    spec = importlib.util.spec_from_file_location("regenerate_commands_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_builtin_tool_digests_accepted(tmp_path):
    """Accept the tool-digests builtin in check mode and map it to isolated tool_digests.py."""
    regenerate_action = _load_regenerate()
    parsed = regenerate_action.command({"builtin": "tool-digests", "timeout": 120}, 0)
    assert parsed.builtin is True
    assert parsed.timeout == 120
    assert parsed.argv == [sys.executable, "-I", "-B", str(ACTION / "tool_digests.py")]
    root = checkout(tmp_path, {"builtin": "tool-digests", "timeout": 120})
    done = invoke(root, "check")
    assert done.returncode == 0, done.stderr


BUILTIN = {"builtin": "tool-digests", "timeout": 120}


@pytest.mark.parametrize(
    ("order", "refused"),
    [
        ("b", None),
        ("ab", None),
        ("aab", None),
        ("abb", None),
        ("ba", 1),
        ("aba", 2),
        ("bba", 2),
        ("baab", 1),
    ],
)
def test_no_consumer_command_follows_a_builtin(tmp_path, order, refused):
    """Refuse a later argv command, which could rewrite a pin after its verification."""
    commands = [BUILTIN if kind == "b" else command("p.write_bytes(b'late')") for kind in order]
    root = checkout(tmp_path, *commands, passes=3)
    if refused is None:
        done = invoke(root, "check")
        assert done.returncode == 0, done.stderr
    else:
        for mode in ("check", "write"):
            done = invoke(root, mode)
            assert done.returncode == 2
            assert f"commands[{refused}] sets argv after a built-in command" in done.stderr
        assert not (tmp_path / "out").exists()
    assert (root / GENERATED).read_bytes() == b"old"


@pytest.mark.parametrize("passes", [1, 3])
@pytest.mark.parametrize(
    "rest",
    ["", f"tracked\n{GENERATED}\nadded", "tracked\nadded"],
    ids=["shorter", "longer", "swapped"],
)
def test_a_changed_declaration_refuses_the_artifact(tmp_path, passes, rest):
    """A command that edits the declared path set cannot have its other output packaged."""
    listed = f"{DECLARED}\n{rest}"
    edit = command(
        f"p.write_bytes(b'unchecked')\nPath({DECLARED!r}).write_text({listed!r}, encoding='utf-8')"
    )
    root = checkout(tmp_path, edit, passes=passes, declared=f"{DECLARED}\ntracked\n{GENERATED}")
    done = invoke(root)
    assert done.returncode == 1, done.stderr
    assert f"the paths in {DECLARED} changed during regeneration" in done.stderr
    assert not (tmp_path / "out").exists()


def test_a_reworded_declaration_is_still_packaged(tmp_path):
    """A new comment or order leaves the path set alone, so the artifact is written."""
    listed = f"{GENERATED}\n{DECLARED} # new\n"
    edit = command(f"Path({DECLARED!r}).write_text({listed!r}, encoding='utf-8')")
    root = checkout(tmp_path, edit, declared=f"{DECLARED}\n{GENERATED}")
    done = invoke(root)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out/files" / DECLARED).read_text(encoding="utf-8") == listed


@pytest.mark.parametrize(("kinds", "refused"), [("ab", True), ("aa", False), ("bb", False)])
def test_mixed_commands_need_process_groups(tmp_path, monkeypatch, kinds, refused):
    """Without process groups a survivor of an argv command could rewrite a verified pin."""
    regenerate_action = _load_regenerate()
    started = []
    root = checkout(tmp_path)
    monkeypatch.delattr(regenerate_action.os, "killpg", raising=False)
    monkeypatch.setattr(regenerate_action, "run_command", lambda _root, cmd: started.append(cmd))
    commands = [regenerate_action.Command(["tool"], 1, builtin=kind == "b") for kind in kinds]
    if refused:
        with pytest.raises(RuntimeError, match="need POSIX process groups"):
            regenerate_action.generate(root, commands, 1, {GENERATED})
        assert not started
    else:
        assert regenerate_action.generate(root, commands, 1, {GENERATED}) == {}
        assert started == commands


def test_a_failing_digest_reader_ends_the_run_in_the_first_pass(tmp_path):
    """More passes do not help a command that refuses the old digest before the built-in."""
    reader = command("p.write_bytes(p.read_bytes() + b'.')\nraise SystemExit(5)")
    root = checkout(tmp_path, reader, BUILTIN, passes=8)
    done = invoke(root)
    assert done.returncode == 2 and "exit status 5" in done.stderr
    assert (root / GENERATED).read_bytes() == b"old."


def test_argv_command_does_not_see_tool_digests_token(tmp_path, monkeypatch):
    """Strip TOOL_DIGESTS_TOKEN from consumer argv commands while keeping it for builtins."""
    regenerate_action = _load_regenerate()
    token_value = secrets.token_hex(8)
    monkeypatch.setenv("TOOL_DIGESTS_TOKEN", token_value)
    assert "TOOL_DIGESTS_TOKEN" not in regenerate_action._command_env(builtin=False)
    assert regenerate_action._command_env(builtin=True)["TOOL_DIGESTS_TOKEN"] == token_value
    probe = command("import os\np.write_text(str('TOOL_DIGESTS_TOKEN' in os.environ))")
    root = checkout(tmp_path, probe)
    env = {**isolated_env(), "TOOL_DIGESTS_TOKEN": token_value}
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPT),
            "write",
            "--root",
            str(root),
            "--out",
            str(tmp_path / "out"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out/files" / GENERATED).read_text(encoding="utf-8") == "False"


def test_git_never_sees_the_built_in_token(tmp_path, monkeypatch):
    """Give the two git calls of the action an environment without the token."""
    regenerate_action = _load_regenerate()
    seen: list[dict[str, str]] = []

    def record(argv, **kwargs):
        """Keep the environment and answer like git with nothing to report."""
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 1, b"")

    monkeypatch.setenv("TOOL_DIGESTS_TOKEN", secrets.token_hex(8))
    monkeypatch.setattr(regenerate_action.subprocess, "run", record)
    regenerate_action.git("status", root=tmp_path)
    regenerate_action.check_ignored(tmp_path, {"a.txt"})
    assert len(seen) == 2
    assert all(env and "TOOL_DIGESTS_TOKEN" not in env for env in seen)
