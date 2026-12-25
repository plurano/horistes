# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Compare the preset's list of outside forks with the public repositories on the forge.

preset_forks.py check <default.json>

The shared preset gives releases of the own organisations no waiting time. A fork of an
outside project is not an own release, so a rule names each of them and keeps the wait
(ADR-0054). A new fork is missing there until somebody adds it; this check names it.
Only public repositories are read, and a fork of an own repository needs no entry.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import forge

OWN = "Own GitHub releases "
FORKS = "Forks of outside projects "
OWNERS = re.compile(r"/\^\(([a-z0-9-]+(?:\|[a-z0-9-]+)*)\)\\//i")
FORMS = ("{}", "github.com/{}", "ghcr.io/{}")
MAX_OWNERS = 50


def names(preset: dict, start: str) -> list[str]:
    """The one package pattern of each rule whose description starts with `start`."""
    found = [r for r in preset["packageRules"] if str(r.get("description")).startswith(start)]
    patterns = [rule.get("matchPackageNames") for rule in found]
    if not found or any(not isinstance(p, list) or len(p) != 1 for p in patterns):
        raise ValueError(f"no rule '{start}...' with one package pattern")
    return [pattern[0] for pattern in patterns]


def own_organisations(preset: dict) -> list[str]:
    """The organisations whose releases skip the waiting time."""
    match = OWNERS.fullmatch(names(preset, OWN)[0])
    if match is None:
        raise ValueError(f"the rule '{OWN}...' is no plain list of organisations")
    owners = match[1].split("|")
    if len(owners) > MAX_OWNERS:
        raise ValueError(f"more than {MAX_OWNERS} organisations")
    return owners


def fork_patterns(preset: dict) -> list[re.Pattern]:
    """The patterns of every rule that names the forks."""
    patterns = []
    for text in names(preset, FORKS):
        if not (text.startswith("/") and text.endswith("/i")):
            raise ValueError(f"the rule '{FORKS}...' holds no expression with the flag i")
        patterns.append(re.compile(text[1:-2], re.IGNORECASE))
    return patterns


def outside_parent(name: str, owners: list[str]) -> str:
    """The project a fork comes from, or "" when that is an own one."""
    answer = forge.api(f"repos/{name}")
    parent = answer.get("parent") if isinstance(answer, dict) else None
    full = parent.get("full_name") if isinstance(parent, dict) else None
    if not isinstance(full, str) or "/" not in full:
        raise ValueError(f"the forge names no parent of the fork {name}")
    return "" if full.split("/")[0].lower() in owners else full


def check(preset: dict) -> int:
    """Name every public fork of an outside project that a fork rule does not match."""
    owners, patterns = own_organisations(preset), fork_patterns(preset)
    missing = seen = 0
    for owner in owners:
        for row in forge.paged(f"users/{owner}/repos?type=owner", None):
            if row.get("fork") is not True or row.get("private") is not False:
                continue
            seen += 1
            name = str(row.get("full_name"))
            if all(p.search(form.format(name)) for p in patterns for form in FORMS):
                continue
            parent = outside_parent(name, owners)
            if parent:
                missing += 1
                sys.stderr.write(f"{name}: fork of {parent}, missing in a fork rule\n")
    sys.stdout.write(f"{seen} public forks read, {missing} missing\n")
    return int(missing > 0)


def main() -> int:
    """Exit 0 when every fork is listed, 1 for a missing one, 2 when nothing could be judged."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check"])
    parser.add_argument("preset", type=Path)
    args = parser.parse_args()
    try:
        return check(json.loads(args.preset.read_text(encoding="utf-8")))
    except (forge.ForgeError, OSError, ValueError, KeyError, AttributeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
