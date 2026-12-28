# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Host scan: every host a workflow or action names is declared in hosts.toml.

    hosts.py check [--root DIR] [--today YYYY-MM-DD]
    hosts.py list [--root DIR]

A file may reach the forge's own hosts without declaration. Every other
host is declared for that file with a reason; in a reusable workflow it
also names the boolean input, off by default, that switches it on. An
outside action must be in the list of allowed actions, which records the
hosts the action reaches by itself. A declared host that is no longer
found fails too, so the list cannot go stale.

A reusable workflow that cannot yet put a host behind a switch declares
it with `expires = YYYY-MM-DD` in place of `input`: an exception for one
host in one file, which fails from the day after that date. A date further
ahead than the longest time an exception may run (exceptions.py) fails too.

A host that is asked with the name of the calling repository carries
`public_only = true` beside its `input`. render.py then refuses a caller
template that passes that input as anything but the repository's visibility.
A caller written by hand can still pass true, so a workflow with such an
input also refuses for itself: its job `visibility` runs on every call, is
given those inputs and the visibility the event names, and refuses when one
of the inputs is true in a repository that is not public. Every other job
needs it. A job that is skipped reads as a pass; a job that failed does not.
Because the guard is never skipped, a job that needs it can refuse a call
with every input off (decision record 0026).

What the scan reads: URLs and registry paths in every string of the file,
container and service images, and the registries that package commands
contact without naming them (IMPLIED below). What it cannot see: a host a
tool contacts on its own. It is a review aid, not an egress filter.

Exit codes: 0 pass, 1 undeclared or stale host, 3 input error.
"""

from __future__ import annotations

import argparse
import datetime
import re
import shlex
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ciwf
import exceptions

DECLARATION = "hosts.toml"
DYNAMIC = "<dynamic>"
# A file of the same repository: the workspace-relative form and the forge's self-repository form.
LOCAL = ("./", "$/")

EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.S)
URL = re.compile(r"\b(?:https?|git|ssh|oci|docker)://([^\s/'\"`)<>]*)")
REGISTRY_PATH = re.compile(r"(?<![\w./@:-])((?:[a-z0-9-]+\.)+(?:io|com|org|dev|net|sh))/[\w$.{-]")
HOSTNAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")

# The installer always fetches Go modules, even beside a package manager's
# --offline flag. Match Bash execution flags, excluding parse-only and stdin.
GO_HOSTS = ("proxy.golang.org", "sum.golang.org")
CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\r?\n")
SHELL_QUOTE_OR_ESCAPE = re.compile(
    r"""(?<!\S)#[^\n]*|'[^']*'|"(?:[^"\\]|\\.)*"|\\\r?\n|\\.""", re.S
)
COMMAND_BREAK = re.compile(r"[;&|()\n]+")
COMMAND_PREFIX = re.compile(r"if|then|else|elif|do|while|until|!|exec|command|sudo|env|\w+=.*")
QUEUE_INSTALLER = re.compile(
    r"bash\s+(?:(?:--(?:noprofile|norc|posix|verbose|login)|"
    r"[-+][abefhiklmprtuvxBCEHPT]+|"
    r"[-+][abefhiklmprtuvxBCEHPT]*o\s+(?:pipefail|nounset|errexit|xtrace))\s+)*"
    r"(?:--\s+)?(?:\./)?(?:workflow-check-source/)?tools/install-actionlint\.sh"
)

# Package commands and the registries they contact without naming them. A
# line that carries --offline is taken at its word.
IMPLIED = (
    (
        re.compile(r"\b(?:pip3?|python3? -m pip)\s+install\b|\bpipx\s+(?:run|install)\b|\buvx?\s"),
        ("pypi.org", "files.pythonhosted.org"),
    ),
    (
        re.compile(r"\b(?:npm|pnpm|yarn)\s+(?:ci|install|i|add|dlx|exec)\b|\bnpx\s"),
        ("registry.npmjs.org",),
    ),
    (
        re.compile(r"\bcargo\s+(?:fetch|install|build|test|check|clippy|update|doc|run|bench)\b"),
        ("crates.io", "index.crates.io", "static.crates.io"),
    ),
    (
        re.compile(
            r"""\bgo\s+(?:-C(?:=|\s+)(?:"[^"]+"|'[^']+'|\S+)\s+)?"""
            r"(?:install|get|mod\s+download|mod\s+verify|build|test|vet|run)\b"
        ),
        GO_HOSTS,
    ),
    (re.compile(r"\bapt(?:-get)?\s+(?:install|update)\b"), ("<os-package-archive>",)),
    (re.compile(r"\bdocker\s+(?:pull|run|build|buildx)\b"), ("<container-images>",)),
)

# A step that runs make: the Makefile at the root is then part of what the file reaches.
MAKE = re.compile(r"(?:^|[\s;&|(])make\s+[\w-]", re.M)

# The job that refuses a repository that is not public, and what it reads.
GUARD = "visibility"
VISIBILITY = "${{ github.event.repository.visibility }}"
# A condition with one of these runs a job although a job it needs failed.
CONTINUES = re.compile(r"\b(?:always|failure|cancelled)\s*\(")
LENIENT = "continue-on-error"


def _image_host(image: str) -> str:
    image = EXPRESSION.sub("", image)
    if not image or "$" in image:
        return DYNAMIC
    first = image.split("/", 1)[0]
    return (
        first.split(":", 1)[0].lower()
        if "/" in image and ("." in first or ":" in first)
        else "docker.io"
    )


def _uses(doc: dict):
    """Every `uses:` of a workflow or composite action: job-level calls and steps."""
    jobs = doc.get("jobs") or {}
    holders = [job for job in jobs.values() if isinstance(job, dict)]
    holders.append(doc.get("runs") or {})
    for holder in holders:
        if isinstance(holder.get("uses"), str):
            yield holder["uses"]
        for step in holder.get("steps") or []:
            if isinstance(step, dict) and isinstance(step.get("uses"), str):
                yield step["uses"]


def _shell_piece(match: re.Match[str]) -> str:
    """Keep comment boundaries and single-quoted data during line joining."""
    piece = match[0]
    if piece.startswith("#"):
        return ""
    if piece.startswith("'"):
        return piece
    return CONTINUATION.sub(r"\1", piece)


def _installer_command(text: str) -> str | None:
    """Check literal Bash commands, keeping multiline quoted words intact."""
    if "bash" not in text:
        return None
    logical = SHELL_QUOTE_OR_ESCAPE.sub(_shell_piece, text)
    if "tools/install-actionlint.sh" not in logical:
        return None
    lexer = shlex.shlex(logical, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    lexer.whitespace_split = True
    words: list[str] = []
    try:
        for token in lexer:
            if COMMAND_BREAK.fullmatch(token):
                words.clear()
            elif not words and COMMAND_PREFIX.fullmatch(token):
                continue
            elif len(words) < 32:
                words.append("bash" if not words and token.endswith("/bash") else token)
                if words[0] == "bash" and token.endswith("tools/install-actionlint.sh"):
                    command = " ".join(words)
                    if QUEUE_INSTALLER.fullmatch(command):
                        return command
    except ValueError:
        # Workflow strings also include prose and shell fragments.
        return None
    return None


def _text_hosts(text: str, origin: str, hosts: dict[str, str]) -> None:
    """Add the hosts one text names: URLs, registry paths and package commands."""
    plain = EXPRESSION.sub("", text)
    for authority in URL.findall(plain):
        host = authority.rsplit("@", 1)[-1].split(":", 1)[0].lower()
        known = host and "$" not in host and HOSTNAME.match(host)
        hosts.setdefault(host if known else DYNAMIC, f"{origin}URL")
    for host in REGISTRY_PATH.findall(plain):
        hosts.setdefault(host, f"{origin}registry path")
    if installer := _installer_command(plain):
        for host in GO_HOSTS:
            hosts.setdefault(host, f"{origin}command `{installer}`")
    for line in plain.splitlines():
        if "--offline" in line:
            continue
        for pattern, implied in IMPLIED:
            if pattern.search(line):
                command = pattern.search(line).group(0).strip()
                for host in implied:
                    hosts.setdefault(host, f"{origin}command `{command}`")


def found_hosts(doc: dict, actions: dict, makefile: str = "") -> tuple[dict[str, str], list[str]]:
    """Hosts a document names, each with what named it, and the outside actions not allowed.

    A document that runs `make` reaches what the repository's Makefile reaches,
    so the Makefile's text is read as part of it.
    """
    hosts: dict[str, str] = {}
    unknown = []
    runs_make = False
    for text in ciwf.strings(doc):
        _text_hosts(text, "", hosts)
        runs_make = runs_make or bool(MAKE.search(EXPRESSION.sub("", text)))
    if runs_make and makefile:
        _text_hosts(makefile, "Makefile, ", hosts)
    for job in (doc.get("jobs") or {}).values():
        if not isinstance(job, dict):
            continue
        images = [job.get("container")] + list((job.get("services") or {}).values())
        for image in images:
            image = image.get("image") if isinstance(image, dict) else image
            if isinstance(image, str):
                hosts.setdefault(_image_host(image), "container image")
    for uses in _uses(doc):
        if uses.startswith(LOCAL):
            continue
        if uses.startswith("docker://"):
            hosts.setdefault(_image_host(uses[len("docker://") :]), "docker action")
            continue
        name = uses.split("@", 1)[0]
        if name not in actions:
            if name not in unknown:
                unknown.append(name)
            continue
        for host in actions[name]:
            hosts.setdefault(host, f"action {name}")
    return hosts, unknown


def declaration(root: Path) -> dict:
    path = root / DECLARATION
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise ciwf.ReadError(f"{path}: {err}") from err
    if not isinstance(data.get("forge"), list) or not data["forge"]:
        raise ciwf.ReadError(f"{path}: `forge` must list the forge's hosts")
    return data


def _switch_problem(spec: dict, inputs: dict, today: datetime.date) -> str:
    """Why a host of a reusable workflow has neither an off switch nor a valid exception."""
    if "expires" not in spec:
        switch = inputs.get(spec.get("input")) or {}
        if switch.get("type") != "boolean" or switch.get("default") is not False:
            return "needs `input` naming a boolean input that defaults to false"
        return ""
    expires = spec["expires"]
    if "input" in spec:
        return "names both `input` and `expires`: an exception has no switch"
    if type(expires) is not datetime.date:
        return "has an `expires` that is no date (unquoted YYYY-MM-DD)"
    if "category" not in spec:
        return "is an exception without `category` (one of A, B, C, D)"
    category = spec["category"]
    if category not in ("A", "B", "C", "D"):
        return f"is an exception with category `{category}`, not one of A, B, C, D"
    reason_prob = exceptions.reason_problem(str(spec.get("reason", "")))
    if reason_prob:
        return f"is an exception whose {reason_prob}"
    problem = exceptions.category_problem(expires, category, str(spec.get("reason", "")), today)
    return f"is an exception that {problem}" if problem else ""


def _public_problem(spec: dict) -> str:
    """Why a host's mark for public repositories only cannot be read."""
    if "public_only" not in spec:
        return ""
    if spec["public_only"] is not True:
        return "has a `public_only` that is not `true`"
    if "input" not in spec:
        return "is marked `public_only` without the `input` a caller sets by visibility"
    return ""


def public_inputs(declared: dict, path: str) -> set[str]:
    """Inputs of one file that switch on a host for public repositories only."""
    entry = declared.get("files", {}).get(path, {})
    return {
        str(spec.get("input"))
        for spec in entry.values()
        if isinstance(spec, dict) and spec.get("public_only") is True
    }


def _condition(job: dict) -> str:
    """The `if` of a job, without the braces of an expression."""
    text = str(job.get("if", "")).strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    return text.strip()


def _given(step: object) -> set[str]:
    """The values a step that runs a command is given in its environment."""
    if not isinstance(step, dict) or not isinstance(step.get("run"), str):
        return set()
    env = step.get("env")
    return {str(value) for value in env.values()} if isinstance(env, dict) else set()


def _guard_job_problems(guard: dict, public: set[str]) -> list[str]:
    """What keeps the guard from failing in a repository that is not public."""
    problems = []
    if _condition(guard):
        problems.append("has a condition, so it can be skipped")
    wanted = [VISIBILITY, *sorted(f"${{{{ inputs.{name} }}}}" for name in public)]
    steps = guard.get("steps") if isinstance(guard.get("steps"), list) else []
    if not any(set(wanted) <= _given(step) for step in steps):
        given = " and ".join(f"`{value}`" for value in wanted)
        problems.append(f"has no step that runs a command on {given}")
    if any(isinstance(holder, dict) and LENIENT in holder for holder in [guard, *steps]):
        problems.append(f"sets `{LENIENT}`, so its failure would not count")
    if guard.get("needs"):
        problems.append("needs another job, so it can be skipped")
    return problems


def _guard_problems(path: str, doc: dict, public: set[str]) -> list[str]:
    """Why a workflow with an input for public repositories only does not refuse for itself."""
    if not public:
        return []
    jobs = {str(n): j for n, j in (doc.get("jobs") or {}).items() if isinstance(j, dict)}
    if GUARD not in jobs:
        return [
            (
                f"{path}: an input is for public repositories only and no job `{GUARD}` "
                "refuses another repository"
            )
        ]
    problems = [
        f"{path}: job `{GUARD}` {problem}" for problem in _guard_job_problems(jobs[GUARD], public)
    ]
    for name, job in sorted(jobs.items()):
        needs = job.get("needs") or []
        if name == GUARD:
            continue
        if GUARD not in ([needs] if isinstance(needs, str) else needs):
            problems.append(f"{path}: job `{name}` does not need job `{GUARD}`")
        elif CONTINUES.search(_condition(job)):
            problems.append(f"{path}: job `{name}` runs although job `{GUARD}` failed")
    return problems


def _declared_problems(
    path: str, doc: dict, reusable: bool, entry: dict, outside: dict, today: datetime.date
) -> list:
    """What is wrong with the hosts declared for one file."""
    problems = []
    inputs = (ciwf.triggers(doc).get("workflow_call") or {}).get("inputs") or {} if reusable else {}
    for host, spec in sorted(entry.items()):
        if host not in outside:
            problems.append(f"{path}: declared host {host} is not found in the file any more")
        if not isinstance(spec, dict) or not str(spec.get("reason", "")).strip():
            problems.append(f"{path}: host {host} is declared without a reason")
            continue
        if reusable:
            problem = _switch_problem(spec, inputs, today) or _public_problem(spec)
        else:
            keys = [key for key in ("expires", "public_only") if key in spec]
            problem = f"has `{keys[0]}`, which only a reusable workflow takes" if keys else ""
        if problem:
            problems.append(f"{path}: host {host} {problem}")
    return problems


def _file_problems(path: str, kind: str, doc: dict, declared: dict, show: bool) -> list:
    """What is wrong with one workflow or action file."""
    hosts, unknown = found_hosts(doc, declared.get("actions", {}), declared.get("<makefile>", ""))
    entry = declared.get("files", {}).get(path, {})
    forge = set(declared["forge"])
    outside = {host: why for host, why in hosts.items() if host not in forge}
    if show:
        named = ", ".join(f"{h} ({w})" for h, w in sorted(outside.items()))
        ciwf.say(f"{path}: {named or 'forge only'}")
    problems = [
        f"{path}: action {name} is not in the allowed list ([actions] in {DECLARATION})"
        for name in unknown
    ]
    for host, why in sorted(outside.items()):
        if host not in entry:
            problems.append(f"{path}: host {host} ({why}) is not declared")
    reusable = kind == "workflow" and "workflow_call" in ciwf.triggers(doc)
    today = declared["<today>"]
    problems += _declared_problems(path, doc, reusable, entry, outside, today)
    public = public_inputs(declared, path) if reusable else set()
    return problems + _guard_problems(path, doc, public)


def _dated(declared: dict) -> int:
    """How many declared hosts are exceptions with a day they end."""
    entries = [spec for hosts in declared.get("files", {}).values() for spec in hosts.values()]
    return sum(1 for spec in entries if isinstance(spec, dict) and "expires" in spec)


def check(root: Path, show: bool, today: datetime.date) -> int:
    try:
        declared = declaration(root)
        declared["<today>"] = today
        documents = ciwf.files(root)
        makefile = root / "Makefile"
        declared["<makefile>"] = makefile.read_text(encoding="utf-8") if makefile.exists() else ""
    except ciwf.ReadError as err:
        ciwf.complain(f"ERROR: {err}")
        return 3
    problems = []
    used_actions = set()
    for path, kind, doc in documents:
        used_actions.update(
            u.split("@", 1)[0] for u in _uses(doc) if not u.startswith((*LOCAL, "docker://"))
        )
        problems += _file_problems(path, kind, doc, declared, show)
    known_paths = {path for path, _, _ in documents}
    for path in sorted(set(declared.get("files", {})) - known_paths):
        problems.append(f"{DECLARATION}: [files] names {path}, which does not exist")
    for name in sorted(set(declared.get("actions", {})) - used_actions):
        problems.append(f"{DECLARATION}: [actions] allows {name}, which no file uses")
    if show:
        return 0
    for line in problems:
        ciwf.complain(f"FAIL: {line}")
    if problems:
        return 1
    ciwf.say(
        f"PASS: {len(documents)} files, {len(used_actions)} outside actions, every host declared, "
        f"{_dated(declared)} dated exception(s)"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("check", "list"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--today", type=datetime.date.fromisoformat, default=datetime.date.today())
    args = parser.parse_args()
    return check(args.root, show=args.command == "list", today=args.today)


if __name__ == "__main__":
    sys.exit(main())
