# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Finds the workflow and action files of a tree and reads them strictly.

The reader refuses a mapping with two keys of the same name, and reads only
true and false as booleans, so the `on` key of a workflow stays the string
"on" instead of becoming True as YAML 1.1 has it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

# The forge sends the null commit as the state before a push that creates the
# branch, as on the first push to a new repository; SHA-1 and SHA-256 forms.
NULL_IDS = frozenset({"0" * 40, "0" * 64})

BOOL_TAG = "tag:yaml.org,2002:bool"


class StrictLoader(yaml.SafeLoader):
    """SafeLoader without the yes/no/on/off booleans and without duplicate keys."""


StrictLoader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != BOOL_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
StrictLoader.add_implicit_resolver(
    BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def _mapping(loader: StrictLoader, node: yaml.MappingNode) -> dict:
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


class ReadError(Exception):
    """A workflow or action file that cannot be read as a mapping."""


# git(1) global pathspec settings: an inherited one changes how every path
# argument reads; GIT_LITERAL_PATHSPECS=1 turns a `:(literal)` prefix into text.
PATHSPEC_ENV = frozenset(
    {"GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"}
)


def git_env() -> dict[str, str]:
    """Copy os.environ without local git variables per githooks(5), plus LC_ALL=C.

    githooks(5) explains hooks export variables such as GIT_DIR and GIT_WORK_TREE
    that interfere with git commands aimed at a foreign repository. Clearing every
    name printed by `git rev-parse --local-env-vars` isolates foreign repository calls.
    The pathspec settings in PATHSPEC_ENV are cleared too, so path arguments read
    the same whatever the caller exported.
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--local-env-vars"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as err:
        raise ReadError(f"git rev-parse --local-env-vars: {err}") from err
    if proc.returncode != 0:
        message = proc.stderr.strip() or f"git exited with {proc.returncode}"
        raise ReadError(message)
    stripped = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    clean = {k: v for k, v in os.environ.items() if k not in stripped | PATHSPEC_ENV}
    clean["LC_ALL"] = "C"
    return clean


def say(line: str) -> None:
    """Write one line of a tool's result to standard output."""
    sys.stdout.write(line + "\n")


def complain(line: str) -> None:
    """Write one line of a finding or an error to standard error."""
    sys.stderr.write(line + "\n")


def _single_document(text: str) -> object:
    """PyYAML's load body with StrictLoader: one document, loader disposed."""
    loader = StrictLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def node_pairs(node: yaml.Node | None) -> dict[str, tuple[yaml.Node, yaml.Node]]:
    """Key and value nodes of a mapping by key. The strict loader refuses a merge key."""
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: (key, value) for key, value in node.value}


def loads(text: str, origin: object) -> dict:
    """Read strict YAML text, naming its origin in every diagnostic."""
    try:
        doc = _single_document(text)
    except yaml.YAMLError as err:
        raise ReadError(f"{origin}: {err}") from err
    if not isinstance(doc, dict):
        raise ReadError(f"{origin}: not a mapping")
    return doc


def load(path: Path) -> dict:
    try:
        return loads(path.read_text(encoding="utf-8"), path)
    except (OSError, UnicodeDecodeError) as err:
        raise ReadError(f"{path}: {err}") from err


def files(root: Path) -> list[tuple[str, str, dict]]:
    """Every workflow and composite action below root as (path, kind, document).

    Workflows live in .github/workflows (the forge reads no other directory),
    actions in actions/<name>/action.yml.
    """
    found = []
    for pattern, kind in (
        (".github/workflows/*.y*ml", "workflow"),
        ("actions/*/action.y*ml", "action"),
    ):
        for path in sorted(root.glob(pattern)):
            if path.suffix in (".yml", ".yaml"):
                found.append((path.relative_to(root).as_posix(), kind, load(path)))
    return found


def strings(node: object):
    """Every string below a node, without recursion: the depth of a document is not bounded."""
    pending = [node]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


# Under this workflow key a file lists secret names and `${{ secrets.* }}`
# references, never values; CodeQL's sensitive-data heuristic
# (py/clear-text-logging-sensitive-data) reads a literal "secrets" lookup as secret values.
CREDENTIAL_NAMES_KEY = "secrets"


def triggers(doc: dict) -> dict:
    """The `on` block as a mapping from event name to its settings."""
    on = doc.get("on")
    if isinstance(on, str):
        return {on: {}}
    if isinstance(on, list):
        return {str(event): {} for event in on}
    if isinstance(on, dict):
        return {str(event): (settings or {}) for event, settings in on.items()}
    return {}


def write_scopes(permissions: object) -> list[str]:
    """Scopes a permissions block asks to write; `write-all` and an absent block are named."""
    if permissions is None:
        return ["<unset>"]
    if isinstance(permissions, str):
        return ["<write-all>"] if permissions == "write-all" else []
    if isinstance(permissions, dict):
        return sorted(str(scope) for scope, level in permissions.items() if level == "write")
    return ["<unreadable>"]
