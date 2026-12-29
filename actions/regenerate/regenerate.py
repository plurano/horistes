#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Run consumer generators and package the changed files for the merge train.

Adapted from plurano/amussis tools/regenerate.py (commit c574edf).
Exit 1 refuses changes, exit 2 reports configuration or execution errors.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from contextlib import suppress
from itertools import batched
from pathlib import Path, PureWindowsPath
from typing import NamedTuple

DECLARED = ".github/generated-files"
CONFIG = ".github/regenerate.json"
TOKEN_ENV = "TOOL_DIGESTS_TOKEN"
BUILTINS = {"tool-digests": "tool_digests.py"}
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024  # tools/merge_train.py check_zip_members
TREE_BATCH_SIZE = 256


class RefusedError(Exception):
    """The working tree cannot be represented by an allowed artifact."""


class Command(NamedTuple):
    """A shell-free invocation, its deadline in seconds, and whether it is built in."""

    argv: list[str]
    timeout: int
    builtin: bool = False


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    """Reject duplicate keys before a JSON decoder can shadow an earlier value."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def fields(value: object, name: str, allowed: set[str]) -> dict:
    """Allow only the documented keys at each level."""
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    if extra := value.keys() - allowed:
        raise ValueError(f"{name} has unknown keys {sorted(extra)}")
    return value


def bounded(value: object, name: str, maximum: int) -> int:
    """Require a positive JSON integer, excluding booleans."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return value


def _builtin_argv(value: object, name: str) -> list[str]:
    """Resolve a declared built-in command name to its isolated Python invocation."""
    if not isinstance(value, str) or value not in BUILTINS:
        raise ValueError(f"unknown {name}.builtin {value!r}")
    script = Path(__file__).resolve().parent / BUILTINS[value]
    return [sys.executable, "-I", "-B", str(script)]


def _validate_argv(argv: object, name: str) -> list[str]:
    """Require a non-empty string argument vector with no NUL bytes or empty executable."""
    if not isinstance(argv, list) or not argv:
        raise ValueError(f"{name}.argv must be a non-empty array")
    for pos, arg in enumerate(argv):
        if not isinstance(arg, str) or "\0" in arg or (pos == 0 and not arg):
            raise ValueError(f"invalid {name}.argv[{pos}]")
    return argv


def command(value: object, index: int) -> Command:
    """Read one invocation, identifying the failing command and field."""
    name = f"commands[{index}]"
    item = fields(value, name, {"argv", "builtin", "timeout"})
    has_argv, has_builtin = "argv" in item, "builtin" in item
    if has_argv == has_builtin:
        state = "both argv and builtin" if has_argv else "neither argv nor builtin"
        raise ValueError(f"{name} must set one of argv or builtin, got {state}")
    timeout = bounded(item.get("timeout"), f"{name}.timeout", 3600)
    if has_builtin:
        return Command(_builtin_argv(item["builtin"], name), timeout, builtin=True)
    return Command(_validate_argv(item["argv"], name), timeout)


def check_order(commands: list[Command]) -> None:
    """Keep built-in commands last, so no consumer command rewrites a verified pin."""
    verified = False
    for index, cmd in enumerate(commands):
        if verified and not cmd.builtin:
            raise ValueError(f"commands[{index}] sets argv after a built-in command")
        verified = verified or cmd.builtin


def read_config(path: Path) -> tuple[int, list[Command]]:
    """Validate the entire command list before starting any command."""
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    config = fields(data, "config", {"schema", "passes", "commands"})
    if config.get("schema") != "horistes.regenerate.v1":
        raise ValueError("schema must be horistes.regenerate.v1")
    passes = bounded(config.get("passes", 1), "passes", 8)
    commands = config.get("commands")
    if not isinstance(commands, list) or not 1 <= len(commands) <= 64:
        raise ValueError("commands must be an array of 1 to 64 commands")
    parsed = [command(item, index) for index, item in enumerate(commands)]
    check_order(parsed)
    return passes, parsed


def check_path(root: Path, path: str) -> None:
    """Match the train's path rules and require a canonical relative file name."""
    if (
        ".." in path
        or "\\" in path
        or "\0" in path
        or PureWindowsPath(path).anchor
        or any(part in {"", ".", ".git"} for part in path.split("/"))
    ):
        raise ValueError(f"{DECLARED}: invalid path {path!r}")
    file = root / path
    if file.resolve() != file or (file.exists() and not file.is_file()):
        raise ValueError(f"{DECLARED}: expected a regular file at {path!r}")


def declared_paths(root: Path) -> set[str]:
    """Strip comments like allowlist_paths in the train and refuse duplicates."""
    paths = set()
    for line in (root / DECLARED).read_text(encoding="utf-8").splitlines():
        path = line.partition("#")[0].strip()
        if not path:
            continue
        check_path(root, path)
        if path in paths:
            raise ValueError(f"{DECLARED}: duplicate path {path!r}")
        paths.add(path)
    return paths


def git(*args: str, root: Path) -> bytes:
    """Read Git output without quoting, trimming or translating filenames.

    `root` is keyword-only, so global options keep the first place in every call,
    where the literal-pathspec scan can read them.
    """
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env=_command_env(builtin=False),
        stdout=subprocess.PIPE,
        timeout=60,
        check=True,
    ).stdout


def status(root: Path) -> bytes:
    """List individual new files even in a wholly untracked directory."""
    return git("status", "--porcelain=v1", "-z", "--untracked-files=all", root=root)


def check_ignored(root: Path, allowed: set[str]) -> None:
    """Reject declarations that ignore rules could hide from Git status."""
    if not allowed:
        return
    # A leading ./ keeps a filename starting with : literal for check-ignore.
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin", "-z"],
        cwd=root,
        env=_command_env(builtin=False),
        input="".join(f"./{path}\0" for path in sorted(allowed)).encode(),
        stdout=subprocess.PIPE,
        timeout=60,
        check=False,
    )
    if result.returncode == 1:  # No paths ignored.
        return
    result.check_returncode()
    if result.stdout:
        ignored = result.stdout.decode("utf-8").removesuffix("\0").split("\0")
        raise ValueError(f"{DECLARED}: ignored paths: {ignored}")


def changed_paths(raw: bytes, allowed: set[str]) -> set[str]:
    """Read NUL records. Renames include a second path and delete their source."""
    records = iter(raw.decode("utf-8").split("\0"))
    changed = set()
    for record in records:
        if not record:
            break
        code, path = record[:2], record[3:]
        if path not in allowed:
            raise RefusedError(f"unexpected changed path: {path!r}")
        if "R" in code or "C" in code:
            source = next(records, "")
            if "R" in code:
                raise RefusedError(f"rename deletes {source!r} in favor of {path!r}")
        if "D" in code:
            raise RefusedError(f"generated path was deleted: {path!r}")
        changed.add(path)
    return changed


def check_modes(root: Path, allowed: set[str]) -> None:
    """Reject executable-bit changes both before and after staging."""
    # Disabling rename detection gives one path per raw record. Check both
    # diffs so staging a mode change cannot hide it from the worktree diff.
    for options in ((), ("--cached",)):
        raw = git(
            "-c", "core.filemode=true", "diff", "--raw", "--no-renames", "-z", *options, root=root
        )
        records = iter(raw.decode("utf-8").split("\0"))
        for header in records:
            if not header:
                break
            path = next(records, None)
            modes = header[1:].split()[:2]
            if not path or len(modes) != 2:
                raise ValueError("malformed git diff --raw record")
            if path in allowed and set(modes) == {"100644", "100755"}:
                raise RefusedError(f"generated path changed mode: {path!r}")


def head_executables(root: Path, changed: list[str]) -> set[str]:
    """Bound each Git argument list. New paths default to non-executable."""
    executables = set()
    for batch in batched(changed, TREE_BATCH_SIZE):
        raw = git("--literal-pathspecs", "ls-tree", "-z", "HEAD", "--", *batch, root=root)
        for record in raw.decode("utf-8").split("\0"):
            if not record:
                break
            header, _, path = record.partition("\t")
            if not path:
                raise ValueError("malformed git ls-tree record")
            if header.startswith("100755 "):
                executables.add(path)
    return executables


def snapshot(root: Path, allowed: set[str]) -> dict[str, bytes]:
    """Compare actual bytes across passes, even when the status codes stay fixed."""
    check_modes(root, allowed)
    changed = sorted(changed_paths(status(root), allowed))
    executables = head_executables(root, changed)
    files = {}
    remaining = MAX_ARTIFACT_BYTES
    for path in changed:
        source = root / path
        if source.resolve() != source or not source.is_file():
            raise RefusedError(f"expected a regular file at generated path {path!r}")
        if bool(source.stat().st_mode & 0o111) != (path in executables):
            raise RefusedError(f"generated path changed mode: {path!r}")
        with source.open("rb") as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise RefusedError("generated files exceed the train's artifact size limit")
        files[path] = data
    return files


def stop(process: subprocess.Popen, groups: bool) -> None:
    """Kill the command's process group, or only the command where no group is safe."""
    pid = process.pid
    # Never signal pid 0/1 or this process's own group; the session started for the
    # command makes its pid the group id.
    if (
        not groups
        or not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 1
        or pid == os.getpgrp()
    ):
        # HISS-21: without POSIX process groups only the direct child can be killed.
        process.kill()
        return
    with suppress(ProcessLookupError):  # The last group member may already have exited.
        os.killpg(pid, signal.SIGKILL)


def _command_env(builtin: bool) -> dict[str, str]:
    """Expose TOOL_DIGESTS_TOKEN only to built-in commands."""
    if builtin:
        return dict(os.environ)
    return {key: value for key, value in os.environ.items() if key != TOKEN_ENV}


def run_command(root: Path, cmd: Command) -> None:
    """Run the consumer's validated argv directly, reserving stdout for the summary."""
    groups = hasattr(os, "killpg")
    env = _command_env(cmd.builtin)
    # nosemgrep: dangerous-subprocess-use-audit expires 2027-04-03 category D: consumer argv only
    process = subprocess.Popen(
        # nosemgrep: dangerous-subprocess-use-tainted-env-args expires 2027-04-03 category D: direct
        cmd.argv,
        cwd=root,
        env=env,
        stdout=sys.stderr,
        start_new_session=groups,
    )
    try:
        code = process.wait(timeout=cmd.timeout)
    except subprocess.TimeoutExpired:
        stop(process, groups)
        process.wait(timeout=5)
        raise
    if groups:
        stop(process, groups)
    if code:
        raise subprocess.CalledProcessError(code, cmd.argv)


def check_isolation(commands: list[Command]) -> None:
    """Refuse a mix of command kinds where a finished command can leave a writer behind."""
    if len({cmd.builtin for cmd in commands}) > 1 and not hasattr(os, "killpg"):
        raise RuntimeError(
            "argv and built-in commands need POSIX process groups to run together: "
            "a process left by an argv command could rewrite a verified pin"
        )


def check_declaration(root: Path, allowed: set[str]) -> None:
    """Require the path set that a built-in command read to be the one that is packaged."""
    if declared_paths(root) != allowed:
        raise RefusedError(f"the paths in {DECLARED} changed during regeneration")


def generate(
    root: Path, commands: list[Command], passes: int, allowed: set[str]
) -> dict[str, bytes]:
    """Run whole passes until consecutive trees agree, or run once unconditionally."""
    check_isolation(commands)
    previous = {}
    for _ in range(passes):
        for cmd in commands:
            run_command(root, cmd)
        current = snapshot(root, allowed)
        check_declaration(root, allowed)
        if passes == 1 or current == previous:
            return current
        previous = current
    raise RefusedError(f"regeneration did not settle within {passes} passes")


def check_output(out: Path) -> None:
    """Keep earlier uploads and generator-created files out of the artifact."""
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"output directory is not empty: {out}")


def artifact_limit(files: dict[str, bytes]) -> int:
    """Reserve enough of the download cap for a streaming ZIP of incompressible data."""
    # End record + fixed margin + 5 bytes per started 16 KiB DEFLATE block.
    # Each entry adds local and central headers, a data descriptor, two UTF-8
    # names and one extra block allowance for rounding each stream separately.
    reserve = 22 + 1024 + 5 * ((MAX_ARTIFACT_BYTES + 16383) // 16384)
    names = len(b"manifest.json") + sum(len(b"files/") + len(path.encode()) for path in files)
    reserve += (len(files) + 1) * (30 + 46 + 16 + 5) + 2 * names
    return MAX_ARTIFACT_BYTES - reserve


def write_artifact(out: Path, head: str, files: dict[str, bytes]) -> None:
    """Write only the train's manifest and the exact bytes used for each digest."""
    records = [
        {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for path, data in files.items()
    ]
    manifest = {"schema": "horistes.generated-files.v1", "head": head, "files": records}
    encoded = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    if len(encoded) + sum(map(len, files.values())) > artifact_limit(files):
        raise RefusedError("manifest and files exceed the train's artifact size limit")
    out.mkdir(parents=True, exist_ok=True)
    for path, data in files.items():
        dest = out / "files" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    (out / "manifest.json").write_bytes(encoded)


def checkout_head(root: Path, expect_head: str | None) -> str:
    """Verify the checkout matches the commit used to name the artifact."""
    if git("rev-parse", "--show-prefix", root=root).rstrip(b"\n"):
        raise ValueError(f"--root must be the repository root: {root}")
    head = git("rev-parse", "HEAD", root=root).decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError(f"invalid git HEAD: {head!r}")
    if expect_head is not None:
        if not re.fullmatch("[0-9a-fA-F]{40}", expect_head):
            raise ValueError(f"invalid --expect-head: {expect_head!r} (expected 40 hex digits)")
        if head != expect_head.lower():
            raise ValueError(f"checkout HEAD {head} differs from --expect-head {expect_head}")
    return head


def write(
    root: Path,
    out: Path,
    commands: list[Command],
    passes: int,
    allowed: set[str],
    expect_head: str | None = None,
) -> str:
    """Require a clean checkout and a fresh destination before running generators."""
    head = checkout_head(root, expect_head)
    check_ignored(root, allowed)
    if status(root):
        raise ValueError("working tree is dirty before regeneration")
    check_output(out)
    files = generate(root, commands, passes, allowed)
    check_ignored(root, allowed)
    check_output(out)
    if git("rev-parse", "HEAD", root=root).decode("ascii").strip() != head:
        raise RefusedError("HEAD changed during regeneration")
    if not files:
        return "nothing to regenerate"
    write_artifact(out, head, files)
    return f"{head}: {', '.join(files)}"


def main() -> int:
    """Check inputs or produce a train artifact from the current checkout."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    subcommands = parser.add_subparsers(dest="command", required=True)
    for name in ("write", "check"):
        sub = subcommands.add_parser(name, allow_abbrev=False)
        sub.add_argument("--root", type=Path, default=Path.cwd())
        sub.add_argument("--config", type=Path, default=Path(CONFIG))
        if name == "write":
            sub.add_argument("--out", type=Path, required=True)
            sub.add_argument("--expect-head", metavar="SHA", help="Require this checkout commit")
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        passes, commands = read_config(root / args.config)
        allowed = declared_paths(root)
        if args.command == "write":
            summary = write(root, args.out, commands, passes, allowed, args.expect_head)
            sys.stdout.write(summary + "\n")
        else:
            check_ignored(root, allowed)
        return 0
    except RefusedError as error:
        sys.stderr.write(f"refused: {error}\n")
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.stderr.write(f"regenerate: {error}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
