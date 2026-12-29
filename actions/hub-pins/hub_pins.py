#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check a consumer's Renovate hub presets and new Go pins above a shared release.

Exit 0 for a pass, 1 for a finding, 3 when the comparison could not run.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lock-cutoff"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import hub_presets
import lock_cutoff

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "github>plurano/horistes//hub/"
MAX_OUTPUT = 16 * 1024 * 1024
MAX_EDGES = 250_000
MAX_PAGES = 10
OSV_TIMEOUT = 15
MAX_PAGE_BYTES = 1024 * 1024
MAX_ENTRIES = 16_384
HISTORY = "use a full base commit id and check out with enough history (fetch-depth: 0)"
NODE = re.compile(r"([^@\s]+)@([^@\s]+)")


class CheckError(Exception):
    """The consumer, tool or OSV did not supply the data needed for a verdict."""


@dataclass
class Module:
    """Requirements, direct requirements and replacements in one go.mod."""

    requires: dict[str, str] = field(default_factory=dict)
    direct: dict[str, str] = field(default_factory=dict)
    replacements: dict[tuple[str, str], str] = field(default_factory=dict)


def read_pipe(process: subprocess.Popen, stream) -> bytes:
    """Stop the command at the output limit, even if it is still writing."""
    data = stream.read(MAX_OUTPUT + 1)
    if len(data) > MAX_OUTPUT:
        process.kill()
        raise CheckError(f"{process.args[0]}: output exceeds {MAX_OUTPUT} bytes")
    return data


def run(root: Path, *args: str) -> str:
    """Drain both pipes concurrently under one process deadline."""
    env = {**os.environ, "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": "-mod=readonly"}
    label = " ".join(args[:3])
    try:
        with (
            subprocess.Popen(
                list(args),
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as process,
            ThreadPoolExecutor(max_workers=2) as readers,
        ):
            out = readers.submit(read_pipe, process, process.stdout)
            err = readers.submit(read_pipe, process, process.stderr)
            try:
                status = process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            stdout, stderr = out.result(timeout=5), err.result(timeout=5)
            if status:
                tail = (stderr or stdout)[-4096:].decode("utf-8", "replace").splitlines()[-5:]
                raise CheckError(f"{label} failed ({status}): {' | '.join(tail)}")
            return stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise CheckError(f"{label}: {exc}") from exc


def entries(doc: dict, key: str) -> list:
    """Accept Go's null slice or a bounded array."""
    items = doc.get(key)
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > MAX_ENTRIES:
        raise CheckError(f"go mod edit: invalid {key}")
    return items


def coordinate(item: dict) -> tuple[str, str]:
    """Read a Go module path and its optional replacement version."""
    path, version = item["Path"], item.get("Version", "")
    if not isinstance(path, str) or not path or not isinstance(version, str):
        raise CheckError("go mod edit: invalid module path or version")
    return path, version


def read_module(path: Path) -> Module:
    """Ask Go to read either the checkout or a temporary copy of the base file."""
    raw = run(path.parent, "go", "mod", "edit", "-json", str(path))
    doc = lock_cutoff.parse_json_object("go mod edit", raw)
    module = Module()
    for item in entries(doc, "Require"):
        name, version = coordinate(item)
        if not version or not isinstance(item.get("Indirect", False), bool):
            raise CheckError(f"go mod edit: invalid requirement for {name}")
        module.requires[name] = version
        if not item.get("Indirect"):
            module.direct[name] = version
    for item in entries(doc, "Replace"):
        name, version = coordinate(item["New"])
        module.replacements[coordinate(item["Old"])] = name + (f"@{version}" if version else "")
    return module


def base_module(root: Path, rel: str, base: str) -> Module:
    """Distinguish a missing path from an absent commit or a failed tree read."""
    if not base:
        return Module()
    if not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", base):
        raise CheckError(HISTORY)
    try:
        resolved = run(root, "git", "rev-parse", "--verify", base + "^{commit}").strip()
    except CheckError as exc:
        raise CheckError(f"{exc}. {HISTORY}") from exc
    if resolved != base.lower():
        raise CheckError(HISTORY)
    if not run(root, "git", "--literal-pathspecs", "ls-tree", "-z", resolved, "--", rel):
        return Module()
    data = run(root, "git", "cat-file", "blob", f"{resolved}:{rel}")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve() / "go.mod"
        path.write_bytes(data.encode("utf-8"))
        return read_module(path)


def config(root: Path) -> tuple[str, dict]:
    """Use lock-cutoff's tracked configuration selection and strict reader."""
    listing = run(root, "git", "ls-files", "-z")
    names = listing.split("\0", lock_cutoff.MAX_TRACKED_FILES + 1)
    if len(names) > lock_cutoff.MAX_TRACKED_FILES + 1:
        raise CheckError("too many tracked files")
    candidates = lock_cutoff.ALLOWED_LOWER | lock_cutoff.REFUSED_LOWER
    if not any(n.lower() in candidates for n in names):
        return "renovate.json", {}
    name, problems = lock_cutoff.select_renovate_config(names)
    if not name:
        raise lock_cutoff.LockCutoffError(", ".join(problems))
    return name, lock_cutoff.parse_json_object(name, lock_cutoff.read_utf8(root, name))


def required_presets(pins: tuple, head: Module) -> set[str]:
    """Remove presets covered transitively by another direct shared module."""
    direct = {pin.name for pin in pins if pin.module in head.direct}
    covered: set[str] = set()
    for _ in range(len(pins)):
        before = len(covered)
        for pin in pins:
            if pin.name in direct or pin.name in covered:
                covered.update(pin.includes)
        if len(covered) == before:
            break
    return direct - covered


def preset_problems(root: Path, pins: tuple, required: set[str]) -> list[str]:
    """Check exact top-level entries and catch variants, duplicates and nested uses."""
    wanted = {PREFIX + name for name in required}
    hint = ", ".join(sorted(wanted)) or "remove the hub preset"
    seen: set[str] = set()
    problems = []
    try:
        name, doc = config(root)
        for table in lock_cutoff.tables(doc):
            values = table.get("extends", [])
            if not isinstance(values, list) or len(values) > lock_cutoff.MAX_EXTENDS:
                raise lock_cutoff.LockCutoffError(f"{name}: invalid extends")
            for value in values:
                if not isinstance(value, str):
                    raise lock_cutoff.LockCutoffError(f"{name}: invalid extends entry")
                if table is doc and value in wanted and value not in seen:
                    seen.add(value)
                elif is_hub(value, pins):
                    problems.append(f"{name}: unexpected preset {value!r}. Expected {hint}")
    except lock_cutoff.LockCutoffError as exc:
        return [f"{exc}. Expected {hint}"]
    for entry in sorted(wanted - seen):
        problems.append(f'{name}: add "{entry}" to extends')
    return problems


def is_hub(value: str, pins: tuple) -> bool:
    """Recognize hub references even under another host, separator, tag or suffix."""
    text = value.lower()
    return bool(re.search(r"(?:^|[/:>])hub[/:]", text)) or any(
        re.search(rf"(?:^|[:/]){re.escape(pin.name)}(?:[.#@:]|$)", text) for pin in pins
    )


def packages(required: set[str]) -> set[str]:
    """Read only the lists published by the required presets in this action's checkout."""
    names: set[str] = set()
    for preset in sorted(required):
        path = f"hub/{preset}.json"
        doc = lock_cutoff.parse_json_object(path, lock_cutoff.read_utf8(ROOT, path))
        (rule,) = doc["packageRules"]
        values = rule["matchPackageNames"]
        if not isinstance(values, list) or len(values) > hub_presets.MAX_PACKAGES:
            raise CheckError(f"{path}: invalid matchPackageNames")
        names.update(values)
    return names


@dataclass
class Graph:
    """Version requests from dependencies and outgoing edges from shared releases."""

    requested: set[tuple[str, str]] = field(default_factory=set)
    shared: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)


def graph(directory: Path, shared: set[str]) -> Graph:
    """Index the graph once. A source without a version is the consumer itself."""
    result = Graph()
    lines = run(directory, "go", "mod", "graph").split("\n", MAX_EDGES + 1)
    if len(lines) > MAX_EDGES + 1:
        raise CheckError("go mod graph: too many edges")
    for line in lines[:-1] if lines[-1] == "" else lines:
        fields = line.split()
        if len(fields) != 2 or not (target := NODE.fullmatch(fields[1])):
            raise CheckError(f"go mod graph: invalid edge {line!r}")
        if "@" not in fields[0]:
            continue
        if not (source := NODE.fullmatch(fields[0])):
            raise CheckError(f"go mod graph: invalid source {fields[0]!r}")
        result.requested.add(target.groups())
        if source[1] in shared:
            result.shared.setdefault(source.groups(), {})[target[1]] = target[2]
    return result


def carried(head: Module, pins: tuple, edges: Graph, listed: set[str]) -> dict:
    """Follow included releases from the graph, preferring explicit consumer versions."""
    by_name = {pin.name: pin.module for pin in pins}
    selected = {name: head.requires[name] for name in by_name.values() if name in head.requires}
    for _ in range(len(pins)):
        before = len(selected)
        for pin in pins:
            needs = edges.shared.get((pin.module, selected.get(pin.module)), {})
            for child in pin.includes:
                name = by_name[child]
                if name in needs:
                    selected.setdefault(name, needs[name])
        if len(selected) == before:
            break
    releases = {}
    for source in selected.items():
        for package, version in edges.shared.get(source, {}).items():
            if package in listed:
                releases.setdefault(package, {})[version] = source
    return releases


def post(query: dict) -> tuple[int, bytes]:
    """POST directly to OSV without a redirect handler or an unbounded body read."""
    with closing(http.client.HTTPSConnection("api.osv.dev", timeout=OSV_TIMEOUT)) as conn:
        conn.request("POST", "/v1/query", json.dumps(query), {"Content-Type": "application/json"})
        with closing(conn.getresponse()) as response:
            if response.status != 200:
                return response.status, b""
            body = response.read(MAX_PAGE_BYTES + 1)
            if len(body) > MAX_PAGE_BYTES:
                raise CheckError("OSV: response exceeds 1 MiB")
            if response.length:
                raise http.client.IncompleteRead(body, response.length)
            return response.status, body


def attempt_query(query: dict) -> tuple[int, bytes]:
    """Bound the whole attempt, including DNS and a peer sending one byte at a time."""
    result = Queue(maxsize=1)

    def send() -> None:
        """Deliver the response or propagate the worker's error to the caller."""
        try:
            result.put_nowait(post(query))
        except Exception as exc:
            result.put_nowait(exc)

    Thread(target=send, daemon=True).start()
    try:
        answer = result.get(timeout=OSV_TIMEOUT)
    except Empty as exc:
        raise TimeoutError("OSV deadline exceeded") from exc
    if isinstance(answer, Exception):
        raise answer
    return answer


def fetch_page(query: dict) -> bytes:
    """Retry a server error or a broken exchange once. Refuse every other failed status.

    The answer comes from outside, so whatever ends an attempt is a failed query. Exit 1
    must stay reserved for a finding, and an uncaught exception would also exit with 1.
    """
    for attempt in range(2):
        try:
            status, body = attempt_query(query.copy())
        except CheckError:
            raise
        except Exception as exc:
            if attempt:
                raise CheckError(f"OSV: {type(exc).__name__}: {exc}") from exc
            continue
        if status == 200:
            return body
        if attempt or not 500 <= status < 600:
            raise CheckError(f"OSV: HTTP {status}")
    raise CheckError("OSV: retry limit reached")


def advisories(package: str, version: str) -> list[str]:
    """Collect every advisory id for the shared version or refuse a partial answer."""
    query = {"package": {"name": package, "ecosystem": "Go"}, "version": version}
    ids = []
    for _ in range(MAX_PAGES):
        try:
            page = lock_cutoff.parse_json_object("OSV", fetch_page(query).decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise CheckError(f"OSV: invalid response: {exc}") from exc
        vulns = page.get("vulns", [])
        if page.keys() - {"vulns", "next_page_token"} or not isinstance(vulns, list):
            raise CheckError("OSV: invalid response")
        if len(vulns) > MAX_ENTRIES:
            raise CheckError("OSV: too many advisories")
        for item in vulns:
            value = item.get("id") if isinstance(item, dict) else None
            if not isinstance(value, str) or not value.strip():
                raise CheckError("OSV: invalid advisory id")
            ids.append(value)
        if "next_page_token" not in page:
            return ids
        token = page["next_page_token"]
        if not isinstance(token, str) or not token.strip():
            raise CheckError("OSV: invalid page token")
        query["page_token"] = token
    raise CheckError(f"OSV: more than {MAX_PAGES} pages")


def report(message: str, *, error: bool = False) -> None:
    """Keep data from files, subprocesses and the network on one inert line."""
    stream = sys.stderr if error else sys.stdout
    stream.write(lock_cutoff.single_line(message) + "\n")


def judge(package: str, pin: str, releases: dict) -> bool:
    """Query each carried version once for all new pins of a package."""
    refused = False
    for version, (module, release) in releases.items():
        summary = f"{pin}: {module}@{release} carries {package}@{version}"
        ids = advisories(package, version)
        if ids:
            report(f"{summary}. Allowed by OSV: {', '.join(ids)}")
        else:
            report(
                f"{summary}. Run go get {package}@{version} or raise {package} in {module} first.",
                error=True,
            )
            refused = True
    return refused


def check_pins(head: Module, base: Module, edges: Graph, releases: dict) -> bool:
    """Compare direct and replacement pins separately, even on the same package."""
    new: dict[str, list[str]] = {}
    for key, target in head.replacements.items():
        package, version = key
        if package not in releases:
            continue
        old = package + (f"@{version}" if version else "")
        pin = f"replace {old} => {target}"
        if base.replacements.get(key) == target:
            report(f"{pin} stands since the base")
        else:
            new.setdefault(package, []).append(pin)
    for package, version in head.direct.items():
        if package not in releases or (package, version) in edges.requested:
            continue
        pin = f"{package}@{version}"
        if base.direct.get(package) == version:
            report(f"{pin} stands since the base")
        else:
            new.setdefault(package, []).append(pin)
    refused = False
    for package, descriptions in new.items():
        refused |= judge(package, ", ".join(descriptions), releases[package])
    return refused


def check(root: Path, rel: str, base: str) -> int:
    """Check the selected module in the consumer and the repository-wide preset."""
    relative = Path(rel)
    if relative.as_posix().startswith("-") or relative.anchor or ".." in relative.parts:
        raise CheckError(f"invalid relative go.mod path: {rel!r}")
    path = root / rel
    if path.name != "go.mod" or path.resolve() != path or not path.is_file():
        raise CheckError(f"{rel}: expected a regular go.mod without symlinks")
    head = read_module(path)
    pins = hub_presets.read_pins(ROOT)
    shared = {pin.module for pin in pins}
    for name, _ in head.replacements:
        if name in shared:
            raise CheckError(f"cannot compare the shared release with a replace of {name}")
    old = base_module(root, path.relative_to(root).as_posix(), base)
    required = required_presets(pins, head)
    problems = preset_problems(root, pins, required)
    for problem in problems:
        report(problem, error=True)
    if not required:
        if not problems:
            report("No direct shared module or hub preset. There is nothing to check.")
        return int(bool(problems))
    edges = graph(path.parent, shared)
    releases = carried(head, pins, edges, packages(required))
    refused = check_pins(head, old, edges, releases)
    return int(refused or bool(problems))


class Parser(argparse.ArgumentParser):
    """Report invalid arguments through the same escaped channel as other errors."""

    def error(self, message: str) -> None:
        """Reserve exit 3 for all input errors."""
        raise CheckError(message)


def main(argv: list[str] | None = None) -> int:
    """Read CLI arguments and distinguish findings from incomplete checks."""
    parser = Parser(allow_abbrev=False)
    parser.add_argument("root")
    parser.add_argument("go_mod", nargs="?", default="go.mod")
    parser.add_argument("--base", default="")
    try:
        args = parser.parse_args(argv)
        return check(Path(args.root).resolve(), args.go_mod, args.base)
    except Exception as exc:
        # An uncaught exception ends Python with exit 1, which means a finding here.
        known = isinstance(exc, CheckError | hub_presets.ReadError | lock_cutoff.LockCutoffError)
        reason = str(exc) if known else f"{type(exc).__name__}: {exc}"
        report(f"hub-pins: {reason}", error=True)
        return 3


if __name__ == "__main__":
    sys.exit(main())
