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
from pathlib import Path

MAX_BYTES = 1_048_576
MAX_FACTS = 100
# Keep quoted text opaque, including braces and comment markers in descriptions.
TOKEN = re.compile(
    r"""//[^\r\n]*|/\*.*?\*/|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|"""
    r"""`(?:\\.|[^`\\])*`|\w+|\S""",
    re.DOTALL,
)
OPEN = {"}": "{", "]": "[", ")": "("}


def read(path: Path) -> str:
    """Bound the input and therefore the number of tokens and fields scanned."""
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{path} exceeds {MAX_BYTES} bytes")
    return data.decode("utf-8")


def literal(token: object) -> object:
    """Accept only a nested object, a boolean or a quoted string."""
    if isinstance(token, dict):
        return token
    if isinstance(token, str):
        if token.startswith(("'", '"')):
            return token[1:-1]
        if token in ("true", "false"):
            return token == "true"
    return None


def fields(tokens: list) -> dict:
    """Read comma-separated properties after nested groups have become single tokens."""
    result = {}
    start = 0
    for end, token in enumerate([*tokens, ","]):
        if token != ",":
            continue
        entry = tokens[start:end]
        start = end + 1
        if not entry:
            continue
        # A spread or computed property can override any preceding field.
        if len(entry) < 3 or entry[1] != ":" or not isinstance(entry[0], str):
            return {}
        key = entry[0].strip("'\"")
        result[key] = literal(entry[2]) if len(entry) == 3 and key not in result else None
    return result


def close_group(stack: list[tuple[str, list]], token: str, defaults: dict) -> None:
    """Keep option declarations at file or array level separate from nested examples."""
    if not stack or stack[-1][0] != OPEN[token]:
        raise ValueError("unbalanced TypeScript delimiters")
    _, items = stack.pop()
    value = fields(items) if token == "}" else None
    if value and (not stack or len(stack) == 1 and stack[0][0] == "["):
        name = value.get("name")
        if isinstance(name, str):
            defaults[name] = value.get("default") if name not in defaults else None
    if stack:
        stack[-1][1].append(value)


def options(source: str) -> dict:
    """Collapse balanced groups iteratively and collect outer option objects."""
    defaults = {}
    stack: list[tuple[str, list]] = []
    for match in TOKEN.finditer(source):
        token = match.group()
        if token.startswith(("//", "/*")):
            continue
        if token in OPEN.values():
            stack.append((token, []))
        elif token in OPEN:
            close_group(stack, token, defaults)
        elif stack:
            stack[-1][1].append(token)
    if stack:
        raise ValueError("incomplete TypeScript declaration")
    return defaults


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
    defaults = options(source)
    failed = False
    for path, fact in facts.items():
        if not isinstance(fact, dict) or not isinstance(fact.get("value"), (bool, str)):
            raise ValueError(f"{path}: expected a boolean or string value")
        origin = location(fixture, path, fact)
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
