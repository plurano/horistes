# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise regeneration in isolated Git repositories and replay the train reader."""

import importlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import ciwf
import pytest
from conftest import ROOT, assert_action_pin

ACTION = ROOT / "actions/regenerate"
SCRIPT = ACTION / "regenerate.py"
CONFIG = ".github/regenerate.json"
DECLARED = ".github/generated-files"
GENERATED = "output with spaces.txt"
SCHEMA = "horistes.regenerate.v1"
UPDATE = "p.write_bytes(b'changed\\x00\\xff')"


def command(code: str = UPDATE, timeout: int = 10) -> dict:
    """Supply the same generated path to each small fixture program."""
    program = f"from pathlib import Path\np = Path({GENERATED!r})\n{code}"
    return {"argv": [sys.executable, "-B", "-c", program], "timeout": timeout}


def isolated_env() -> dict[str, str]:
    """Keep host Git settings and the surrounding worktree out of the fixture."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(root: Path, *args: str) -> str:
    """Operate only on the fixture, using an identity local to this invocation."""
    identity = ["-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid"]
    return subprocess.run(
        ["git", *identity, *args],
        cwd=root,
        env=isolated_env(),
        check=True,
        text=True,
        capture_output=True,
        timeout=15,
    ).stdout.strip()


def checkout(
    base: Path,
    *commands: dict,
    passes: int = 1,
    declared: str = GENERATED,
    config: str = CONFIG,
) -> Path:
    """Commit a clean starting point with its command list and declaration."""
    root = base / "checkout"
    (root / ".github").mkdir(parents=True)
    (root / DECLARED).write_text(f"# generated\n\n{declared} # keep\n", encoding="utf-8")
    (root / GENERATED).write_bytes(b"old")
    (root / "tracked").write_bytes(b"old")
    data = {"schema": SCHEMA, "commands": commands or [command()]}
    if passes != 1:
        data["passes"] = passes
    (root / config).write_text(json.dumps(data), encoding="utf-8")
    git(root, "init", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-m", "fixture")
    return root


def invoke(root: Path, mode: str = "write", *extra: str) -> subprocess.CompletedProcess[str]:
    """Invoke the CLI outside the checkout to exercise --root and command cwd."""
    args = [sys.executable, "-B", str(SCRIPT), mode, "--root", str(root), *extra]
    if mode == "write":
        args.extend(["--out", str(root.parent / "out")])
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-04-03 category D: fixed test script
    return subprocess.run(
        # nosemgrep: dangerous-subprocess-use-tainted-env-args expires 2027-04-03 category D: fixed
        args,
        cwd=root.parent,
        env=isolated_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def train_reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Supply the rules module the workflow writes before importing the offline reader."""
    workflow = ciwf.load(ROOT / ".github/workflows/merge-train.yml")
    steps = workflow["jobs"]["train"]["steps"]
    (step,) = [step for step in steps if step.get("name") == "Write the train rules module"]
    lines = step["run"].splitlines()
    assert lines[0] == """cat > "$RUNNER_TEMP/train_rules.py" <<'PY'""" and lines[-1] == "PY"
    (tmp_path / "train_rules.py").write_text("\n".join(lines[1:-1]), encoding="utf-8")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module("merge_train")


def test_round_trip_through_train(tmp_path, monkeypatch):
    """Zip the whole directory, including hidden paths, and validate real binary bytes."""
    hidden = ".cache/new"
    create = command("Path('.cache').mkdir()\nPath('.cache/new').write_bytes(b'')")
    root = checkout(tmp_path, command(), create, declared=f"{GENERATED}\n{hidden}")
    head = git(root, "rev-parse", "HEAD")
    done = invoke(root)
    assert done.returncode == 0, done.stderr
    out = tmp_path / "out"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for path in out.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(out))
    train = train_reader(tmp_path, monkeypatch)
    manifest, files = train.validate_artifact(
        {"GITHUB_REPOSITORY": "example/project"},
        {"number": 1, "headRefOid": head},
        data.getvalue(),
        {GENERATED, hidden},
    )
    assert files == {GENERATED: b"changed\x00\xff", hidden: b""}
    assert [entry["path"] for entry in manifest["files"]] == sorted(files)
    assert set(manifest) == {"head", "schema", "files"}


def test_nothing_changed(tmp_path):
    """A no-op must leave no artifact directory."""
    done = invoke(checkout(tmp_path, command("pass")))
    assert done.returncode == 0 and done.stdout == "nothing to regenerate\n"
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX executable bits")
@pytest.mark.parametrize("stage", [False, True], ids=["worktree", "staged"])
def test_refuse_mode_change(tmp_path, stage):
    """Identical bytes cannot carry an executable-bit change through the train."""
    commands = [command("p.chmod(0o755)")]
    if stage:
        commands.append({"argv": ["git", "add", GENERATED], "timeout": 10})
    done = invoke(checkout(tmp_path, *commands))
    assert done.returncode == 1 and "mode" in done.stderr and GENERATED in done.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX executable bits")
@pytest.mark.parametrize("stage", [False, True], ids=["untracked", "staged"])
def test_refuse_new_executable(tmp_path, stage):
    """The train cannot create an executable even if the generator stages it."""
    commands = [command("new = Path('new')\nnew.write_bytes(b'new')\nnew.chmod(0o755)")]
    if stage:
        commands.append({"argv": ["git", "add", "new"], "timeout": 10})
    done = invoke(checkout(tmp_path, *commands, declared="new"))
    assert done.returncode == 1 and "mode" in done.stderr and "new" in done.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX executable bits")
def test_preserve_executable_and_add_regular_file(tmp_path):
    """Compare each path literally with HEAD, including a new non-executable."""
    new = ":(glob)other"
    create = command(f"Path({new!r}).write_bytes(b'new')")
    root = checkout(tmp_path, command(), create, declared=f"{GENERATED}\n{new}")
    (root / GENERATED).chmod(0o755)
    git(root, "add", GENERATED)
    git(root, "commit", "-m", "executable output")
    done = invoke(root)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out/files" / GENERATED).read_bytes() == b"changed\x00\xff"
    assert (tmp_path / "out/files" / new).read_bytes() == b"new"


@pytest.mark.parametrize(
    "raw",
    [b":100644 100755 abcdef0 abcdef0 M", b":100644 100755 abcdef0 abcdef0 M\0", b":100644\0x\0"],
    ids=["missing-path", "empty-path", "missing-mode"],
)
def test_truncated_mode_diff(regenerate_action, monkeypatch, tmp_path, raw):
    """A missing path or mode is a Git output error, even with a trailing NUL."""
    monkeypatch.setattr(regenerate_action, "git", lambda *_: raw)
    with pytest.raises(ValueError, match="git diff"):
        regenerate_action.check_modes(tmp_path, {GENERATED})


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX executable bits")
def test_executable_batches(regenerate_action, monkeypatch, tmp_path):
    """Read every batch and refuse a new executable in the final partial batch."""
    paths = ["a", "b", "c", "d", "new"]
    root = checkout(tmp_path, declared="\n".join(paths))
    for path in paths[:-1]:
        (root / path).touch()
    for path in ("a", "d"):
        (root / path).chmod(0o755)
    git(root, "add", ".")
    git(root, "commit", "-m", "executable in each full batch")
    for path in paths:
        (root / path).write_bytes(b"changed")
    git(root, "add", "-u")
    (root / "new").chmod(0o755)
    batches = []

    def record_git(cwd, *args):
        """Record path arguments while keeping Git inside the isolated fixture."""
        if "ls-tree" in args:
            assert args[:5] == ("--literal-pathspecs", "ls-tree", "-z", "HEAD", "--")
            batches.append(args[5:])
        return git(cwd, *args).encode()

    monkeypatch.setattr(regenerate_action, "TREE_BATCH_SIZE", 2)
    monkeypatch.setattr(regenerate_action, "git", record_git)
    with pytest.raises(regenerate_action.RefusedError, match="changed mode: 'new'"):
        regenerate_action.snapshot(root, set(paths))
    assert batches == [("a", "b"), ("c", "d"), ("new",)]


def test_truncated_mode_tree(regenerate_action, monkeypatch, tmp_path):
    """A malformed HEAD entry must not make an executable look like a new path."""
    (tmp_path / GENERATED).write_bytes(b"changed")
    raw = b"100755 blob abcdef0\0"
    monkeypatch.setattr(regenerate_action, "status", lambda _: f" M {GENERATED}\0".encode())
    monkeypatch.setattr(regenerate_action, "git", lambda *args: raw if "ls-tree" in args else b"")
    with pytest.raises(ValueError, match="git ls-tree"):
        regenerate_action.snapshot(tmp_path, {GENERATED})


@pytest.mark.parametrize("delta", [-1, 0, 1], ids=["under", "exact", "over"])
def test_zip_budget(tmp_path, delta):
    """Exercise the raw boundary with incompressible input and a real deflated ZIP."""
    cap = 16 * 1024 * 1024
    names = ["manifest.json", f"files/{GENERATED}"]
    reserve = 22 + 1024 + 5 * (cap // 16384)
    reserve += sum(30 + 46 + 16 + 2 * len(name.encode()) + 5 for name in names)
    # All near-limit lengths have eight digits. Hash and commit lengths are fixed.
    record = {"path": GENERATED, "bytes": cap, "sha256": "0" * 64}
    manifest = {"schema": "horistes.generated-files.v1", "head": "0" * 40, "files": [record]}
    size = cap - reserve - len(json.dumps(manifest, indent=2).encode()) - 1 + delta
    # Release both copies immediately, even when pytest retains earlier runs.
    with tempfile.TemporaryDirectory(dir=tmp_path) as work:
        root = checkout(Path(work), command(f"import os\np.write_bytes(os.urandom({size}))"))
        done = invoke(root)
        out = Path(work) / "out"
        if delta > 0:
            assert done.returncode == 1 and "size limit" in done.stderr
            assert not out.exists()
            return
        assert done.returncode == 0, done.stderr
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for name in names:
                archive.write(out / name, name)
    assert size <= data.tell() <= cap


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("Path('tracked').write_bytes(b'bad')", "tracked"),
        ("Path('extra').touch()", "extra"),
        ("p.unlink()", "deleted"),
        ("p.unlink()\np.symlink_to('tracked')", "regular file"),
        ("p.write_bytes(bytes(16 * 1024 * 1024))", "size limit"),
        ("p.write_bytes(bytes(16 * 1024 * 1024 + 1))", "size limit"),
    ],
    ids=["undeclared", "untracked", "deleted", "symlink", "manifest-overflow", "file-overflow"],
)
def test_refuse_changes(tmp_path, code, reason):
    """An unexpected change prevents publishing even valid changes beside it."""
    done = invoke(checkout(tmp_path, command(), command(code)))
    assert done.returncode == 1, done.stderr
    assert reason in done.stderr
    assert not (tmp_path / "out").exists()


def test_rename_between_declared_paths(tmp_path):
    """A staged rename deletes its source even if the destination is allowed."""
    move = {"argv": ["git", "mv", GENERATED, "new"], "timeout": 10}
    done = invoke(checkout(tmp_path, move, declared=f"{GENERATED}\nnew"))
    assert done.returncode == 1 and GENERATED in done.stderr
    assert not (tmp_path / "out").exists()


def test_dirty_before(tmp_path):
    """Do not start a generator on a dirty tree."""
    root = checkout(tmp_path)
    (root / "extra").touch()
    done = invoke(root)
    assert done.returncode == 2 and "dirty" in done.stderr
    assert (root / GENERATED).read_bytes() == b"old"


def set_ignore_rules(root: Path, rules: str) -> None:
    """Keep the fixture clean while changing which paths Git ignores."""
    (root / ".gitignore").write_text(rules, encoding="utf-8")
    git(root, "add", ".gitignore")
    git(root, "commit", "-m", "set ignore rules")


@pytest.mark.parametrize("mode", ["write", "check"])
def test_ignored_declared_paths(tmp_path, mode):
    """Report both tracked and new ignored paths before the generator runs."""
    new = "new output.txt"
    root = checkout(tmp_path, command(f"Path({new!r}).touch()"), declared=f"{GENERATED}\n{new}")
    set_ignore_rules(root, "*.txt\n")
    done = invoke(root, mode)
    assert done.returncode == 2, done.stderr
    assert "ignored" in done.stderr and GENERATED in done.stderr and new in done.stderr
    assert not (root / new).exists()


def test_generator_hides_output(tmp_path):
    """A new exclusion can hide an untracked file from the final status."""
    hide = command(
        "Path('.git/info/exclude').write_text('hidden.txt\\n')\n"
        "Path('hidden.txt').write_bytes(b'changed')"
    )
    done = invoke(checkout(tmp_path, hide, declared="hidden.txt"))
    assert done.returncode == 2 and "ignored" in done.stderr and "hidden.txt" in done.stderr
    assert not (tmp_path / "out").exists()


def test_unignored_declared_path(tmp_path):
    """A negated ignore rule leaves the declared output eligible for upload."""
    root = checkout(tmp_path, declared=f"{GENERATED}\n:(glob)other")
    set_ignore_rules(root, f"*.txt\n!{GENERATED}\n")
    done = invoke(root)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out/files" / GENERATED).read_bytes() == b"changed\x00\xff"


def test_expected_head_matches(tmp_path):
    """Accept the full commit ID and record the checkout's SHA in the manifest."""
    root = checkout(tmp_path)
    head = git(root, "rev-parse", "HEAD")
    done = invoke(root, "write", "--expect-head", head.upper())
    assert done.returncode == 0, done.stderr
    assert json.loads((tmp_path / "out/manifest.json").read_bytes())["head"] == head


@pytest.mark.parametrize("sha", ["", "a" * 39, "a" * 41, "g" * 40])
def test_malformed_expected_head(tmp_path, sha):
    """Reject malformed input separately from a well-formed but mismatched commit."""
    root = checkout(tmp_path)
    done = invoke(root, "write", "--expect-head", sha)
    assert done.returncode == 2 and "invalid --expect-head" in done.stderr
    assert (root / GENERATED).read_bytes() == b"old"


def test_stale_output(tmp_path):
    """A previous artifact cannot masquerade as fresh output."""
    root = checkout(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "manifest.json").touch()
    done = invoke(root)
    assert done.returncode == 2 and "not empty" in done.stderr
    assert (root / GENERATED).read_bytes() == b"old"


def test_generator_cannot_supply_manifest(tmp_path):
    """Even on a clean final tree, reject a manifest written by a command."""
    plant = command("Path('../out').mkdir()\nPath('../out/manifest.json').touch()")
    done = invoke(checkout(tmp_path, plant))
    assert done.returncode == 2 and "not empty" in done.stderr


def test_head_change(tmp_path):
    """A generator cannot hide undeclared changes by committing them."""
    commit = {
        "argv": [
            "git",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-am",
            "unexpected",
        ],
        "timeout": 10,
    }
    done = invoke(checkout(tmp_path, command(), commit))
    assert done.returncode == 1 and "HEAD changed" in done.stderr
    assert not (tmp_path / "out").exists()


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


def test_action_contract():
    """Check the input bindings, output references and conditional upload pin."""
    action = ciwf.load(ACTION / "action.yml")
    assert {key: spec["default"] for key, spec in action["inputs"].items()} == {
        "config": CONFIG,
        "out": "${{ runner.temp }}/regenerated",
        "upload": "true",
        "retention-days": "7",
    }
    assert {key: spec["value"] for key, spec in action["outputs"].items()} == {
        "regenerated": "${{ steps.generate.outputs.regenerated }}",
        "manifest": "${{ steps.generate.outputs.manifest }}",
    }
    assert action["runs"]["using"] == "composite"
    step, upload = action["runs"]["steps"]
    assert step["id"] == "generate" and step["shell"] == "bash"
    assert step["env"] == {"CONFIG": "${{ inputs.config }}", "OUT": "${{ inputs.out }}"}
    assert "${{" not in step["run"]
    assert upload["if"] == "inputs.upload == 'true' && steps.generate.outputs.regenerated == 'true'"
    assert_action_pin(upload["uses"], "actions/upload-artifact")
    assert upload["uses"] == "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
    assert upload["with"] == {
        "name": "regenerated-${{ github.sha }}",
        "path": "${{ inputs.out }}",
        "if-no-files-found": "error",
        "include-hidden-files": "true",
        "retention-days": "${{ inputs.retention-days }}",
    }


def run_step(root: Path, out: Path, sha: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the composite shell script with fixture paths for runner files."""
    tmp_path = root.parent
    (tmp_path / "python3").symlink_to(sys.executable)
    step = ciwf.load(ACTION / "action.yml")["runs"]["steps"][0]
    env = {
        **isolated_env(),
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "GITHUB_ACTION_PATH": str(ACTION),
        "GITHUB_SHA": git(root, "rev-parse", "HEAD") if sha is None else sha,
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "CONFIG": "my config.json",
        "OUT": str(out),
    }
    return subprocess.run(
        ["bash", "-ec", step["run"]],
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )


def test_expected_head_mismatch(tmp_path):
    """The composite step must reject another checkout before the first command."""
    root = checkout(tmp_path, command("Path('../marker').touch()"), config="my config.json")
    done = run_step(root, tmp_path / "out", sha="0" * 40)
    assert not (tmp_path / "marker").exists()
    assert done.returncode == 2 and "HEAD" in done.stderr and "0" * 40 in done.stderr
    assert not (tmp_path / "outputs").exists()


@pytest.mark.parametrize("name", ["out*", "out\nother"])
def test_single_upload_directory(tmp_path, name):
    """A wildcard or additional line must not select other files for upload."""
    root = checkout(tmp_path, config="my config.json")
    done = run_step(root, tmp_path / name)
    assert done.returncode == 2 and "directory" in done.stderr
    assert not (tmp_path / "outputs").exists()


@pytest.mark.parametrize("changed", [True, False])
def test_action_outputs(tmp_path, changed):
    """Run the actual shell step for both output states with spaces in the paths."""
    root = checkout(tmp_path, command() if changed else command("pass"), config="my config.json")
    out = tmp_path / "out dir"
    done = run_step(root, out)
    assert done.returncode == 0, done.stderr
    manifest = str(out / "manifest.json") if changed else ""
    assert (tmp_path / "outputs").read_text().splitlines() == [
        f"regenerated={str(changed).lower()}",
        f"manifest={manifest}",
    ]
    summary = (
        f"{git(root, 'rev-parse', 'HEAD')}: {GENERATED}" if changed else "nothing to regenerate"
    )
    assert (tmp_path / "summary").read_text() == summary + "\n"


class FakeProcess:
    """A process stand-in that records kill() instead of signalling anything."""

    def __init__(self, pid):
        self.pid = pid
        self.killed = False

    def kill(self):
        self.killed = True


@pytest.fixture
def regenerate_action():
    """Load a fresh action module so each test can isolate its process APIs."""
    spec = importlib.util.spec_from_file_location("regenerate_action", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stop_without_process_groups(regenerate_action):
    """Without group support, stop must kill the child without consulting POSIX APIs."""
    regenerate_action.os = object()
    regenerate_action.signal = object()
    process = FakeProcess(424242)
    regenerate_action.stop(process, groups=False)
    assert process.killed


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="requires POSIX process groups")
@pytest.mark.parametrize(
    ("pid", "group_kill"),
    [("own", False), (1, False), (0, False), (True, False), ("12345", False), (424242, True)],
)
def test_stop_guards_group_kill(regenerate_action, monkeypatch, pid, group_kill):
    """The group kill never reaches pid 0/1, a non-int pid or this process's own group."""
    module = regenerate_action
    signalled = []
    monkeypatch.setattr(module.os, "killpg", lambda target, sig: signalled.append((target, sig)))
    monkeypatch.setattr(module.os, "getpgrp", lambda: 777)
    process = FakeProcess(777 if pid == "own" else pid)
    module.stop(process, groups=True)
    if group_kill:
        assert signalled == [(424242, module.signal.SIGKILL)] and not process.killed
    else:
        assert signalled == [] and process.killed
