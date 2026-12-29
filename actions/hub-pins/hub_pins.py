#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check a consumer's Renovate hub presets and new Go pins above a shared release.

Exit 0 for a pass, 1 for a finding, 3 when the comparison could not run.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterable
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
MAX_MODULES = 200
# "none" matches no module, so an exemption for private modules does not apply.
CHECKED = {"GOSUMDB": "sum.golang.org", "GONOSUMDB": "none"}
HISTORY = "use a full base commit id and check out with enough history (fetch-depth: 0)"
NODE = re.compile(r"([^@\s]+)@([^@\s]+)")
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")


class CheckError(Exception):
    """The consumer, tool or OSV did not supply the data needed for a verdict."""


@dataclass
class Module:
    """Requirements, direct requirements, replacements and local directories in one go.mod."""

    requires: dict[str, str] = field(default_factory=dict)
    direct: set[str] = field(default_factory=set)
    replacements: dict[tuple[str, str], str] = field(default_factory=dict)
    local: dict[tuple[str, str], str] = field(default_factory=dict)


def stop(process: subprocess.Popen) -> None:
    """Kill the command with its children, which would otherwise keep the pipes open."""
    if not isinstance(process.pid, int) or process.pid <= 1 or process.pid == os.getpgrp():
        process.kill()
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        process.kill()


def read_pipe(process: subprocess.Popen, stream) -> bytes:
    """Stop the command at the output limit, even if it is still writing."""
    data = stream.read(MAX_OUTPUT + 1)
    if len(data) > MAX_OUTPUT:
        stop(process)
        raise CheckError(f"{process.args[0]}: output exceeds {MAX_OUTPUT} bytes")
    return data


def run(root: Path, *args: str, extra: dict[str, str] | None = None) -> str:
    """Drain both pipes concurrently under one process deadline."""
    fixed = {"GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": "-mod=readonly"}
    env = {**os.environ, **fixed, **(extra or {})}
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
                start_new_session=True,
            ) as process,
            ThreadPoolExecutor(max_workers=2) as readers,
        ):
            out = readers.submit(read_pipe, process, process.stdout)
            err = readers.submit(read_pipe, process, process.stderr)
            try:
                status = process.wait(timeout=60)
                stdout, stderr = out.result(timeout=5), err.result(timeout=5)
            except (TimeoutError, subprocess.TimeoutExpired):
                stop(process)
                raise
            if status:
                tail = (stderr or stdout)[-4096:].decode("utf-8", "replace").splitlines()[-5:]
                raise CheckError(f"{label} failed ({status}): {' | '.join(tail)}")
            return stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise CheckError(f"{label}: {str(exc) or type(exc).__name__}") from exc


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
    """Ask Go to read either the checkout or a temporary copy of the base file.

    Two lines may require one module. Go then uses the higher version and counts the module
    as direct if either line does. Go itself refuses two replacements that differ.
    """
    raw = run(path.parent, "go", "mod", "edit", "-json", str(path))
    doc = lock_cutoff.parse_json_object("go mod edit", raw)
    module = Module()
    for item in entries(doc, "Require"):
        name, version = coordinate(item)
        if not version or not isinstance(item.get("Indirect", False), bool):
            raise CheckError(f"go mod edit: invalid requirement for {name}")
        if name in module.requires:
            version = max(module.requires[name], version, key=rank)
        module.requires[name] = version
        if not item.get("Indirect"):
            module.direct.add(name)
    for item in entries(doc, "Replace"):
        name, version = coordinate(item["New"])
        old = coordinate(item["Old"])
        module.replacements[old] = name + (f"@{version}" if version else "")
        if not version:
            module.local[old] = name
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


def tracked(root: Path) -> list[str]:
    """List the tracked files of the checkout up to a fixed limit."""
    listing = run(root, "git", "ls-files", "-z")
    names = listing.split("\0", lock_cutoff.MAX_TRACKED_FILES + 1)
    if len(names) > lock_cutoff.MAX_TRACKED_FILES + 1:
        raise CheckError("too many tracked files")
    return names


def repository_direct(root: Path, names: list[str], head: Module) -> set[str]:
    """Collect the direct requirements of every module that shares the Renovate configuration.

    Go ignores the folders skipped here. A link is skipped because its target, when tracked,
    is read on its own.
    """
    files = []
    for name in names:
        *folders, last = name.split("/")
        ignored = any(f in ("testdata", "vendor") or f.startswith(("_", ".")) for f in folders)
        path = root / name
        if last == "go.mod" and not ignored and path.resolve() == path and path.is_file():
            files.append(path)
    if len(files) > MAX_MODULES:
        raise CheckError(f"more than {MAX_MODULES} tracked go.mod files")
    direct = set(head.direct)
    for path in files:
        direct.update(read_module(path).direct)
    return direct


def config(root: Path, names: list[str]) -> tuple[str, dict]:
    """Use lock-cutoff's tracked configuration selection and strict reader."""
    candidates = lock_cutoff.ALLOWED_LOWER | lock_cutoff.REFUSED_LOWER
    if not any(n.lower() in candidates for n in names):
        return "renovate.json", {}
    name, problems = lock_cutoff.select_renovate_config(names)
    if not name:
        raise lock_cutoff.LockCutoffError(", ".join(problems))
    return name, lock_cutoff.parse_json_object(name, lock_cutoff.read_utf8(root, name))


def required_presets(pins: tuple, modules: set[str]) -> set[str]:
    """Remove presets covered transitively by another direct shared module."""
    direct = {pin.name for pin in pins if pin.module in modules}
    covered: set[str] = set()
    for _ in range(len(pins)):
        before = len(covered)
        for pin in pins:
            if pin.name in direct or pin.name in covered:
                covered.update(pin.includes)
        if len(covered) == before:
            break
    return direct - covered


def strings(name: str, table: dict, key: str) -> list[str]:
    """Read a bounded list of preset names from one part of the configuration."""
    values = table.get(key, [])
    if not isinstance(values, list) or len(values) > lock_cutoff.MAX_EXTENDS:
        raise CheckError(f"{name}: invalid {key}")
    if not all(isinstance(value, str) for value in values):
        raise CheckError(f"{name}: invalid {key} entry")
    return values


def preset_problems(name: str, doc: dict, pins: tuple, required: set[str]) -> list[str]:
    """Check exact top-level entries and catch variants, duplicates and nested uses.

    A configuration this reader does not support raises. It is no finding.
    """
    wanted = {PREFIX + name for name in required}
    hint = ", ".join(sorted(wanted)) or "remove the hub preset"
    seen: set[str] = set()
    problems = []
    for table in lock_cutoff.tables(doc):
        for value in strings(name, table, "ignorePresets"):
            if is_hub(value, pins):
                problems.append(f"{name}: remove {value!r} from ignorePresets")
        for value in strings(name, table, "extends"):
            if table is doc and value in wanted and value not in seen:
                seen.add(value)
            elif is_hub(value, pins):
                problems.append(f"{name}: unexpected preset {value!r}. Expected {hint}")
    for entry in sorted(wanted - seen):
        problems.append(f'{name}: add "{entry}" to extends')
    return problems


def is_hub(value: str, pins: tuple) -> bool:
    """Recognize this repository's hub folder, or a hub file name under another address."""
    folder = re.search(r"(?:^|[/:>])hub/(.*)", value.lower())
    if not folder:
        return False
    names = "|".join(re.escape(pin.name) for pin in pins)
    known = re.match(rf"(?:{names})(?:[.#@:]|$)", folder[1])
    return bool(known) or "plurano/horistes" in value.lower()


def packages(names: Iterable[str]) -> set[str]:
    """Read the lists published for these shared modules in this action's checkout."""
    listed: set[str] = set()
    for preset in sorted(names):
        path = f"hub/{preset}.json"
        doc = lock_cutoff.parse_json_object(path, lock_cutoff.read_utf8(ROOT, path))
        (rule,) = doc["packageRules"]
        values = rule["matchPackageNames"]
        if not isinstance(values, list) or len(values) > hub_presets.MAX_PACKAGES:
            raise CheckError(f"{path}: invalid matchPackageNames")
        listed.update(values)
    return listed


@dataclass
class Graph:
    """Outgoing edges of every module version except the consumer itself."""

    edges: dict[tuple[str, str], set[tuple[str, str]]] = field(default_factory=dict)

    def reach(self, sources: list[tuple[str, str]]) -> set[tuple[str, str]]:
        """Collect what the sources request, directly or through other modules."""
        found: set[tuple[str, str]] = set()
        queue = list(dict.fromkeys(sources))
        read = set(queue)
        for node in queue:
            targets = self.edges.get(node, set())
            found.update(targets)
            queue.extend(target for target in targets if target not in read)
            read.update(targets)
        return found


def graph(directory: Path) -> Graph:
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
        result.edges.setdefault(source.groups(), set()).add(target.groups())
    return result


def rank(version: str) -> tuple:
    """Order Go versions as semantic versions. A pre-release comes before its release."""
    if not (parts := VERSION.fullmatch(version)):
        raise CheckError(f"go.mod: invalid version {version!r}")
    names = parts[4].split(".") if parts[4] else []
    keys = tuple((0, int(n), "") if n.isdecimal() else (1, 0, n) for n in names)
    return int(parts[1]), int(parts[2]), int(parts[3]), not names, keys


def release_module(module: str, version: str) -> Module:
    """Read the go.mod of a published release, which Go checks against its checksum.

    The empty module in the temporary directory keeps every exclude and replace of the
    consumer away. Settings of the runner can turn the checksum off, and Go trusts a file
    that is already in its cache, so this read has settings and a cache of its own.
    Go exits with 0 and names no file if it cannot check the sum.
    """
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp).resolve()
        (directory / "go.mod").write_text("module hub-pins.invalid\n", encoding="utf-8")
        extra = {**CHECKED, "GOMODCACHE": str(directory / "cache")}
        raw = run(directory, "go", "list", "-m", "-json", f"{module}@{version}", extra=extra)
        path = lock_cutoff.parse_json_object("go list", raw).get("GoMod")
        if not isinstance(path, str) or not path:
            raise CheckError(f"go list: no verified go.mod for {module}@{version}")
        return read_module(Path(path))


def shared_releases(head: Module, pins: tuple) -> dict[str, tuple[str, Module]]:
    """Read every shared release in use, by preset name.

    An included module may be missing from the consumer's go.mod. Its version then comes
    from the release that includes it. If both name one, Go selects the higher version.
    """
    modules = {pin.name: pin.module for pin in pins}
    versions = {n: head.requires[path] for n, path in modules.items() if path in head.requires}
    releases: dict[str, tuple[str, Module]] = {}
    for _ in range(len(pins)):
        for pin in pins:
            version = versions.get(pin.name)
            if not version or (pin.name in releases and releases[pin.name][0] == version):
                continue
            release = release_module(pin.module, version)
            releases[pin.name] = version, release
            for child in pin.includes:
                named = release.requires.get(modules[child])
                if named and (child not in versions or rank(named) > rank(versions[child])):
                    versions[child] = named
    return releases


def carried(pins: tuple, releases: dict[str, tuple[str, Module]], listed: set[str]) -> dict:
    """Find the highest version the shared releases name for each listed package."""
    found: dict[str, tuple[str, str]] = {}
    for pin in pins:
        if pin.name not in releases:
            continue
        version, release = releases[pin.name]
        for package, named in release.requires.items():
            if package not in listed:
                continue
            if package not in found or rank(named) > rank(found[package][0]):
                found[package] = named, f"{pin.module}@{version}"
    return found


def drop_own_pins(root: Path, path: Path, base: str, head: Module, edges: Graph) -> None:
    """Remove requests that modules of the consumer itself gained since the base.

    A replace with a local directory makes that module part of the consumer. Its new
    requirement is a pin of the same change and must not excuse the pin under judgement.
    """
    for (name, version), directory in head.local.items():
        file = (path.parent / directory / "go.mod").resolve()
        old = Module()
        if file.is_relative_to(root):
            old = base_module(root, file.relative_to(root).as_posix(), base)
        for source, targets in edges.edges.items():
            # A line for one version has precedence over the line for every version.
            applies = source[1] if source in head.replacements else ""
            if source[0] != name or version != applies:
                continue
            targets.intersection_update(old.requires.items())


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


def allowed_by_osv(package: str, pin: str, carried_by: tuple[str, str]) -> bool:
    """Query the carried version once for all new pins of a package."""
    version, release = carried_by
    ids = advisories(package, version)
    if ids:
        known = ", ".join(ids)
        report(f"{pin}: {release} carries {package}@{version}. Allowed by OSV: {known}")
    return bool(ids)


def refuse(package: str, pin: str, carried_by: tuple[str, str]) -> None:
    """Name the shared version and both ways out."""
    version, release = carried_by
    module = release.partition("@")[0]
    start = "Remove the replace line, then run" if pin.startswith("replace ") else "Run"
    report(
        f"{pin}: {release} carries {package}@{version}. "
        f"{start} go get {package}@{version} or raise {package} in {module} first.",
        error=True,
    )


def unneeded(
    head: Module, changed: dict[str, str], allowed: set[str], edges: Graph
) -> dict[str, str]:
    """Keep the changed requirements that nothing but these changes asks for.

    Two modules can require each other, so a raised pin can pull in a request for its own
    version. A requirement counts as a reason only if it is no changed pin and, when it is
    marked indirect, if no changed pin brings in that version of it. A pin that
    OSV allows is a reason too: without the versions it asks for, the fix could not be taken.
    """
    pulled = edges.reach(list(changed.items()))
    sources = [
        (name, version)
        for name, version in head.requires.items()
        if name in allowed
        or (name not in changed and (name in head.direct or (name, version) not in pulled))
    ]
    needed = edges.reach(sources)
    return {name: version for name, version in changed.items() if (name, version) not in needed}


def refused_pins(
    head: Module, changed: dict[str, str], replaced: dict, edges: Graph, releases: dict
) -> dict[str, list[str]]:
    """Ask OSV about each unexplained package, then drop what the allowed pins ask for.

    An allowed pin only adds reasons, so no package turns up later that was not asked about.
    """
    new = {name: list(pins) for name, pins in replaced.items()}
    for package, version in unneeded(head, changed, set(), edges).items():
        new.setdefault(package, []).append(f"{package}@{version}")
    allowed = {
        package
        for package, pins in new.items()
        if allowed_by_osv(package, ", ".join(pins), releases[package])
    }
    still = unneeded(head, changed, allowed, edges)
    return {
        package: pins
        for package, pins in new.items()
        if package not in allowed and (package in replaced or package in still)
    }


def check_pins(head: Module, base: Module, edges: Graph, releases: dict) -> bool:
    """Compare requirements and replacements separately, even on the same package."""
    replaced: dict[str, list[str]] = {}
    for key, target in head.replacements.items():
        package, version = key
        if package not in releases:
            continue
        old = package + (f"@{version}" if version else "")
        pin = f"replace {old} => {target}"
        if base.replacements.get(key) == target:
            report(f"{pin} stands since the base")
        else:
            replaced.setdefault(package, []).append(pin)
    above = {
        package: version
        for package, version in head.requires.items()
        if package in releases and version != releases[package][0]
    }
    changed = {
        name: version for name, version in above.items() if base.requires.get(name) != version
    }
    for package in sorted(above.keys() - changed.keys()):
        report(f"{package}@{above[package]} stands since the base")
    refused = refused_pins(head, changed, replaced, edges, releases)
    for package, pins in refused.items():
        refuse(package, ", ".join(pins), releases[package])
    return bool(refused)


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
    names = tracked(root)
    required = required_presets(pins, repository_direct(root, names, head))
    problems = preset_problems(*config(root, names), pins, required)
    for problem in problems:
        report(problem, error=True)
    if not shared & head.direct:
        if not problems:
            report(f"{rel}: no direct shared module. There is nothing to check.")
        return int(bool(problems))
    edges = graph(path.parent)
    drop_own_pins(root, path, base, head, edges)
    used = shared_releases(head, pins)
    releases = carried(pins, used, packages(used))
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
        with contextlib.suppress(OSError, AttributeError):  # standard error is full or closed
            report(f"hub-pins: {reason}", error=True)
        return 3


if __name__ == "__main__":
    sys.exit(main())
