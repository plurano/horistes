# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Compare recorded Renovate defaults with literal option declarations in index.ts.

    renovate_defaults.py check <fixture> <index.ts>

Read the TypeScript as data. Only direct fields with literal values count.
A missing or unrecognised value is drift, even if a nested object matches.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

MAX_BYTES = 1_048_576
MAX_FACTS = 100
# Keep quoted text opaque, including braces and comment markers in descriptions.
TOKEN = re.compile(
    r"""//[^\r\n]*|/\*.*?\*/|/\*|'(?:\\.|[^'\\\r\n])*'|"(?:\\.|[^"\\\r\n])*"|"""
    r"""`(?:\\.|[^`\\])*`|\w+|\S""",
    re.DOTALL,
)
OPEN = {"}": "{", "]": "[", ")": "("}
UNTERMINATED = {"/*": "block comment", "'": "string", '"': "string", "`": "template literal"}


@dataclass
class ObjectLiteral:
    """Keep the literal name available even when other keys are dynamic."""

    properties: dict
    dynamic: bool


def read(path: Path) -> str:
    """Bound the input and therefore the number of tokens and fields scanned."""
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{path} exceeds {MAX_BYTES} bytes")
    return data.decode("utf-8")


def literal(token: object) -> object:
    """Accept only a nested object, a boolean or a quoted string."""
    if isinstance(token, ObjectLiteral):
        return None if token.dynamic else token.properties
    if isinstance(token, str):
        if token.startswith(("'", '"')):
            return token[1:-1]
        if token in ("true", "false"):
            return token == "true"
    return None


def entries(tokens: list) -> Iterator[list]:
    """Split collapsed tokens at direct commas, allowing one trailing comma."""
    start = 0
    for end in range(len(tokens)):
        if tokens[end] == ",":
            yield tokens[start:end]
            start = end + 1
    if start < len(tokens):
        yield tokens[start:]


def fields(tokens: list) -> ObjectLiteral:
    """Read direct properties and flag keys that could override literal fields."""
    result = {}
    dynamic = False
    for entry in entries(tokens):
        if len(entry) < 3 or entry[1] != ":" or not isinstance(entry[0], str):
            dynamic = True
            continue
        key = entry[0].strip("'\"")
        result[key] = literal(entry[2]) if len(entry) == 3 and key not in result else None
    return ObjectLiteral(result, dynamic)


def close_group(stack: list[tuple[str, list]], token: str) -> None:
    """Collapse a balanced group into one token in its enclosing scope."""
    if stack[-1][0] != OPEN[token]:
        raise ValueError("unbalanced TypeScript delimiters")
    _, items = stack.pop()
    value = fields(items) if token == "}" else items if token == "]" else None
    stack[-1][1].append(value)


def top_level(source: str) -> list:
    """Tokenize the whole file, preserving scope and rejecting unfinished tokens."""
    stack: list[tuple[str, list]] = [("", [])]
    for match in islice(TOKEN.finditer(source), MAX_BYTES):
        token = match.group()
        if token in UNTERMINATED:
            raise ValueError(f"unterminated {UNTERMINATED[token]}")
        if token.startswith(("//", "/*")):
            continue
        if token in OPEN.values():
            stack.append((token, []))
        elif token in OPEN:
            close_group(stack, token)
        else:
            stack[-1][1].append(token)
    if len(stack) != 1:
        raise ValueError("incomplete TypeScript declaration")
    return stack[0][1]


def options_array(tokens: list) -> list:
    """Require a single top-level array initializer, optionally typed as upstream."""
    starts = [i + 2 for i in range(len(tokens)) if tokens[i : i + 2] == ["const", "options"]]
    if len(starts) != 1:
        raise ValueError("expected exactly one top-level const options array")
    start = starts[0]
    annotation = [":", "Readonly", "<", "RenovateOptions", ">", []]
    if tokens[start : start + len(annotation)] == annotation:
        start += len(annotation)
    if (
        start + 1 >= len(tokens)
        or tokens[start] != "="
        or not isinstance(tokens[start + 1], list)
        or tokens[start + 2 : start + 3] not in ([], [";"])
    ):
        raise ValueError("expected a direct array literal for const options")
    return tokens[start + 1]


def options(source: str, recorded: set[str]) -> tuple[dict, set[str]]:
    """Collect recorded names only from direct object elements of const options."""
    defaults = {}
    duplicates = set()
    for entry in entries(options_array(top_level(source))):
        if len(entry) != 1 or not isinstance(entry[0], ObjectLiteral):
            raise ValueError("non-object element in const options")
        option = entry[0]
        name = option.properties.get("name")
        if isinstance(name, str) and name not in recorded:
            continue
        if option.dynamic:
            label = name if isinstance(name, str) else "unnamed option"
            raise ValueError(f"{label}: spread or computed property")
        if not isinstance(name, str):
            continue
        if name in defaults:
            duplicates.add(name)
        defaults[name] = option.properties.get("default")
    return defaults, duplicates


def location(fixture: dict, path: str, fact: dict) -> str:
    """Require a source reference even when the upstream value still matches."""
    for key in ("version", "file"):
        if not isinstance(fixture.get(key), str) or not fixture[key].strip():
            raise ValueError(f"missing source {key}")
    line = fact.get("line")
    if type(line) is not int or line < 1:
        raise ValueError(f"{path}: expected a positive source line")
    return f"{fixture['version']}/{fixture['file']}:{line}"


def option_value(defaults: dict, path: str) -> object:
    """Resolve a scalar option or a direct field of an update-type default."""
    name, _, field = path.partition(".")
    default = defaults.get(name)
    if not field:
        return default
    return default.get(field) if isinstance(default, dict) else None


def check(fixture: dict, source: str) -> int:
    """Report each missing or different fact with its recorded source location."""
    facts = fixture["facts"]
    if not isinstance(facts, dict) or not 1 <= len(facts) <= MAX_FACTS:
        raise ValueError(f"expected 1 to {MAX_FACTS} facts")
    defaults, duplicates = options(source, {path.partition(".")[0] for path in facts})
    failed = False
    for path, fact in facts.items():
        if not isinstance(fact, dict) or not isinstance(fact.get("value"), (bool, str)):
            raise ValueError(f"{path}: expected a boolean or string value")
        origin = location(fixture, path, fact)
        if path.partition(".")[0] in duplicates:
            sys.stderr.write(f"{path}: duplicate option declaration ({origin})\n")
            failed = True
            continue
        actual = option_value(defaults, path)
        if actual is None or actual != fact["value"]:
            found = repr(actual) if isinstance(actual, (str, bool)) else "missing or nonliteral"
            sys.stderr.write(f"{path}: expected {fact['value']!r} ({origin}), got {found}\n")
            failed = True
    return int(failed)


def main() -> int:
    """Exit 0 for agreement, 1 for drift and 2 for unreadable inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check"])
    parser.add_argument("fixture", type=Path)
    parser.add_argument("index", type=Path)
    args = parser.parse_args()
    try:
        return check(json.loads(read(args.fixture)), read(args.index))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
