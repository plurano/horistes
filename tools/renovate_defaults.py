# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Compare recorded defaults with the schema shipped in Renovate's npm package.

renovate_defaults.py check <fixture> <renovate-schema.json>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
MAX_FACTS = 100


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    """Reject ambiguous JSON before a later key can silently replace a default."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def reject_constant(token: str) -> None:
    """Reject nonstandard numbers accepted by the Python decoder."""
    raise ValueError(f"{token} is not JSON")


def read(path: Path) -> object:
    """Bound each UTF-8 input before decoding it as JSON."""
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{path} exceeds {MAX_BYTES} bytes")
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant
        )
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{path}: {error}") from error


def recorded_facts(fixture: object) -> dict:
    """Require the package source and a bounded, nonempty set of facts."""
    if not isinstance(fixture, dict):
        raise ValueError("expected a fixture object")
    for key in ("version", "package", "file"):
        if not isinstance(fixture.get(key), str) or not fixture[key].strip():
            raise ValueError(f"missing source {key}")
    facts = fixture.get("facts")
    if not isinstance(facts, dict) or not 1 <= len(facts) <= MAX_FACTS:
        raise ValueError(f"expected 1 to {MAX_FACTS} facts")
    return facts


def schema_path(name: str, fact: object) -> str:
    """Tie each fact to its own default or one direct field of that default."""
    if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?", name):
        raise ValueError(f"invalid fact name {name!r}")
    if not isinstance(fact, dict) or not isinstance(fact.get("value"), (bool, str)):
        raise ValueError(f"{name}: expected a boolean or string value")
    option, dot, field = name.partition(".")
    path = f"definitions.{option}.default{dot}{field}"
    if fact.get("path") != path:
        raise ValueError(f"{name}: expected schema path {path}")
    return path


def check(fixture: object, schema: object) -> int:
    """Report all missing or changed defaults by fact and schema path."""
    if not isinstance(schema, dict) or not isinstance(schema.get("definitions"), dict):
        raise ValueError("expected a schema with a definitions object")
    failed = False
    for name, fact in recorded_facts(fixture).items():
        path = schema_path(name, fact)
        actual: object = schema
        for key in path.split(".", 3):
            actual = actual.get(key) if isinstance(actual, dict) else None
        expected = fact["value"]
        if type(actual) is not type(expected) or actual != expected:
            found = (
                repr(actual) if isinstance(actual, (str, int, float)) else "missing or nonliteral"
            )
            sys.stderr.write(f"{name}: expected {expected!r} at {path}, got {found}\n")
            failed = True
    return int(failed)


def main() -> int:
    """Exit 0 for agreement, 1 for drift and 2 for unreadable or malformed inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check"])
    parser.add_argument("fixture", type=Path)
    parser.add_argument("schema", type=Path)
    args = parser.parse_args()
    try:
        return check(read(args.fixture), read(args.schema))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
