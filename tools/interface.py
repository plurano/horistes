# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Interface lock of the reusable workflows and composite actions.

    interface.py snapshot [--root DIR]
    interface.py check [--root DIR] [--base-ref REF]

The lock (interface.lock.json) records what a caller depends on: inputs,
secrets, outputs, the names of the jobs (the forge reports a check under
them) and the scopes a workflow asks to write. `check` fails when the lock
does not describe the tree. With --base-ref, it compares the tree with the
lock at the merge base of HEAD and REF, or at the tip of REF if there are
multiple merge bases. A break requires a higher `interface_major`. While
`interface_major` is 0 the interface is not finished, and a higher
`interface_minor` declares the break instead (decision record 0026).

Exit codes: 0 pass, 1 the lock is out of date or a break is undeclared,
3 input error (unreadable file, unknown base ref, no merge base).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ciwf

LOCK = "interface.lock.json"
# The forge sends the null commit as the state before a push that creates the
# branch, as on the first push to a new repository; SHA-1 and SHA-256 forms.
NULL_IDS = frozenset({"0" * 40, "0" * 64})


def _inputs(block: object) -> dict:
    out = {}
    for name, spec in (block or {}).items():
        spec = spec or {}
        out[str(name)] = {
            "type": str(spec.get("type", "string")),
            "required": bool(spec.get("required", False)),
            "default": spec.get("default"),
        }
    return out


def describe(root: Path) -> dict:
    workflows, actions = {}, {}
    for path, kind, doc in ciwf.files(root):
        if kind == "action":
            actions[path] = {
                "inputs": {
                    n: {k: v for k, v in s.items() if k != "type"}
                    for n, s in _inputs(doc.get("inputs")).items()
                },
                "outputs": sorted(str(n) for n in (doc.get("outputs") or {})),
            }
            continue
        events = ciwf.triggers(doc)
        if "workflow_call" not in events:
            continue
        call = events["workflow_call"]
        jobs = doc.get("jobs") or {}
        scopes = set()
        for job in jobs.values():
            block = (
                job.get("permissions", doc.get("permissions")) if isinstance(job, dict) else None
            )
            scopes.update(ciwf.write_scopes(block))
        workflows[path] = {
            "inputs": _inputs(call.get("inputs")),
            ciwf.CREDENTIAL_NAMES_KEY: {
                str(n): {"required": bool((s or {}).get("required", False))}
                for n, s in (call.get(ciwf.CREDENTIAL_NAMES_KEY) or {}).items()
            },
            "outputs": sorted(str(n) for n in (call.get("outputs") or {})),
            "jobs": {
                str(i): str(j.get("name", i)) if isinstance(j, dict) else str(i)
                for i, j in jobs.items()
            },
            "write_scopes": sorted(scopes),
        }
    return {"workflows": workflows, "actions": actions}


def breaks(old: dict, new: dict) -> list[str]:
    """Changes from old to new that a caller pinned to old cannot absorb."""
    found = []
    for group in ("workflows", "actions"):
        for path, was in old.get(group, {}).items():
            now = new.get(group, {}).get(path)
            if now is None:
                found.append(f"{path}: removed")
                continue
            for name, spec in was.get("inputs", {}).items():
                cur = now["inputs"].get(name)
                if cur is None:
                    found.append(f"{path}: input {name} removed")
                elif cur.get("type") != spec.get("type"):
                    found.append(
                        f"{path}: input {name} changed type {spec.get('type')} -> {cur.get('type')}"
                    )
                elif cur["required"] and not spec["required"]:
                    found.append(f"{path}: input {name} became required")
            for name, spec in now["inputs"].items():
                if name not in was.get("inputs", {}) and spec["required"]:
                    found.append(f"{path}: new required input {name}")
            for name in was.get("outputs", []):
                if name not in now["outputs"]:
                    found.append(f"{path}: output {name} removed")
            if group == "actions":
                continue
            for name, spec in was.get(ciwf.CREDENTIAL_NAMES_KEY, {}).items():
                cur = now[ciwf.CREDENTIAL_NAMES_KEY].get(name)
                if cur is None:
                    found.append(f"{path}: secret {name} removed")
                elif cur["required"] and not spec["required"]:
                    found.append(f"{path}: secret {name} became required")
            for name, spec in now[ciwf.CREDENTIAL_NAMES_KEY].items():
                if name not in was.get(ciwf.CREDENTIAL_NAMES_KEY, {}) and spec["required"]:
                    found.append(f"{path}: new required secret {name}")
            for job, name in was.get("jobs", {}).items():
                cur = now["jobs"].get(job)
                if cur is None:
                    found.append(f"{path}: job {job} removed (check {name!r} disappears)")
                elif cur != name:
                    found.append(f"{path}: check name of job {job} changed {name!r} -> {cur!r}")
            for scope in now["write_scopes"]:
                if scope not in was.get("write_scopes", []):
                    found.append(f"{path}: new write scope {scope}")
    return found


def _read_lock(root: Path) -> dict:
    path = root / LOCK
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise ciwf.ReadError(f"{path}: {err}") from err
    if not isinstance(lock, dict) or not isinstance(lock.get("interface_major"), int):
        raise ciwf.ReadError(f"{path}: no integer interface_major")
    if not isinstance(lock.get("interface_minor", 0), int):
        raise ciwf.ReadError(f"{path}: interface_minor is not an integer")
    return lock


def declared(base: dict, lock: dict) -> bool:
    """Whether the lock raises the version a break needs against the base.

    A higher major declares a break. While both majors are 0 the interface is
    unfinished, and a higher minor declares it.
    """
    major, was = lock["interface_major"], base.get("interface_major", -1)
    if major > was:
        return True
    return major == was == 0 and lock.get("interface_minor", 0) > base.get("interface_minor", 0)


def _git(*args: str, root: Path, error: str) -> str:
    """Keep failed Git reads distinct from successful reads with empty output."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired) as err:
        raise ciwf.ReadError(f"{error}: {err}") from err
    if done.returncode != 0:
        detail = done.stderr.strip() or f"git {args[0]} exited with {done.returncode}"
        raise ciwf.ReadError(f"{error}: {detail}")
    return done.stdout.strip()


def _comparison(root: Path, ref: str) -> tuple[str, str]:
    """Resolve the ref once and return the comparison commit and its verdict label."""
    tip = _git(
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{ref}^{{commit}}",
        root=root,
        error=f"base ref {ref} is not a commit here",
    )
    error = f"cannot find a merge base for HEAD and {ref}"
    bases = _git("merge-base", "--all", "HEAD", tip, root=root, error=error).splitlines()
    if not bases:
        raise ciwf.ReadError(error)
    if len(bases) > 1:
        ciwf.say(f"HEAD and {ref} have multiple merge bases. Using the tip of {ref} to be strict.")
        return tip, ref
    base = bases[0]
    return base, ref if base == tip else f"{ref} (merge base {base[:12]})"


def _base_lock(root: Path, ref: str) -> tuple[dict, str]:
    """Read the selected lock or count every entry as new when it is absent."""
    empty = {"interface_major": -1, "workflows": {}, "actions": {}}

    if ref in NULL_IDS:
        ciwf.say(
            f"base {ref} is the null commit (a push that creates the branch):"
            " every entry counts as new"
        )
        return empty, ref
    commit, label = _comparison(root, ref)
    error = f"cannot read {LOCK} for HEAD against {label}"
    blob = _git(
        "--literal-pathspecs",
        "ls-tree",
        "--object-only",
        commit,
        "--",
        LOCK,
        root=root,
        error=error,
    )
    if not blob:
        ciwf.say(f"base {label} holds no {LOCK}: every entry counts as new")
        return empty, label
    shown = _git("cat-file", "blob", blob, root=root, error=error)
    try:
        return json.loads(shown), label
    except ValueError as err:
        raise ciwf.ReadError(f"{LOCK} at {label}: {err}") from err


def main() -> int:
    """Snapshot the working tree or check it against the requested base."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("snapshot", "check"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--base-ref")
    args = parser.parse_args()
    try:
        current = describe(args.root)
        if args.command == "snapshot":
            old = _read_lock(args.root) if (args.root / LOCK).exists() else {}
            version = {
                "interface_major": old.get("interface_major", 0),
                "interface_minor": old.get("interface_minor", 0),
            }
            text = json.dumps({**version, **current}, indent=2, sort_keys=True) + "\n"
            (args.root / LOCK).write_text(text, encoding="utf-8")
            ciwf.say(
                f"wrote {LOCK}: {len(current['workflows'])} reusable workflows, "
                f"{len(current['actions'])} actions"
            )
            return 0
        lock = _read_lock(args.root)
        base, label = _base_lock(args.root, args.base_ref) if args.base_ref else (None, "")
    except ciwf.ReadError as err:
        ciwf.complain(f"ERROR: {err}")
        return 3
    return _check(current, lock, base, label)


def _check(current: dict, lock: dict, base: dict | None, label: str) -> int:
    """Report lock drift before checking whether the version declares all breaks."""
    counts = f"{len(current['workflows'])} reusable workflows, {len(current['actions'])} actions"
    if {k: lock.get(k) for k in ("workflows", "actions")} != current:
        comparison = f" against {label}" if label else ""
        ciwf.complain(
            f"FAIL: {LOCK} does not describe the tree ({counts}){comparison}; "
            "run `make interface-snapshot` and review the diff"
        )
        return 1
    if base is None:
        ciwf.say(
            f"PASS: {LOCK} describes the tree ({counts}); no base ref given, breaks not checked"
        )
        return 0
    broken = breaks(base, lock)
    version = f"{lock['interface_major']}.{lock.get('interface_minor', 0)}"
    if broken and not declared(base, lock):
        for line in broken:
            ciwf.complain(f"BREAK: {line}")
        raise_what = "interface_minor" if lock["interface_major"] == 0 else "interface_major"
        ciwf.complain(
            f"FAIL: {len(broken)} break(s) against {label} "
            f"with the interface still at {version}; raise {raise_what}"
        )
        return 1
    ciwf.say(
        f"PASS: {LOCK} describes the tree ({counts}); {len(broken)} break(s) "
        f"against {label}, interface {version}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
