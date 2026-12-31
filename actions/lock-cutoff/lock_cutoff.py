#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Verify pip-compile lock headers carry a 3-day uv cutoff when lock-cutoff.json is extended."""

from __future__ import annotations

import json
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

GIT_TIMEOUT = 30
MAX_TRACKED_BYTES = 16 * 1024 * 1024
MAX_TRACKED_FILES = 50_000
MAX_FILE_BYTES = 1024 * 1024
MAX_NODES = 20_000
MAX_EXTENDS = 128
# Bounds the matching time together with MAX_TRACKED_BYTES.
MAX_PATTERNS = 32
MAX_PATTERN_CHARS = 512
MAX_HEADER_LINES = 200
MAX_PROBLEMS = 1000
LOCK_AGE_DAYS = 3

ALLOWED_EXTENDS = "github>plurano/horistes:lock-cutoff"
NOT_EXTENDED = "lock-cutoff.json is not extended; nothing to check"
ALLOWED_CONFIGS = (
    "renovate.json",
    ".github/renovate.json",
    ".renovaterc",
    ".renovaterc.json",
)
REFUSED_CONFIGS = (
    "renovate.jsonc",
    "renovate.json5",
    ".github/renovate.jsonc",
    ".github/renovate.json5",
    ".gitlab/renovate.json",
    ".gitlab/renovate.jsonc",
    ".gitlab/renovate.json5",
    ".renovaterc.jsonc",
    ".renovaterc.json5",
)
ALLOWED_LOWER = frozenset(item.lower() for item in ALLOWED_CONFIGS)
REFUSED_LOWER = frozenset(item.lower() for item in REFUSED_CONFIGS)
# One spelling per meaning: what these forms leave out is refused, not interpreted.
LITERAL_PATH = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
DOT_SEGMENTS = frozenset({".", ".."})
# One flat loop: at each position only one alternative can start, so a match is linear.
PATH_REGEX = re.compile(r"/(\^|\(\^\|/\))((?:[A-Za-z0-9_/-]|\\\.|\[\^/\][+*])*)\$/")
SEGMENT_WILDCARD = "[^/]"
PATTERN_FORMS = (
    "a plain path, /^path$/ or /(^|/)path$/ with letters, digits, '_', '-', '\\.' "
    "and one [^/]+ or [^/]* in a path segment"
)
MANAGER_KEYS = frozenset({"description", "enabled", "managerFilePatterns"})
# Top-level options that add no lock file and no other branch to read. Renovate has more;
# add one here after reading what it does. `baseBranchPatterns` must stay out: Renovate then
# refreshes the lock files of branches this checkout does not hold.
CONFIG_KEYS = frozenset(
    {
        "$schema",
        "ansible",
        "argocd",
        "assignees",
        "automerge",
        "branchConcurrentLimit",
        "branchPrefix",
        "commitBody",
        "commitHourlyLimit",
        "commitMessagePrefix",
        "configMigration",
        "constraints",
        "customDatasources",
        "customManagers",
        "dependencyDashboard",
        "dependencyDashboardOSVVulnerabilitySummary",
        "dependencyDashboardTitle",
        "description",
        "devcontainer",
        "dockerfile",
        "draftPR",
        "enabledManagers",
        "env",
        "extends",
        "forkProcessing",
        "git-submodules",
        "gitIgnoredAuthors",
        "github-actions",
        "gomod",
        "helm-values",
        "hostRules",
        "ignorePaths",
        "internalChecksFilter",
        "kubernetes",
        "labels",
        "lockFileMaintenance",
        "logLevelRemap",
        "milestone",
        "minimumReleaseAge",
        "minimumReleaseAgeBehaviour",
        "npm",
        "osvVulnerabilityAlerts",
        "packageRules",
        "pep723",
        "pip-compile",
        "pip_requirements",
        "pip_setup",
        "platformAutomerge",
        "platformCommit",
        "postUpdateOptions",
        "prBodyNotes",
        "prBodyTemplate",
        "prConcurrentLimit",
        "prCreation",
        "prHeader",
        "prHourlyLimit",
        "pre-commit",
        "rangeStrategy",
        "rebaseWhen",
        "registryAliases",
        "reviewers",
        "schedule",
        "terraform",
        "timezone",
        "updateNotScheduled",
        "vulnerabilityAlerts",
    }
)
COMMAND = re.compile(r"[A-Za-z0-9._/=:,+@-]+(?: [A-Za-z0-9._/=:,+@-]+)*")
CUTOFF_ARG = re.compile(r"--exclude-newer=P([0-9]{1,3})D")
# The options Renovate 45 accepts in a `uv pip compile` header (its pip-compile manager,
# `common.ts`), without `--exclude-newer-package`. An option outside the two lists is refused:
# `--config-file` names a file that can lift the cutoff for one package.
PLAIN_OPTIONS = frozenset(
    {
        "--all-extras",
        "--emit-index-url",
        "--generate-hashes",
        "--no-strip-extras",
        "--universal",
        "-v",
    }
)
VALUED_OPTIONS = frozenset(
    {
        "--constraint",
        "--constraints",
        "--exclude-newer",
        "--extra",
        "--extra-index-url",
        "--fork-strategy",
        "--format",
        "--group",
        "--index-url",
        "--no-emit-package",
        "--output-file",
        "--override",
        "--overrides",
        "--prerelease",
        "--python-version",
        "--resolution",
    }
)
CUTOFF_OPTIONS = frozenset({"--exclude-newer", "--exclude-newer-package"})
CUTOFF_HINT = f"needs one --exclude-newer=P<days>D, {LOCK_AGE_DAYS} days or more"
WORKFLOW_ESCAPES = str.maketrans({"%": "%25", "\r": "%0D", "\n": "%0A"})


class LockCutoffError(ValueError):
    """A repository input, configuration, or lock header violates the lock-cutoff contract."""


class HeaderError(LockCutoffError):
    """A lock file header holds no readable compile command."""


def escape_workflow_command(text: str) -> str:
    """Escape percent, CR, and LF for a GitHub Actions workflow command message."""
    return text.translate(WORKFLOW_ESCAPES)


def plain(text: str) -> str:
    """Return `text` with every character outside printable ASCII as a backslash escape."""
    return "".join(
        char if " " <= char <= "~" else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def single_line(text: str) -> str:
    """Return `text` as one plain line in which the runner finds no workflow command."""
    return plain(text).replace("::", ":\\x3a").replace("##[", "#\\x23[")


def tracked_files(root: Path) -> list[str]:
    """Return tracked repository-relative paths from `git ls-files -z` at checkout `root`."""
    if not root.is_dir():
        raise LockCutoffError(f"{root}: not a directory")
    try:
        probe = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree", "--show-prefix"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        raise LockCutoffError(f"{root}: git rev-parse failed: {err}") from err
    if probe.returncode != 0 or probe.stdout.replace("\r\n", "\n") != "true\n\n":
        raise LockCutoffError(f"{root}: not a git checkout root")
    return _read_ls_files(root)


def _read_ls_files(root: Path) -> list[str]:
    """Run `git ls-files -z` under a deadline and decode bounded UTF-8 paths."""
    try:
        with tempfile.TemporaryFile() as listing:
            subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z"],
                stdout=listing,
                stderr=subprocess.PIPE,
                timeout=GIT_TIMEOUT,
                check=True,
            )
            listing.seek(0)
            raw = listing.read(MAX_TRACKED_BYTES + 1)
    except (OSError, subprocess.SubprocessError) as err:
        raise LockCutoffError(f"{root}: git ls-files failed: {err}") from err
    if len(raw) > MAX_TRACKED_BYTES:
        raise LockCutoffError(f"git ls-files output exceeds {MAX_TRACKED_BYTES} bytes")
    parts = raw.split(b"\0", MAX_TRACKED_FILES + 1)
    if parts and parts[-1] == b"":
        parts.pop()
    if len(parts) > MAX_TRACKED_FILES:
        raise LockCutoffError(f"tracked file count exceeds {MAX_TRACKED_FILES}")
    return _decode_paths(parts)


def _decode_paths(parts: list[bytes]) -> list[str]:
    """Decode NUL-split Git index paths as strict UTF-8."""
    try:
        return [item.decode("utf-8") for item in parts[:MAX_TRACKED_FILES]]
    except UnicodeDecodeError as err:
        raise LockCutoffError("git ls-files returned a non-UTF-8 file path") from err


def read_utf8(root: Path, rel: str, limit: int = MAX_FILE_BYTES) -> str:
    """Read a regular symlink-free UTF-8 file under `root` within `limit` bytes."""
    base = root.resolve()
    path = base / rel
    try:
        mode = path.lstat().st_mode
    except OSError as err:
        raise LockCutoffError(f"{rel}: cannot read file: {err}") from err
    if not stat.S_ISREG(mode) or path.resolve() != path:
        raise LockCutoffError(f"{rel}: expected a regular file without symlinks")
    return _read_bounded_utf8(path, rel, limit)


def _read_bounded_utf8(path: Path, rel: str, limit: int) -> str:
    """Read at most `limit` bytes from `path` and decode as UTF-8."""
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError as err:
        raise LockCutoffError(f"{rel}: cannot read file: {err}") from err
    if len(data) > limit:
        raise LockCutoffError(f"{rel}: exceeds {limit} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise LockCutoffError(f"{rel}: not valid UTF-8") from err


def _classify_configs(names: list[str]) -> tuple[list[str], list[str]]:
    """Partition tracked Renovate configuration names into allowed and refused lists."""
    found_allowed: list[str] = []
    found_refused: list[str] = []
    for name in names[:MAX_TRACKED_FILES]:
        low = name.lower()
        if name in ALLOWED_CONFIGS:
            found_allowed.append(name)
        elif low in REFUSED_LOWER or low in ALLOWED_LOWER:
            found_refused.append(name)
    return found_allowed, found_refused


def select_renovate_config(names: list[str]) -> tuple[str | None, list[str]]:
    """Find the single allowed tracked Renovate config, or return all config problems."""
    found_allowed, found_refused = _classify_configs(names)
    problems = [f"{bad}: unsupported Renovate config" for bad in found_refused]
    all_found = [*found_allowed, *found_refused]
    if not all_found:
        expected = ", ".join(ALLOWED_CONFIGS)
        problems.append(f"no tracked Renovate config (expected one of {expected})")
    elif len(all_found) > 1:
        problems.append(f"multiple Renovate configs tracked: {', '.join(all_found)}")
    if problems:
        return None, problems
    return found_allowed[0], []


def _unique_pairs(name: str, pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON object keys while building a dictionary."""
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise LockCutoffError(f"{name}: duplicate JSON key {key!r}")
        out[key] = value
    return out


def _reject_constant(name: str, token: str) -> object:
    """Reject non-standard JSON numeric constants such as NaN and Infinity."""
    raise LockCutoffError(f"{name}: non-standard JSON constant {token}")


def parse_json_object(name: str, text: str) -> dict[str, object]:
    """Parse strict UTF-8 JSON without duplicate keys or non-standard constants."""
    try:
        loaded = json.loads(
            text,
            object_pairs_hook=lambda pairs: _unique_pairs(name, pairs),
            parse_constant=lambda token: _reject_constant(name, token),
        )
    except LockCutoffError:
        raise
    except (ValueError, RecursionError) as err:
        raise LockCutoffError(f"{name}: invalid JSON: {err}") from err
    if not isinstance(loaded, dict):
        raise LockCutoffError(f"{name}: Renovate config must be a JSON object")
    return loaded


def tables(data: object) -> list[dict]:
    """Return `data` (when a dict) and every mapping inside it, at any depth."""
    out: list[dict] = []
    parts = [data]
    for cursor in range(MAX_NODES):
        if cursor >= len(parts):
            return out
        part = parts[cursor]
        if isinstance(part, dict):
            out.append(part)
            parts.extend(part.values())
        elif isinstance(part, list):
            parts.extend(part)
    raise LockCutoffError(f"configuration exceeds {MAX_NODES} nested values")


def _strings_in(data: object) -> list[str]:
    """Return every string inside `data`, at any depth."""
    out: list[str] = []
    parts = [data]
    for cursor in range(MAX_NODES):
        if cursor >= len(parts):
            return out
        part = parts[cursor]
        if isinstance(part, str):
            out.append(part)
        elif isinstance(part, dict):
            parts.extend(part.values())
        elif isinstance(part, list):
            parts.extend(part)
    raise LockCutoffError(f"configuration exceeds {MAX_NODES} nested values")


def _is_string_list(value: object) -> bool:
    """Return True when `value` is a bounded list containing only strings."""
    if not isinstance(value, list) or len(value) > MAX_EXTENDS:
        return False
    return all(isinstance(item, str) for item in value)


def _may_name_the_preset(entry: str) -> bool:
    """Return True for a reference to `lock-cutoff` and for a template that could become one."""
    return "lock-cutoff" in entry.lower() or "{{" in entry


def _top_extends_status(config_name: str, value: object) -> tuple[bool, list[str]]:
    """Validate top-level `extends` and report whether `ALLOWED_EXTENDS` is present."""
    if not isinstance(value, list):
        return False, [
            f"{config_name}: extends must be a list of strings (allowed form: {ALLOWED_EXTENDS})"
        ]
    if len(value) > MAX_EXTENDS:
        return False, [f"{config_name}: extends exceeds {MAX_EXTENDS} entries"]
    problems: list[str] = []
    exact = 0
    for item in value[:MAX_EXTENDS]:
        if not isinstance(item, str):
            problems.append(
                f"{config_name}: extends entries must be strings (allowed form: {ALLOWED_EXTENDS})"
            )
        elif item == ALLOWED_EXTENDS:
            exact += 1
        elif _may_name_the_preset(item):
            problems.append(
                f"{config_name}: invalid preset {item!r} (allowed form: {ALLOWED_EXTENDS})"
            )
    if exact > 1:
        problems.append(
            f"{config_name}: {ALLOWED_EXTENDS} listed {exact} times "
            f"(allowed form: one entry {ALLOWED_EXTENDS})"
        )
    return exact >= 1, problems


def _nested_extends_problems(config_name: str, config: dict) -> list[str]:
    """Reject a `lock-cutoff` or template string or a non-list value in nested `extends`."""
    problems: list[str] = []
    nested_tables = tables(config)[1:]
    for table in nested_tables[:MAX_NODES]:
        if "extends" not in table:
            continue
        raw = table["extends"]
        for text in _strings_in(raw):
            if _may_name_the_preset(text):
                problems.append(
                    f"{config_name}: nested extends {text!r} is not allowed "
                    f"(allowed form: top-level extends entry {ALLOWED_EXTENDS})"
                )
        if not _is_string_list(raw):
            problems.append(
                f"{config_name}: nested extends must be a list of strings "
                f"(allowed form: {ALLOWED_EXTENDS})"
            )
    return problems


def extends_status(config_name: str, config: dict) -> tuple[bool, list[str]]:
    """Determine whether `config` extends `lock-cutoff` and collect `extends` problems."""
    extended, problems = (
        _top_extends_status(config_name, config["extends"]) if "extends" in config else (False, [])
    )
    problems.extend(_nested_extends_problems(config_name, config))
    return extended, problems


def _regex_matches(names: list[str], entry: str) -> list[str] | None:
    """Return the names a `/^path$/` or `/(^|/)path$/` entry matches, None for another form."""
    found = PATH_REGEX.fullmatch(entry)
    if not found or found[2].endswith(r"\.in"):
        return None
    # Two wildcards in one path segment would let the entry's own match backtrack for long.
    segments = found[2].replace(SEGMENT_WILDCARD, "[").split("/")
    if any(segment.count("[") > 1 for segment in segments):
        return None
    compiled = re.compile(rf"{found[1]}{found[2]}\Z")
    return [name for name in names if compiled.search(name)]


def _literal_matches(names: list[str], entry: str) -> list[str] | None:
    """Return the names a plain path matches in any case, None for another form."""
    if not LITERAL_PATH.fullmatch(entry) or entry.endswith(".in"):
        return None
    if not DOT_SEGMENTS.isdisjoint(entry.split("/")):
        return None
    return [name for name in names if name.lower() == entry.lower()]


def pattern_matches(names: list[str], entry: object) -> list[str]:
    """Return the names one `managerFilePatterns` entry matches, or refuse the entry.

    Renovate compares a plain path without regard to case and rewrites a final `.in` to
    `.txt`, so an entry for the input file is refused. An entry that matches no tracked
    file is refused as well: it is a mistake or a form this check reads differently.
    """
    if not isinstance(entry, str) or len(entry) > MAX_PATTERN_CHARS:
        raise LockCutoffError(
            f"managerFilePatterns entries must be strings of at most {MAX_PATTERN_CHARS} characters"
        )
    find = _regex_matches if entry.startswith("/") else _literal_matches
    matched = find(names[:MAX_TRACKED_FILES], entry)
    if matched is None:
        raise LockCutoffError(f"unsupported file pattern {entry!r} (expected {PATTERN_FORMS})")
    if not matched:
        raise LockCutoffError(f"file pattern {entry!r} matches no tracked file")
    return matched


def _manager_key_problems(config: dict, manager: dict) -> list[str]:
    """Refuse a key that could add a lock file, or a branch with lock files of its own."""
    problems = [
        f"unsupported key {key!r} in pip-compile" for key in manager if key not in MANAGER_KEYS
    ]
    problems.extend(
        f"unsupported top-level key {key!r}" for key in config if key not in CONFIG_KEYS
    )
    if any("pip-compile" in table for table in tables(config)[1:]):
        problems.append("pip-compile is only read at the top level")
    return problems


def lock_files_for_config(
    names: list[str], config: dict, config_name: str = "renovate.json"
) -> tuple[list[str], list[str]]:
    """Match `names` against `pip-compile.managerFilePatterns`, returning `(locks, problems)`."""
    manager = config.get("pip-compile")
    if not isinstance(manager, dict):
        return [], [f"{config_name}: missing pip-compile configuration object"]
    entries = manager.get("managerFilePatterns")
    if not isinstance(entries, list) or not 0 < len(entries) <= MAX_PATTERNS:
        wanted = f"must be a list of 1 to {MAX_PATTERNS} entries"
        return [], [f"{config_name}: pip-compile.managerFilePatterns {wanted}"]
    problems = _manager_key_problems(config, manager)
    matched: set[str] = set()
    for entry in entries[:MAX_PATTERNS]:
        try:
            matched.update(pattern_matches(names, entry))
        except LockCutoffError as err:
            problems.append(str(err))
    locks = [name for name in names[:MAX_TRACKED_FILES] if name in matched]
    problems.extend(
        f"unsupported lock file name {name!r}" for name in locks if not LITERAL_PATH.fullmatch(name)
    )
    return locks, [f"{config_name}: {problem}" for problem in problems]


def refreshed_locks(
    names: list[str], config: dict, config_name: str = "renovate.json"
) -> list[str]:
    """Return tracked files matching `pip-compile.managerFilePatterns`, or raise on error."""
    matched, problems = lock_files_for_config(names, config, config_name)
    if problems:
        raise LockCutoffError("; ".join(problems))
    return matched


def _leading_comments(text: str) -> list[str]:
    """Extract the contiguous leading `#` comment block within `MAX_HEADER_LINES`."""
    raw_lines = text.split("\n", MAX_HEADER_LINES + 1)
    comments: list[str] = []
    for index, raw in enumerate(raw_lines):
        if index == MAX_HEADER_LINES:
            if raw.startswith("#"):
                raise HeaderError(f"header exceeds {MAX_HEADER_LINES} comment lines")
            break
        line = raw.removesuffix("\r")
        if not line.startswith("#"):
            break
        if "\r" in line:
            raise HeaderError("bare carriage return in header")
        comments.append(line)
    return comments


def _extract_command_line(comments: list[str]) -> str:
    """Return the single `#    <command>` line from `comments`, or raise `HeaderError`."""
    commands = [
        (idx, line)
        for idx, line in enumerate(comments[:MAX_HEADER_LINES])
        if line.startswith("#    ")
    ]
    if not commands or commands[0][0] == 0:
        raise HeaderError("no command in the header")
    if len(commands) > 1:
        raise HeaderError("multiple command lines in the header")
    cmd_line = commands[0][1][5:]
    if not cmd_line or cmd_line[0].isspace() or cmd_line.endswith("\\"):
        raise HeaderError("no single-line command in the header")
    return cmd_line


def header_command(text: str) -> list[str]:
    """Return the words of the compile command recorded in a lock file's leading comment block."""
    cmd_line = _extract_command_line(_leading_comments(text))
    if not COMMAND.fullmatch(cmd_line):
        raise HeaderError(
            "malformed command in the header: only plain words with one space between them, "
            "no quotes or escapes"
        )
    return cmd_line.split(" ")


def _flags_named(args: list[str], flag: str) -> list[str]:
    """Return arguments whose option name before `=` equals `flag`."""
    return [arg for arg in args if arg.split("=", 1)[0] == flag]


def refused_options(argv: list[str]) -> list[str]:
    """Return the options of a lock command outside `PLAIN_OPTIONS` and `VALUED_OPTIONS`.

    A value stands behind `=`; behind a space it would read like an input file.
    """
    out: list[str] = []
    for arg in argv[3:]:
        name, joined, _ = arg.partition("=")
        accepted = VALUED_OPTIONS if joined else PLAIN_OPTIONS
        if arg.startswith("-") and name not in accepted:
            out.append(arg)
    return out


def cutoff_problems(argv: list[str]) -> list[str]:
    """Why a lock command could take a release younger than three days.

    Only whole days (`P3D`) count: uv reads other forms too, but one form is enough here.
    """
    if argv[:3] != ["uv", "pip", "compile"]:
        shown = " ".join(argv[:3]) or "<empty>"
        return [f"command must start with 'uv pip compile', got {shown!r}"]
    if "--" in argv:
        return ["the end mark '--' is not supported"]
    cutoffs = _flags_named(argv[3:], "--exclude-newer")
    out = _flags_named(argv[3:], "--exclude-newer-package")
    out += [
        f"option {arg!r} is not on the list of accepted options"
        for arg in refused_options(argv)
        if arg.partition("=")[0] not in CUTOFF_OPTIONS
    ]
    if len(cutoffs) != 1:
        return [*out, f"{len(cutoffs)} cutoffs"]
    found = CUTOFF_ARG.fullmatch(cutoffs[0])
    if not found or int(found[1]) < LOCK_AGE_DAYS:
        out.append(cutoffs[0])
    return out


def _uv_table(name: str, data: object) -> object:
    """Extract `[tool.uv]` when `name` is `pyproject.toml`, else return `data`."""
    if Path(name).name.lower() != "pyproject.toml":
        return data
    tool = data.get("tool", {}) if isinstance(data, dict) else {}
    if not isinstance(tool, dict):
        raise LockCutoffError(f"{name}: tool must be a TOML table")
    uv_data = tool.get("uv", {})
    if not isinstance(uv_data, dict):
        raise LockCutoffError(f"{name}: tool.uv must be a TOML table")
    return uv_data


def uv_cutoffs(name: str, text: str) -> list[str]:
    """Return `exclude-newer*` keys set in `uv.toml` or `[tool.uv]` of `pyproject.toml`."""
    try:
        loaded = tomllib.loads(text)
    except (ValueError, RecursionError) as err:
        raise LockCutoffError(f"{name}: invalid TOML: {err}") from err
    uv_data = _uv_table(name, loaded)
    found: list[str] = []
    for table in tables(uv_data):
        for key in table:
            if str(key).startswith("exclude-newer"):
                found.append(str(key))
    return found


def _format_prefixed_error(name: str, err: Exception) -> str:
    """Ensure `err` begins with `<name>: ` without duplicating an existing prefix."""
    text = str(err)
    return text if text.startswith(f"{name}:") else f"{name}: {text}"


def _toml_problems(root: Path, names: list[str]) -> list[str]:
    """Check every tracked `uv.toml` and `pyproject.toml` for readability and `exclude-newer*`."""
    problems: list[str] = []
    for name in names[:MAX_TRACKED_FILES]:
        if Path(name).name.lower() not in {"uv.toml", "pyproject.toml"}:
            continue
        try:
            keys = uv_cutoffs(name, read_utf8(root, name))
        except LockCutoffError as err:
            problems.append(_format_prefixed_error(name, err))
            continue
        for key in keys:
            problems.append(f"{name}: unexpected uv cutoff key {key!r}")
    return problems


def _env_block_problems(config_name: str, env_block: object) -> list[str]:
    """Validate one `env` block in a Renovate configuration."""
    if not isinstance(env_block, dict):
        return [f"{config_name}: env must be a JSON object"]
    return [
        f"{config_name}: env sets {name!r}"
        for name in env_block
        if str(name).upper().startswith("UV_")
    ]


def env_problems(config_name: str, config: dict) -> list[str]:
    """Reject any `env` mapping in `config` that sets a `UV_*` variable.

    uv reads every option from such a variable as well, a second configuration file included.
    """
    problems: list[str] = []
    pending: list[object] = [config]
    for cursor in range(MAX_NODES):
        if cursor >= len(pending):
            return problems
        node = pending[cursor]
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "env":
                    problems.extend(_env_block_problems(config_name, value))
                else:
                    pending.append(value)
        elif isinstance(node, list):
            pending.extend(node)
    raise LockCutoffError(f"{config_name}: configuration exceeds {MAX_NODES} nested values")


def _accepted_cutoff(argv: list[str]) -> str:
    """Extract the verified `--exclude-newer=P<n>D` option from `argv`."""
    return next(arg for arg in argv[3:] if arg.startswith("--exclude-newer=P"))


def _lock_problems(root: Path, locks: list[str]) -> tuple[list[str], list[str]]:
    """Check every matched lock file, returning `(summaries, problems)`."""
    summaries: list[str] = []
    problems: list[str] = []
    for name in locks[:MAX_TRACKED_FILES]:
        try:
            argv = header_command(read_utf8(root, name))
        except LockCutoffError as err:
            problems.append(_format_prefixed_error(name, err))
            continue
        bad = cutoff_problems(argv)
        if bad:
            problems.extend(f"{name}: {item} ({CUTOFF_HINT})" for item in bad)
        else:
            summaries.append(f"{name}: {_accepted_cutoff(argv)}")
    return summaries, problems


def _extended_problems(
    root: Path, names: list[str], config_name: str, config: dict, ext_problems: list[str]
) -> tuple[list[str], list[str]]:
    """Run all lock, TOML, and `env` checks for a repository extending `lock-cutoff.json`."""
    problems = list(ext_problems)
    locks, pattern_problems = lock_files_for_config(names, config, config_name)
    problems.extend(pattern_problems)
    summaries, lock_errs = _lock_problems(root, locks)
    problems.extend(lock_errs)
    problems.extend(_toml_problems(root, names))
    try:
        problems.extend(env_problems(config_name, config))
    except LockCutoffError as err:
        problems.append(str(err))
    return ([] if problems else summaries), problems


def check_repository(root: Path) -> tuple[list[str], list[str]]:
    """Validate `root` against the lock-cutoff contract, returning `(ok_lines, problems)`."""
    try:
        names = tracked_files(root)
    except LockCutoffError as err:
        return [], [str(err)]
    config_name, config_problems = select_renovate_config(names)
    if config_problems or config_name is None:
        return [], config_problems
    try:
        config = parse_json_object(config_name, read_utf8(root, config_name))
        extended, ext_problems = extends_status(config_name, config)
    except LockCutoffError as err:
        return [], [_format_prefixed_error(config_name, err)]
    if not extended:
        return ([], ext_problems) if ext_problems else ([NOT_EXTENDED], [])
    return _extended_problems(root, names, config_name, config, ext_problems)


def report_problems(problems: list[str]) -> None:
    """Write every problem to stderr (one per line) and as an escaped `::error` command."""
    shown = problems[:MAX_PROBLEMS]
    if len(problems) > len(shown):
        shown.append(f"{len(problems) - len(shown)} more problems not shown")
    for problem in shown:
        sys.stderr.write(f"{single_line(problem)}\n")
        message = plain(escape_workflow_command(problem))
        sys.stdout.write(f"::error title=Lock cutoff::{message}\n")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `actions/lock-cutoff/lock_cutoff.py`."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) > 1:
        report_problems([f"usage: lock_cutoff.py [WORKSPACE] (got {len(args)} arguments)"])
        return 1
    target = args[0] if args else "."
    if not target:
        report_problems(["workspace path must not be empty"])
        return 1
    summaries, problems = check_repository(Path(target))
    if problems:
        report_problems(problems)
        return 1
    for line in summaries[:MAX_TRACKED_FILES]:
        sys.stdout.write(f"{single_line(line)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
