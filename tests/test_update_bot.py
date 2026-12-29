# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Update bot: what `renovate.json` promises holds in the files it reads.

Renovate reads the compile command in `requirements/tools.txt`, the release
comment above the licence image and the tool pins in workflows and the
Makefile. The manager list keeps it away from files the Praetor engine writes.

`default.json` is the preset other repositories extend. It holds what is the
same in every repository, including managers for bare tool versions paired
with archive checksums. `renovate.json` adds this repository's own managers
for tagged releases. `settings-sync.json` is a second preset, for a
repository whose toolchain file is held equal to a source elsewhere: it
switches the managers of such files off and holds nothing else.
`lock-cutoff.json` waives the release age on `pip-compile` lock refreshes for
a repository whose `uv pip compile` command sets `--exclude-newer=P3D` or
more, held by `actions/lock-cutoff`. No test asks a forge or starts the bot;
a planted case shows what each check refuses.
"""

from __future__ import annotations

import ast
import copy
import json
import re
import shlex
import sys
import tomllib
from pathlib import Path

import osv_locks
import pytest
from conftest import ROOT, TRAIN_BOT
from renovate_defaults import MAX_FACTS
from test_lock_cutoff import LOCK_REFRESH_RULE, preset_problems
from test_name import tracked

sys.path.insert(0, str(ROOT / "actions/lock-cutoff"))
import lock_cutoff
from lock_cutoff import (
    HeaderError,
    LockCutoffError,
    cutoff_problems,
    header_command,
    refreshed_locks,
    tables,
    uv_cutoffs,
)

CONFIG = json.loads((ROOT / "renovate.json").read_text(encoding="utf-8"))
PRESET = json.loads((ROOT / "default.json").read_text(encoding="utf-8"))
LOCK_CUTOFF = json.loads((ROOT / "lock-cutoff.json").read_text(encoding="utf-8"))
PRESET_MANAGERS = PRESET.get("customManagers", [])
ENGINE_PIN = "praetor-workflow-engine-pin"
# The managers of tool versions paired with an archive checksum (ADR-0131).
TOOL_MANAGERS = [m for m in PRESET_MANAGERS if m["depNameTemplate"] != ENGINE_PIN]
# The files every adopter's engine writes and the update bot reads (ADR-0142).
ENGINE_FILES = [".devcontainer/devcontainer.json", ".devcontainer/Dockerfile.praetor"]
PR_TEMPLATE = (ROOT / ".github/pull_request_template.md").read_text(encoding="utf-8")
PR_HEADINGS = re.findall(r"^## .+$", PR_TEMPLATE, re.MULTILINE)
PR_CHECKBOX = re.compile(r"^- \[ \] [^\n]+(?:\n[ \t]+[^\n]+)*", re.MULTILINE)
PR_CHECKLIST = PR_CHECKBOX.findall(PR_TEMPLATE)
# The section CodeRabbit's Description check reads.
DESCRIPTION = "## Description"
# CommonMark 0.31.2 section 4.2: up to three spaces of indentation, then 1-6 `#`
# followed by a space, a tab or the end of the line.
MD_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
# Markdown hides a comment left open to the end of the text as well.
HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
PLANTED_PRESET = "tests/fixtures/update-bot/planted-preset.json"
DEFAULTS_FILE = ROOT / "tests/fixtures/update-bot/renovate-defaults.json"
RENOVATE_FACTS = json.loads(DEFAULTS_FILE.read_text(encoding="utf-8"))["facts"]
SYNCED = json.loads((ROOT / "settings-sync.json").read_text(encoding="utf-8"))
PLANTED_SYNCED = "tests/fixtures/update-bot/planted-settings-sync.json"
# Without a file name Renovate reads `default.json` of the named repository.
REFERENCE = "github>plurano/horistes"
LOCK_CUTOFF_REFERENCE = f"{REFERENCE}:lock-cutoff"
DIGEST_NOTE_PHRASES = ("digest", "no release age", "re-pushed tag", "fork")

# Allow-lists keep repository-specific settings out of the shared preset.
SHARED = {
    "$schema",
    "description",
    "extends",
    "minimumReleaseAge",
    "minimumReleaseAgePackageManagerSync",
    "osvVulnerabilityAlerts",
    "vulnerabilityAlerts",
    "gomod",
    "automerge",
    "platformAutomerge",
    "internalChecksFilter",
    "gitIgnoredAuthors",
    "postUpdateOptions",
    "prHeader",
    "packageRules",
    "customManagers",
}
MANAGER = {
    "customType",
    "description",
    "managerFilePatterns",
    "matchStrings",
    "datasourceTemplate",
    "depNameTemplate",
    "extractVersionTemplate",
    "currentValueTemplate",
    "packageNameTemplate",
}
RULE = {
    "description",
    "matchManagers",
    "matchDepTypes",
    "enabled",
    "matchDatasources",
    "matchUpdateTypes",
    "matchPackageNames",
    "minimumReleaseAge",
    "prBodyNotes",
    # Shared batching and the later own-release exceptions belong in the preset.
    "groupName",
    "groupSlug",
    "schedule",
    "updateNotScheduled",
    # The bot merges what waited its age and passed the checks (ADR-0140).
    "automerge",
}
# The fleet organisations whose own releases wait for no release age.
ORGS = (
    "lusoris",
    "cordanallm",
    "golusoris",
    "vmafx",
    "tekmora",
    "plurano",
    "vidiko",
    "jellysin",
    "goph-arr",
)
# Forks of outside projects hosted in those organisations that keep the
# three-day waiting time.
FORKS = (
    "lusoris/llama-swap",
    "lusoris/controller-tools",
    "lusoris/hindsight",
    "lusoris/Vulkan-ValidationLayers",
    "lusoris/helm-charts",
    "lusoris/paperclip",
    "lusoris/model_server",
    "lusoris/paperclip-aperture",
    "VMAFx/netflix-vmaf-contributions",
)
# A fix of a known vulnerability waits for no release age (ADR-0050) and carries
# the label the merge train serves first (ADR-0060); the block holds nothing else.
SECURITY_LABEL = "security"
# Renovate's default (`auto`) rebases only a conflicted branch unless it automerges
# or reads a required up-to-date branch; a linear-history ruleset is neither, and the
# train never updates there (ADR-0044), so the fix would wait for a person.
REBASE = "behind-base-branch"
VULNERABILITY = {"minimumReleaseAge": None, "addLabels": [SECURITY_LABEL], "rebaseWhen": REBASE}
# go.mod holds no locked version, so the block's default `update-lockfile` drops
# a fix of a pseudo-version requirement with the skip reason `invalid-value`;
# `auto` lets the fix move the requirement (ADR-0120). Renovate merges the
# gomod setting onto the top-level block for Go modules alone.
# The validator warns about it in this file, not in a repository that extends the
# preset; the README preset check takes out exactly this value before validating.
GO_VULNERABILITY = {"vulnerabilityAlerts": {"rangeStrategy": "auto"}}
# Renovate 44 runs `go mod tidy` after a gomod update only with this option
# (lib/modules/manager/gomod/artifacts.ts); without it a go.sum misses the hash
# of a newly needed module.
TIDY = "gomodTidy"
# Both files name their schema. Renovate appends repository entries to mergeable
# lists (https://docs.renovatebot.com/configuration-options/#custommanagers).
APPENDED = {"$schema", "extends", "packageRules", "customManagers"}
# Keys a repository replaces with its own value; the same value in both files is still refused.
REPLACED = {"prHeader"}
COMMAND_CHECKLIST_ITEMS = (
    "- [ ] Local verification passed: `make verify-all`",
    "- [ ] Agent contexts in sync: `standardsctl compile-context --verify`",
)
# The settings-sync preset: the managers it switches off, and the one block
# such a manager may hold. Allow-lists again: a misspelt manager is an unknown
# key here, and a block that does more than switch off is refused.
HELD = {"rust-toolchain"}
SWITCH = {"enabled": False}
TOOLS = "requirements/tools.txt"
LICENCE = ".github/workflows/licence.yml"
# The release the update bot last wrote into the licence workflow. The planted
# lines below are built from it, so a release update keeps them valid.
(PINNED_RELEASE,) = re.findall(
    r"^ +# release (\d+\.\d+\.\d+)$",
    (ROOT / LICENCE).read_text(encoding="utf-8"),
    flags=re.MULTILINE,
)
GATE = ".github/workflows/ci.yml"
SECRET_SCAN = ".github/workflows/secret-scan.yml"
WORKFLOW_CHECK = ".github/workflows/workflow-check.yml"
MAKEFILE = "Makefile"
ACTIONLINT_SHA = "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"
GITLEAKS_SHA = "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"

# The options Renovate 44 accepts in a `uv pip compile` header (its
# pip-compile manager, `common.ts`); it refuses the update on any other.
# An allow-list on purpose: a new option fails here before it fails there.
PLAIN = {
    "--no-strip-extras",
    "--universal",
    "-v",
    "--generate-hashes",
    "--emit-index-url",
    "--index-url",
    "--all-extras",
}
VALUED = {
    "--constraints",
    "--constraint",
    "--python-version",
    "--no-emit-package",
    "--prerelease",
    "--format",
    "--resolution",
    "--fork-strategy",
    "--exclude-newer",
    "--exclude-newer-package",
    "--group",
    "--override",
    "--overrides",
    "--output-file",
    "--extra",
    "--extra-index-url",
}


def refused(argv: list[str]) -> list[str]:
    """The arguments of a header command Renovate would stop on."""
    out = []
    for arg in argv[3:]:
        if not arg.startswith("-"):
            continue
        name, joined, _ = arg.partition("=")
        if name in VALUED and joined:
            continue
        if name in PLAIN and not joined:
            continue
        out.append(arg)
    return out


def age_changes(config: dict) -> list[dict]:
    """The parts of one repository's configuration that set a release age."""
    return [
        {key: value for key, value in table.items() if key != "description"}
        for table in tables(config)
        if any(key.startswith("minimumReleaseAge") for key in table)
    ]


def nested_presets(config: dict) -> list[object]:
    """The presets a configuration pulls in below its top level, where a release age can hide."""
    return [table["extends"] for table in tables(config)[1:] if "extends" in table]


def outside_the_preset(preset: dict) -> list[str]:
    """The keys of a preset that belong to one repository."""
    out = sorted(set(preset) - SHARED)
    for number, rule in enumerate(preset.get("packageRules", [])):
        # A file name belongs to one repository, except for the files the engine writes in each.
        shared = RULE | {"matchFileNames"} if rule.get("matchFileNames") == ENGINE_FILES else RULE
        out += [f"packageRules[{number}].{key}" for key in sorted(set(rule) - shared)]
    managers = preset.get("customManagers", [])
    assert len(managers) <= MAX_RULES
    for number, manager in enumerate(managers):
        out += [f"customManagers[{number}].{key}" for key in sorted(set(manager) - MANAGER)]
    alerts = preset.get("vulnerabilityAlerts", {})
    out += [f"vulnerabilityAlerts.{key}" for key in sorted(set(alerts) - set(VULNERABILITY))]
    gomod = preset.get("gomod", {})
    out += [f"gomod.{key}" for key in sorted(set(gomod) - set(GO_VULNERABILITY))]
    go_alerts = gomod.get("vulnerabilityAlerts", {})
    allowed = set(GO_VULNERABILITY["vulnerabilityAlerts"])
    out += [f"gomod.vulnerabilityAlerts.{key}" for key in sorted(set(go_alerts) - allowed)]
    return out


def held_vulnerability_fix(preset: dict) -> list[str]:
    """What keeps a fix of a known vulnerability from arriving before the waiting time."""
    out = [] if preset.get("osvVulnerabilityAlerts") is True else ["osvVulnerabilityAlerts"]
    alerts = preset.get("vulnerabilityAlerts", {})
    if "minimumReleaseAge" not in alerts or alerts["minimumReleaseAge"] is not None:
        out.append("vulnerabilityAlerts.minimumReleaseAge")
    return out


def unlabelled_vulnerability_fix(preset: dict) -> list[str]:
    """What keeps a fix of a known vulnerability from carrying the security label."""
    labels = preset.get("vulnerabilityAlerts", {}).get("addLabels", [])
    return [] if SECURITY_LABEL in labels else ["vulnerabilityAlerts.addLabels"]


def stale_vulnerability_fix(preset: dict) -> list[str]:
    """What leaves a fix of a known vulnerability behind its base branch."""
    rebase = preset.get("vulnerabilityAlerts", {}).get("rebaseWhen")
    return [] if rebase == REBASE else ["vulnerabilityAlerts.rebaseWhen"]


def skipped_go_vulnerability_fix(preset: dict) -> list[str]:
    """What leaves a fix of a Go module vulnerability on the lock-file range strategy."""
    alerts = preset.get("gomod", {}).get("vulnerabilityAlerts", {})
    wanted = GO_VULNERABILITY["vulnerabilityAlerts"]["rangeStrategy"]
    if alerts.get("rangeStrategy") == wanted:
        return []
    return ["gomod.vulnerabilityAlerts.rangeStrategy"]


def untidy_go_update(preset: dict) -> list[str]:
    """What leaves a Go module update without running go mod tidy."""
    options = preset.get("postUpdateOptions")
    if not isinstance(options, list) or TIDY not in options:
        return ["postUpdateOptions"]
    return []


def said_twice(config: dict, preset: dict) -> list[str]:
    """The keys a repository's own file repeats from the preset it extends."""
    shared = (set(config) & set(preset)) - APPENDED
    return sorted(key for key in shared if key not in REPLACED or config[key] == preset[key])


def outside_settings_sync(preset: dict) -> list[str]:
    """What a settings-sync preset holds beyond switching a listed manager off."""
    unknown = sorted(set(preset) - HELD - {"$schema", "description"})
    return unknown + sorted(f"{key} block" for key in HELD & set(preset) if preset[key] != SWITCH)


MAX_RULES = 50
MAX_PATTERNS = 50

# Fixed probes cover each manager, all non-major boundaries, and own releases.
MONDAY_WINDOW = ["* 0-3 * * 1"]
BATCH_OUTSIDE = (
    ("github-actions", "github-tags", "actions/checkout", "digest"),
    ("pip-compile", "pypi", "ruff", "patch"),
    ("gomod", "go", "golang.org/x/net", "minor"),
    ("npm", "npm", "@types/node", "pin"),
    ("dockerfile", "docker", "docker.io/library/python", "digest"),
    ("custom.regex", "github-release-attachments", "rhysd/actionlint", "patch"),
    ("github-actions", "github-tags", "actions/checkout", "pinDigest"),
)
# The pinDigest row is a boundary that majors do not repeat.
BATCH_MAJOR = BATCH_OUTSIDE[:-1]
BATCH_OWN = (
    ("github-actions", "github-tags", "plurano/horistes", "digest"),
    ("gomod", "go", "github.com/golusoris/x", "minor"),
    ("dockerfile", "docker", "ghcr.io/vmafx/img", "digest"),
    ("custom.regex", "git-refs", "https://github.com/cordanaLLM/praetor", "digest"),
    ("npm", "npm", "@jellysin/pkg", "patch"),
    ("github-actions", "github-tags", "lusoris/llama-swap", "minor"),
)


def undated(kind: str) -> bool:
    """Whether Renovate can send this update without a release date.

    Read in Renovate 45.51.1: `workers/repository/process/lookup` dates no pin and no digest,
    except a Go module digest that a newer version on the module proxy stands for.
    """
    return kind in ("digest", "pin", "pinDigest")


def outside_group(manager: str, source: str, kind: str) -> str:
    """Undated updates are not merged by the bot, so they leave the merged batch."""
    if source == "docker" and kind == "digest":
        return f"{manager} image digests"
    return f"{manager} {'pins and digests' if undated(kind) else 'non-major'}"


BATCH_CASES = (
    *(
        (
            f"outside:{manager}:{kind}",
            (manager, source, package, kind),
            (outside_group(manager, source, kind), None),
        )
        for manager, source, package, kind in BATCH_OUTSIDE
    ),
    *(
        (f"major:{manager}", (manager, source, package, "major"), (None, None))
        for manager, source, package, _ in BATCH_MAJOR
    ),
    *(
        (f"own:{source}:{package}", (manager, source, package, kind), (None, []))
        for manager, source, package, kind in BATCH_OWN
    ),
)


def _glob_to_regex(glob: str) -> str:
    """Convert a segment-aware Renovate glob pattern to an anchored regex."""
    if "{" in glob or "[" in glob:
        raise ValueError(f"unsupported glob pattern `{glob}`")
    if glob == "*":
        return r"^.*$"
    res: list[str] = ["^"]
    n = len(glob)
    skip = False
    for i in range(n):
        if skip:
            skip = False
            continue
        if glob[i : i + 2] == "**":
            res.append(r".*")
            skip = True
        elif glob[i] == "*":
            res.append(r"[^/]*")
        elif glob[i] == "?":
            res.append(r"[^/]")
        else:
            res.append(re.escape(glob[i]))
    res.append("$")
    return "".join(res)


def _single_pattern_match(pattern: str, package: str) -> tuple[bool, bool]:
    """Return (is_negative, matches) for one pattern against a package name."""
    is_neg = pattern.startswith("!")
    raw = pattern[1:] if is_neg else pattern
    if raw.startswith("/") and (raw.endswith("/") or raw.endswith("/i")):
        if raw.endswith("/i"):
            return is_neg, bool(re.search(raw[1:-2], package, re.IGNORECASE))
        return is_neg, bool(re.search(raw[1:-1], package))
    reg = _glob_to_regex(raw)
    return is_neg, bool(re.fullmatch(reg, package, re.IGNORECASE))


def patterns_match(patterns: list[str], package: str) -> bool:
    """True when a package name matches a list of Renovate string patterns."""
    if len(patterns) > MAX_PATTERNS:
        raise ValueError(f"rule has {len(patterns)} patterns, at most {MAX_PATTERNS} supported")
    if not patterns:
        return False
    has_positive = False
    positive_matched = False
    for pattern in patterns[:MAX_PATTERNS]:
        is_neg, matched = _single_pattern_match(pattern, package)
        if is_neg:
            if matched:
                return False
        else:
            has_positive = True
            if matched:
                positive_matched = True
    return not (has_positive and not positive_matched)


def release_age(
    preset: dict, datasource: str, package: str, update_type: str | None = None
) -> str | None:
    """Emulate Renovate packageRules matching for minimumReleaseAge."""
    current_age = preset.get("minimumReleaseAge")
    rules = preset.get("packageRules", [])
    if len(rules) > MAX_RULES:
        raise ValueError(f"preset has {len(rules)} packageRules, at most {MAX_RULES} supported")
    for rule in rules[:MAX_RULES]:
        if "enabled" in rule:
            continue
        if "matchDatasources" in rule and datasource not in rule["matchDatasources"]:
            continue
        if "matchUpdateTypes" in rule and update_type not in rule["matchUpdateTypes"]:
            continue
        if "matchPackageNames" in rule and not patterns_match(rule["matchPackageNames"], package):
            continue
        if "minimumReleaseAge" in rule:
            current_age = rule["minimumReleaseAge"]
    return current_age


def _batch_rule_matches(
    rule: dict, manager: str, datasource: str, package: str, update_type: str
) -> bool:
    """Match the selectors used by the batching and own-release rules."""
    fields = (
        ("matchManagers", manager),
        ("matchUpdateTypes", update_type),
    )
    return (
        all(value in rule.get(key, [value]) for key, value in fields)
        and patterns_match(rule.get("matchDatasources", ["*"]), datasource)
        and patterns_match(rule.get("matchPackageNames", ["*"]), package)
    )


def batch(
    preset: dict, manager: str, datasource: str, package: str, update_type: str
) -> tuple[str | None, list | None]:
    """Resolve effective groupName and schedule from top-level preset and matching rules."""
    rules = preset.get("packageRules", [])
    if len(rules) > MAX_RULES:
        raise ValueError(f"preset has {len(rules)} packageRules, at most {MAX_RULES} supported")
    current = {}
    if "schedule" in preset:
        current["schedule"] = preset["schedule"]
    for rule in rules[:MAX_RULES]:
        if "enabled" in rule:
            continue
        if not _batch_rule_matches(rule, manager, datasource, package, update_type):
            continue
        for key in ("groupName", "schedule"):
            if key in rule:
                current[key] = rule[key]
    group = current.get("groupName")
    if group is not None:
        group = group.replace("{{manager}}", manager)
    return group, current.get("schedule")


def batch_problems(preset: dict) -> list[str]:
    """Named dependencies whose batching differs from the fixed probe table."""
    return [
        name for name, dependency, expected in BATCH_CASES if batch(preset, *dependency) != expected
    ]


def schedule_problems(preset: dict) -> list[str]:
    """Named probes whose effective schedule is a non-empty list."""
    problems: list[str] = []
    for name, dependency, _ in BATCH_CASES[:MAX_RULES]:
        _, schedule = batch(preset, *dependency)
        if isinstance(schedule, list) and schedule:
            problems.append(name)
    return problems


def _branch_defaults(update_type: str) -> dict:
    """Apply global facts and only the defaults for this update type."""
    if len(RENOVATE_FACTS) > MAX_FACTS:
        raise ValueError(f"expected at most {MAX_FACTS} facts")
    defaults = {}
    for path in list(RENOVATE_FACTS)[:MAX_FACTS]:
        kind, _, key = path.rpartition(".")
        if not kind or kind == update_type:
            defaults[key] = RENOVATE_FACTS[path]["value"]
    return defaults


_SLUGIFY_REMOVE = re.compile(r"[^\w\s$*_+~.()\'\"!\-:@]+")
_SLUGIFY_MAPPED = frozenset("$%&<>|")


def _slugify(text: str) -> str:
    """Match slugify 1.6.9 with ``lower: true`` on ASCII text it does not map.

    slugify first replaces ``$ % & < > |`` and non-ASCII letters through its
    charMap (``$`` becomes ``dollar``); such text is refused, not guessed.
    """
    if not text.isascii() or _SLUGIFY_MAPPED.intersection(text):
        raise ValueError(f"slugify maps a character of {text!r}; measure it first")
    cleaned = _SLUGIFY_REMOVE.sub("", text)
    return re.sub(r"\s+", "-", cleaned.strip()).lower()


def _branch_topic(manager: str, group_name: str | None, group_slug: str | None) -> str | None:
    """Lower-case branch topic from Renovate groupName / groupSlug template fields."""
    if group_name is None:
        return None
    resolved_name = group_name.replace("{{manager}}", manager)
    if group_slug is not None:
        raw = group_slug.replace("{{{groupName}}}", resolved_name).replace("{{manager}}", manager)
    else:
        raw = resolved_name
    return _slugify(raw)


def batch_branch(
    preset: dict, manager: str, datasource: str, package: str, update_type: str
) -> tuple[str | None, bool]:
    """Emulate update-type defaults, then later rules, for branch topic and updateNotScheduled."""
    rules = preset.get("packageRules", [])
    if len(rules) > MAX_RULES:
        raise ValueError(f"preset has {len(rules)} packageRules, at most {MAX_RULES} supported")
    current: dict = _branch_defaults(update_type)
    for rule in rules[:MAX_RULES]:
        if "enabled" in rule:
            continue
        if not _batch_rule_matches(rule, manager, datasource, package, update_type):
            continue
        # Replace the slug before merging a matching rule (ADR-0099).
        replace_slug = (
            bool(current.get("groupSlug"))
            and bool(rule.get("groupName"))
            and not rule.get("groupSlug")
        )
        for key in ("groupName", "groupSlug", "updateNotScheduled"):
            if key in rule:
                current[key] = rule[key]
        if replace_slug:
            current["groupSlug"] = _slugify(str(rule["groupName"]))
    topic = _branch_topic(manager, current.get("groupName"), current.get("groupSlug"))
    return topic, bool(current["updateNotScheduled"])


BATCH_BRANCH_POSITIVE = (
    ("pin-npm", ("npm", "npm", "@types/node", "pin"), ("npm-pins-and-digests", True)),
    (
        "pin-github-actions",
        ("github-actions", "github-tags", "actions/checkout", "pin"),
        ("github-actions-pins-and-digests", True),
    ),
    (
        "pindigest-github-actions",
        ("github-actions", "github-tags", "actions/checkout", "pinDigest"),
        ("github-actions-pins-and-digests", True),
    ),
    (
        "patch-pip-compile",
        ("pip-compile", "pypi", "ruff", "patch"),
        ("pip-compile-non-major", True),
    ),
)

BATCH_BRANCH_OUTSIDE_FLAG = tuple(
    (
        f"outside-flag:{manager}:{kind}",
        (manager, source, package, kind),
        (outside_group(manager, source, kind).replace(" ", "-"), True),
    )
    for manager, source, package, kind in BATCH_OUTSIDE
)

BATCH_BRANCH_BOUNDARY = (
    (
        "major-github-actions",
        ("github-actions", "github-tags", "actions/checkout", "major"),
        (None, True),
    ),
    ("own-pin-npm", ("npm", "npm", "@jellysin/pkg", "pin"), (None, True)),
)

BATCH_BRANCH_CASES = (
    *BATCH_BRANCH_POSITIVE,
    *BATCH_BRANCH_OUTSIDE_FLAG,
    *BATCH_BRANCH_BOUNDARY,
)


def batch_branch_problems(preset: dict) -> list[str]:
    """Named probes whose branch topic or updateNotScheduled differ from the fixed table."""
    return [
        name
        for name, dependency, expected in BATCH_BRANCH_CASES
        if batch_branch(preset, *dependency) != expected
    ]


AGED = "3 days"
# name, dependency, merged by the bot, waiting time
MERGE_CASES = (
    ("minor", ("npm", "npm", "left-pad", "minor"), True, AGED),
    ("patch", ("npm", "npm", "left-pad", "patch"), True, AGED),
    ("action", ("github-actions", "github-tags", "actions/checkout", "minor"), True, AGED),
    ("go-digest", ("gomod", "go", "github.com/pkg/errors", "digest"), False, AGED),
    # Without a release date the age never counts as met, so the bot could never merge these.
    ("pin", ("npm", "npm", "left-pad", "pin"), False, AGED),
    ("digest", ("github-actions", "github-tags", "actions/checkout", "digest"), False, AGED),
    ("pinDigest", ("github-actions", "github-tags", "actions/checkout", "pinDigest"), False, AGED),
    ("image-pin", ("dockerfile", "docker", "docker.io/library/ubuntu", "pinDigest"), False, AGED),
    ("git-ref", ("custom.regex", "git-refs", "https://github.com/a/b", "digest"), False, AGED),
    ("image-minor", ("dockerfile", "docker", "docker.io/library/ubuntu", "minor"), True, AGED),
    ("fork-image", ("dockerfile", "docker", "ghcr.io/lusoris/llama-swap", "digest"), False, AGED),
    ("fork-digest", ("github-actions", "github-tags", "lusoris/llama-swap", "digest"), False, AGED),
    ("fork-minor", ("github-actions", "github-tags", "lusoris/llama-swap", "minor"), True, AGED),
    ("fork-go", ("gomod", "go", "github.com/lusoris/llama-swap", "digest"), False, AGED),
    ("own-pin", ("npm", "npm", "@jellysin/pkg", "pin"), True, None),
    ("own-digest", ("github-actions", "github-tags", "plurano/horistes", "digest"), True, None),
    ("own-go", ("gomod", "go", "github.com/plurano/x", "digest"), True, None),
    ("own-image-pin", ("dockerfile", "docker", "ghcr.io/vmafx/img", "pinDigest"), True, None),
    # The same name on Docker Hub is not an own image.
    ("hub-image-pin", ("dockerfile", "docker", "plurano/x", "pinDigest"), False, AGED),
    ("own-image", ("dockerfile", "docker", "ghcr.io/vmafx/img", "digest"), True, None),
    # Green checks do not show that the repository was adopted again with the new engine.
    (
        "engine-pin",
        ("custom.regex", "git-refs", "https://github.com/tekmora/praetor", "digest"),
        False,
        None,
    ),
    ("major", ("npm", "npm", "left-pad", "major"), False, AGED),
    ("own-major", ("github-actions", "github-tags", "plurano/horistes", "major"), False, None),
    ("replacement", ("npm", "npm", "left-pad", "replacement"), False, AGED),
    ("rollback", ("npm", "npm", "left-pad", "rollback"), False, AGED),
    ("lock-refresh", ("npm", "npm", "left-pad", "lockFileMaintenance"), False, AGED),
    # No age protects this one, so the bot must not merge it.
    ("outside-image", ("dockerfile", "docker", "docker.io/library/ubuntu", "digest"), False, None),
)


def merged_by_the_bot(preset: dict, *dependency: str) -> bool:
    """The `automerge` value the last matching package rule leaves for one update."""
    merged = preset.get("automerge", False)
    for rule in preset.get("packageRules", [])[:MAX_RULES]:
        if "automerge" in rule and _batch_rule_matches(rule, *dependency):
            merged = rule["automerge"]
    return merged


def merge_problems(preset: dict) -> list[str]:
    """Settings that let the bot merge too early, and probes merged other than the table says.

    The forge merges an armed pull request on its required checks alone, and
    `renovate/stability-days` is none of them. Only the bot's own merge reads that status.
    """
    problems = []
    if preset.get("platformAutomerge") is not False:
        problems.append("platformAutomerge")
    if preset.get("internalChecksFilter") != "strict":
        problems.append("internalChecksFilter")
    for name, dependency, merged, age in MERGE_CASES:
        _, datasource, package, kind = dependency
        if merged_by_the_bot(preset, *dependency) is not merged:
            problems.append(f"{name} automerge")
        if release_age(preset, datasource, package, kind) != age:
            problems.append(f"{name} age")
    return problems + blocked_merges(preset)


def blocked_merges(preset: dict) -> list[str]:
    """Pins and digests the preset lets the bot merge although their age never counts as met.

    An update with a release age and no date stays pending for good, and one update the bot may
    not merge, or that stays pending, stops the merge of its whole batch. A version update without
    a date (ADR-0117) is no such case: Renovate drops it from a batch with other updates, and a
    person requests and merges it.
    """
    problems = []
    batches: dict[str, set[bool]] = {}
    for name, dependency, _, _ in MERGE_CASES:
        _, datasource, package, kind = dependency
        merged = merged_by_the_bot(preset, *dependency)
        waits = undated(kind) and release_age(preset, datasource, package, kind)
        if merged and waits:
            problems.append(f"{name} never dated")
        group, _ = batch(preset, *dependency)
        if group is not None:
            batches.setdefault(group, set()).add(merged and not waits)
    return problems + [f"{group} mixed" for group, kinds in batches.items() if len(kinds) > 1]


def layered(preset: dict, repository_rules: list[dict]) -> dict:
    """Deep copy of the preset with repository package rules appended after the preset's."""
    merged = copy.deepcopy(preset)
    merged["packageRules"] = [*merged.get("packageRules", []), *repository_rules]
    return merged


_OWN_GROUP_RULE = [{"matchPackageNames": ["left-pad"], "groupName": "npm tooling"}]
_OWN_GROUP_SLUG_RULE = [
    {"matchPackageNames": ["left-pad"], "groupName": "npm tooling", "groupSlug": "tooling"}
]
_OWN_GROUP_NULL_RULE = [{"matchPackageNames": ["left-pad"], "groupName": None}]
_TEMPLATED_GROUP_RULE = [
    {
        "matchPackageNames": ["left-pad", "golang.org/x/text"],
        "groupName": "{{manager}} tooling",
    }
]
_TEMPLATED_GROUP_SLUG_RULE = [
    {
        "matchPackageNames": ["left-pad", "golang.org/x/text"],
        "groupName": "{{manager}} tooling",
        "groupSlug": "{{manager}}-tooling",
    }
]

CONSUMER_GROUP_CASES = (
    ("own-group-minor", _OWN_GROUP_RULE, ("npm", "npm", "left-pad", "minor"), "npm-tooling"),
    ("own-group-pin", _OWN_GROUP_RULE, ("npm", "npm", "left-pad", "pin"), "npm-tooling"),
    (
        "other-package-keeps-batch",
        _OWN_GROUP_RULE,
        ("npm", "npm", "@types/node", "minor"),
        "npm-non-major",
    ),
    (
        "own-group-with-own-slug",
        _OWN_GROUP_SLUG_RULE,
        ("npm", "npm", "left-pad", "minor"),
        "tooling",
    ),
    ("own-group-null", _OWN_GROUP_NULL_RULE, ("npm", "npm", "left-pad", "minor"), None),
    (
        "templated-group-without-slug-npm",
        _TEMPLATED_GROUP_RULE,
        ("npm", "npm", "left-pad", "minor"),
        "manager-tooling",
    ),
    (
        "templated-group-without-slug-gomod",
        _TEMPLATED_GROUP_RULE,
        ("gomod", "go", "golang.org/x/text", "minor"),
        "manager-tooling",
    ),
    (
        "templated-group-with-slug-npm",
        _TEMPLATED_GROUP_SLUG_RULE,
        ("npm", "npm", "left-pad", "minor"),
        "npm-tooling",
    ),
    (
        "templated-group-with-slug-gomod-pin",
        _TEMPLATED_GROUP_SLUG_RULE,
        ("gomod", "go", "golang.org/x/text", "pin"),
        "gomod-tooling",
    ),
    (
        "other-package-pin-keeps-batch",
        _OWN_GROUP_RULE,
        ("npm", "npm", "@types/node", "pin"),
        "npm-pins-and-digests",
    ),
)

BRANCH_TOPIC_CASES = (
    ("preset-minor", "{{manager}}-non-major", "{{manager}} non-major", "npm", "npm-non-major"),
    ("preset-pin", "{{manager}}-non-major", "{{manager}} non-major", "npm", "npm-non-major"),
    (
        "manager-slug-consumer-group",
        "{{manager}}-non-major",
        "npm tooling",
        "npm",
        "npm-non-major",
    ),
    ("compiled-slug-minor", "{{{groupName}}}", "{{manager}} non-major", "npm", "npm-non-major"),
    ("compiled-slug-pin", "{{{groupName}}}", "{{manager}} non-major", "npm", "npm-non-major"),
    (
        "compiled-slug-pindigest-gh",
        "{{{groupName}}}",
        "{{manager}} non-major",
        "github-actions",
        "github-actions-non-major",
    ),
    ("consumer-group-minor", "{{{groupName}}}", "npm tooling", "npm", "npm-tooling"),
    ("consumer-group-pin", "{{{groupName}}}", "npm tooling", "npm", "npm-tooling"),
    ("pin-type-default-slug", "pin-dependencies", "Pin Dependencies", "npm", "pin-dependencies"),
    (
        "consumer-pin-keeps-type-slug",
        "pin-dependencies",
        "npm tooling",
        "npm",
        "pin-dependencies",
    ),
)


def consumer_group_problems(preset: dict) -> list[str]:
    """Layered consumer rules whose batch branch topic differs from the fixed table."""
    return [
        name
        for name, rules, dependency, expected in CONSUMER_GROUP_CASES
        if batch_branch(layered(preset, rules), *dependency)[0] != expected
    ]


def templated_group_slug_problems(preset: dict) -> list[str]:
    """Package rules with a templated groupName and no truthy groupSlug."""
    problems: list[str] = []
    for index, rule in enumerate(preset.get("packageRules", [])):
        group_name = rule.get("groupName")
        if isinstance(group_name, str) and "{{" in group_name and not rule.get("groupSlug"):
            problems.append(f"packageRules[{index}]")
    return problems


def disabled_package_rules(
    preset: dict,
    manager: str,
    datasource: str,
    update_type: str,
    package: str,
    dep_type: str,
    path: str = "go.mod",
) -> list[dict]:
    """Rules with `enabled: false` whose every match condition holds for this dependency."""
    rules = preset.get("packageRules", [])
    if len(rules) > MAX_RULES:
        raise ValueError(f"preset has {len(rules)} packageRules, at most {MAX_RULES} supported")
    matching = []
    for rule in rules[:MAX_RULES]:
        if rule.get("enabled") is False:
            if "matchManagers" in rule and manager not in rule["matchManagers"]:
                continue
            if "matchDatasources" in rule and datasource not in rule["matchDatasources"]:
                continue
            if "matchUpdateTypes" in rule and update_type not in rule["matchUpdateTypes"]:
                continue
            if "matchDepTypes" in rule and dep_type not in rule["matchDepTypes"]:
                continue
            if "matchFileNames" in rule and path not in rule["matchFileNames"]:
                continue
            if "matchPackageNames" in rule and not patterns_match(
                rule["matchPackageNames"], package
            ):
                continue
            matching.append(rule)
    return matching


def held_forks(preset: dict) -> list[str]:
    """Forks of outside projects that are not held for three days."""
    problems = []
    for fork in FORKS[:20]:
        for datasource, package, update_type in (
            ("github-tags", fork, None),
            ("go", f"github.com/{fork}", None),
            ("docker", f"ghcr.io/{fork}", None),
            ("docker", f"ghcr.io/{fork}", "digest"),
        ):
            if release_age(preset, datasource, package, update_type) != "3 days":
                suffix = f"@{update_type}" if update_type else ""
                problems.append(f"{datasource}:{package}{suffix}")
    return problems


def digest_rule_problems(preset: dict) -> list[str]:
    """Missing digest-only release-age exception or its explanation in the PR body."""
    rules = preset.get("packageRules", [])
    if len(rules) > MAX_RULES:
        raise ValueError(f"preset has {len(rules)} packageRules, at most {MAX_RULES} supported")
    matching = [
        rule
        for rule in rules[:MAX_RULES]
        if rule.get("matchDatasources") == ["docker"] and rule.get("matchUpdateTypes") == ["digest"]
    ]
    if len(matching) != 1:
        return ["digest rule"]
    rule = matching[0]
    problems = []
    if "minimumReleaseAge" not in rule or rule["minimumReleaseAge"] is not None:
        problems.append("digest minimumReleaseAge")
    if not digest_note_is_complete(rule.get("prBodyNotes")):
        problems.append("digest prBodyNotes")
    return problems


def digest_note_is_complete(notes: object) -> bool:
    """One nonblank note explains the digest exception, its reason and the fork wait."""
    if (
        not isinstance(notes, list)
        or len(notes) != 1
        or not isinstance(notes[0], str)
        or not notes[0].strip()
    ):
        return False
    return all(phrase in notes[0].lower() for phrase in DIGEST_NOTE_PHRASES)


def own_pattern_problems(preset: dict) -> list[str]:
    """Outside packages proposed early because an own rule matches too broadly."""
    outside = (
        ("github-tags", "notplurano/repo"),
        ("github-tags", "evilplurano/x"),
        ("github-tags", "lusoris-x/repo"),
        ("go", "github.com/notplurano/repo"),
        ("docker", "ghcr.io/notplurano/repo"),
        ("git-refs", "https://github.com/notcordanallm/praetor"),
        ("git-refs", "https://github.com/cordanaLLM/praetor-x"),
        ("git-refs", "https://github.com/cordanaLLM/other"),
        ("git-refs", "https://example.com/cordanaLLM/praetor"),
        ("npm", "@notplurano/repo"),
    )
    return [
        f"{datasource}:{package}"
        for datasource, package in outside[:20]
        if release_age(preset, datasource, package) is None
    ]


def rules() -> list[dict]:
    return PRESET["packageRules"] + CONFIG["packageRules"]


def python_pattern(pattern: str) -> re.Pattern:
    return re.compile(pattern.replace("(?<", "(?P<"))


def file_patterns(manager: dict) -> list[re.Pattern]:
    return [re.compile(entry.strip("/")) for entry in manager["managerFilePatterns"]]


def image_matches(path: str, text: str) -> list[dict]:
    """What the custom image managers of the configuration read in one file."""
    out = []
    for manager in CONFIG["customManagers"]:
        if manager.get("datasourceTemplate") != "docker":
            continue
        if not any(pattern.search(path) for pattern in file_patterns(manager)):
            continue
        for expression in manager["matchStrings"]:
            out += [found.groupdict() for found in python_pattern(expression).finditer(text)]
    return out


def tool_managers() -> list[dict]:
    """Custom managers configuring github-release-attachments tool releases."""
    return [
        manager
        for manager in CONFIG["customManagers"]
        if manager.get("datasourceTemplate") == "github-release-attachments"
    ]


def hub_module_managers() -> list[dict]:
    """Custom managers configuring Go module pins in hub/modules.toml."""
    return [
        manager for manager in CONFIG["customManagers"] if manager.get("datasourceTemplate") == "go"
    ]


def hub_module_matches(path: str, text: str) -> list[dict]:
    """What this repository's Go module pin manager reads in one file."""
    return [found.groupdict() for _, found in manager_matches(hub_module_managers(), path, text)]


def manager_matches(managers: list[dict], path: str, text: str) -> list[tuple[dict, re.Match]]:
    """Apply each matching file's regexes to its full text, as Renovate does."""
    out = []
    assert len(managers) <= MAX_RULES
    for manager in managers:
        if not any(pattern.search(path) for pattern in file_patterns(manager)):
            continue
        assert len(manager["matchStrings"]) <= MAX_PATTERNS
        for expression in manager["matchStrings"]:
            out.extend((manager, found) for found in python_pattern(expression).finditer(text))
    return out


def tool_matches(path: str, text: str) -> list[tuple[dict, dict]]:
    """What this repository's release attachment managers read in one file."""
    matches = manager_matches(tool_managers(), path, text)
    return [(manager, found.groupdict()) for manager, found in matches]


def image_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if "docker://" in line.split("#", 1)[0]]


def workflows() -> list[str]:
    found = sorted((ROOT / ".github/workflows").glob("*.y*ml"))
    return [str(path.relative_to(ROOT)) for path in found]


def test_only_the_three_managers_run():
    assert CONFIG["enabledManagers"] == ["github-actions", "pip-compile", "custom.regex"]


def test_lock_maintenance_syncs_the_age_without_exempting_any_manager():
    assert PRESET["minimumReleaseAgePackageManagerSync"] is True
    assert PRESET["minimumReleaseAge"] == "3 days"
    assert "lockFileMaintenance" not in PRESET
    assert not any(
        "lockFileMaintenance" in rule.get("matchUpdateTypes", []) for rule in PRESET["packageRules"]
    )


def test_the_bot_merges_non_major_updates_after_their_waiting_time():
    assert PRESET["minimumReleaseAge"] == "3 days"
    assert merge_problems(PRESET) == []


def _drop_batch_merge(preset: dict) -> None:
    del preset["packageRules"][1]["automerge"]


def _merge_majors(preset: dict) -> None:
    preset["packageRules"][1]["matchUpdateTypes"].append("major")


def _merge_unaged_images(preset: dict) -> None:
    preset["packageRules"][-2]["automerge"] = True


def _merge_engine_pins(preset: dict) -> None:
    preset["packageRules"][-5]["automerge"] = True


def _rule(preset: dict, start: str) -> dict:
    """The one package rule whose description starts with the given words."""
    (found,) = [r for r in preset["packageRules"] if r["description"].startswith(start)]
    return found


UNDATED = ("go-digest", "pin", "digest", "pinDigest", "image-pin", "git-ref", "hub-image-pin")
UNDATED_FORKS = ("fork-image", "fork-digest", "fork-go")


def _merge_undated(preset: dict) -> None:
    """The defect of the first version: these stay pending for good and block their batch."""
    _rule(preset, "Digest and pin updates mostly")["automerge"] = True


def _merge_undated_forks(preset: dict) -> None:
    del _rule(preset, "Forks of outside projects keep the release age, so")["automerge"]


def _batch_undated(preset: dict) -> None:
    rule = _rule(preset, "Digest and pin updates mostly")
    del rule["groupName"], rule["groupSlug"]


def _hold_own_digests(preset: dict) -> None:
    del _rule(preset, "Digest and pin updates of own releases")["automerge"]
    del _rule(preset, "Digest and pin updates of own container images")["automerge"]


def _hold_own_images(preset: dict) -> None:
    del preset["packageRules"][-2]["matchPackageNames"]


@pytest.mark.parametrize(
    ("plant", "problems"),
    [
        (lambda p: p.update(platformAutomerge=True), ["platformAutomerge"]),
        # Renovate arms the forge's auto-merge by default.
        (lambda p: p.pop("platformAutomerge"), ["platformAutomerge"]),
        (lambda p: p.update(internalChecksFilter="none"), ["internalChecksFilter"]),
        (lambda p: p.pop("internalChecksFilter"), ["internalChecksFilter"]),
        (
            lambda p: p.update(automerge=True),
            [
                f"{n} automerge"
                for n in ("major", "own-major", "replacement", "rollback", "lock-refresh")
            ],
        ),
        (
            _drop_batch_merge,
            [
                f"{name} automerge"
                for name, dependency, merged, _ in MERGE_CASES
                if merged and not undated(dependency[3])
            ],
        ),
        (_merge_majors, ["major automerge", "own-major automerge"]),
        (_merge_unaged_images, ["outside-image automerge"]),
        (_merge_engine_pins, ["engine-pin automerge"]),
        (_hold_own_images, ["own-image automerge"]),
        (
            _merge_undated,
            [*(f"{n} automerge" for n in UNDATED), *(f"{n} never dated" for n in UNDATED)],
        ),
        (
            _merge_undated_forks,
            [f"{n}{end}" for end in (" automerge", " never dated") for n in UNDATED_FORKS],
        ),
        (
            _batch_undated,
            ["npm non-major mixed", "github-actions non-major mixed", "dockerfile non-major mixed"],
        ),
        (
            _hold_own_digests,
            [
                "own-pin automerge",
                "own-digest automerge",
                "own-go automerge",
                "own-image-pin automerge",
                "own-image automerge",
            ],
        ),
    ],
    ids=[
        "armed-on-the-forge",
        "armed-by-default",
        "no-filter",
        "default-filter",
        "merge-everything",
        "merge-nothing",
        "merge-majors",
        "merge-unaged-images",
        "merge-engine-pins",
        "hold-own-images",
        "merge-undated",
        "merge-undated-forks",
        "batch-undated",
        "hold-own-digests",
    ],
)
def test_planted_merge_setting_is_refused(plant, problems):
    preset = copy.deepcopy(PRESET)
    plant(preset)
    assert merge_problems(preset) == problems


def test_a_vulnerability_fix_skips_the_waiting_time():
    assert held_vulnerability_fix(PRESET) == []
    assert PRESET["vulnerabilityAlerts"] == VULNERABILITY
    assert PRESET["minimumReleaseAge"] == "3 days"


@pytest.mark.parametrize(
    ("change", "held"),
    [
        ({"osvVulnerabilityAlerts": False}, ["osvVulnerabilityAlerts"]),
        (
            {"vulnerabilityAlerts": {"minimumReleaseAge": "3 days"}},
            ["vulnerabilityAlerts.minimumReleaseAge"],
        ),
        ({"vulnerabilityAlerts": {}}, ["vulnerabilityAlerts.minimumReleaseAge"]),
    ],
)
def test_planted_vulnerability_fix_held_by_the_waiting_time_is_refused(change, held):
    assert held_vulnerability_fix({**PRESET, **change}) == held


def test_a_vulnerability_fix_carries_the_security_label():
    assert unlabelled_vulnerability_fix(PRESET) == []


@pytest.mark.parametrize(
    "alerts",
    [{"minimumReleaseAge": None}, {"minimumReleaseAge": None, "addLabels": ["dependencies"]}],
    ids=["no-labels", "other-label"],
)
def test_planted_vulnerability_fix_without_the_security_label_is_refused(alerts):
    preset = {**PRESET, "vulnerabilityAlerts": alerts}
    assert unlabelled_vulnerability_fix(preset) == ["vulnerabilityAlerts.addLabels"]


def test_a_vulnerability_fix_is_rebased_when_behind():
    assert stale_vulnerability_fix(PRESET) == []


@pytest.mark.parametrize("rebase", [None, "auto", "conflicted"], ids=["unset", "auto", "conflict"])
def test_planted_vulnerability_fix_left_behind_is_refused(rebase):
    alerts = {k: v for k, v in PRESET["vulnerabilityAlerts"].items() if k != "rebaseWhen"}
    if rebase:
        alerts["rebaseWhen"] = rebase
    preset = {**PRESET, "vulnerabilityAlerts": alerts}
    assert stale_vulnerability_fix(preset) == ["vulnerabilityAlerts.rebaseWhen"]


def test_planted_preset_without_the_vulnerability_keys_is_refused():
    preset = {key: value for key, value in PRESET.items() if "ulnerabilityAlerts" not in key}
    assert held_vulnerability_fix(preset) == [
        "osvVulnerabilityAlerts",
        "vulnerabilityAlerts.minimumReleaseAge",
    ]


def test_planted_extra_key_in_the_vulnerability_block_is_refused():
    preset = copy.deepcopy(PRESET)
    preset["vulnerabilityAlerts"]["automerge"] = True
    assert outside_the_preset(preset) == ["vulnerabilityAlerts.automerge"]


@pytest.mark.parametrize("block", ["vulnerabilityAlerts", "gomod.vulnerabilityAlerts"])
@pytest.mark.parametrize("value", [True, False])
def test_planted_switch_in_a_vulnerability_block_is_refused(block, value):
    """With `enabled: true` Renovate opens security updates that a consumer's rule disables."""
    preset = copy.deepcopy(PRESET)
    target = preset
    for key in block.split("."):
        target = target[key]
    target["enabled"] = value
    assert outside_the_preset(preset) == [f"{block}.enabled"]


def without_go_block() -> dict:
    """A copy of the preset without its `gomod` block."""
    return {key: copy.deepcopy(value) for key, value in PRESET.items() if key != "gomod"}


def test_a_go_vulnerability_fix_moves_a_pseudo_version_requirement():
    assert skipped_go_vulnerability_fix(PRESET) == []
    assert PRESET["gomod"] == GO_VULNERABILITY


@pytest.mark.parametrize(
    "gomod",
    [
        None,
        {},
        {"vulnerabilityAlerts": {}},
        {"vulnerabilityAlerts": {"rangeStrategy": "update-lockfile"}},
        {"vulnerabilityAlerts": {"rangeStrategy": "replace"}},
    ],
    ids=["no-block", "empty-block", "empty-alerts", "update-lockfile", "replace"],
)
def test_planted_go_vulnerability_fix_left_on_the_lock_file_is_refused(gomod):
    preset = without_go_block()
    if gomod is not None:
        preset["gomod"] = gomod
    assert skipped_go_vulnerability_fix(preset) == ["gomod.vulnerabilityAlerts.rangeStrategy"]


def test_planted_go_range_on_another_manager_is_refused():
    preset = {**without_go_block(), "npm": GO_VULNERABILITY}
    assert skipped_go_vulnerability_fix(preset) == ["gomod.vulnerabilityAlerts.rangeStrategy"]
    assert outside_the_preset(preset) == ["npm"]


def test_planted_go_range_as_a_rule_inside_the_block_is_refused():
    # Renovate copies the block into the rule it forces on each fix; a rule nested
    # there never sets the range strategy, and the fix keeps `update-lockfile`.
    preset = without_go_block()
    rule = {"matchManagers": ["gomod"], "rangeStrategy": "auto"}
    preset["vulnerabilityAlerts"]["packageRules"] = [rule]
    assert skipped_go_vulnerability_fix(preset) == ["gomod.vulnerabilityAlerts.rangeStrategy"]
    assert outside_the_preset(preset) == ["vulnerabilityAlerts.packageRules"]


def test_planted_range_strategy_for_every_manager_is_refused():
    preset = copy.deepcopy(PRESET)
    preset["vulnerabilityAlerts"]["rangeStrategy"] = "auto"
    assert outside_the_preset(preset) == ["vulnerabilityAlerts.rangeStrategy"]


@pytest.mark.parametrize(
    ("planted", "found"),
    [
        ({"enabled": True}, "gomod.enabled"),
        (
            {"vulnerabilityAlerts": {"rangeStrategy": "auto", "automerge": True}},
            "gomod.vulnerabilityAlerts.automerge",
        ),
    ],
    ids=["manager-key", "alerts-key"],
)
def test_planted_extra_key_in_the_go_block_is_refused(planted, found):
    preset = copy.deepcopy(PRESET)
    preset["gomod"] = {**preset["gomod"], **planted}
    assert outside_the_preset(preset) == [found]


def test_commits_of_the_bot_carry_the_sign_off_the_gate_asks_for():
    assert PRESET["extends"] == ["config:recommended", ":gitSignOff"]


def test_generated_file_commits_of_the_train_do_not_mark_an_update_as_edited():
    assert PRESET["gitIgnoredAuthors"] == [TRAIN_BOT]


def test_a_go_module_update_is_tidied():
    assert untidy_go_update(PRESET) == []
    assert PRESET["postUpdateOptions"] == [TIDY]


@pytest.mark.parametrize(
    "preset",
    [
        {key: value for key, value in PRESET.items() if key != "postUpdateOptions"},
        {**PRESET, "postUpdateOptions": []},
        {**PRESET, "postUpdateOptions": ["gomodVendor"]},
        {**PRESET, "postUpdateOptions": TIDY},
    ],
)
def test_planted_untidy_go_update_is_refused(preset):
    assert untidy_go_update(preset) == ["postUpdateOptions"]


def test_this_repository_extends_the_preset_and_lock_cutoff():
    assert CONFIG["extends"] == [REFERENCE, LOCK_CUTOFF_REFERENCE]
    assert (ROOT / "default.json").is_file()
    assert (ROOT / "lock-cutoff.json").is_file()


def empty_sections(header: str) -> list[str]:
    """Template headings with only blanks up to the next heading once HTML comments are out.

    Comments go before the headings are found: a heading inside a comment is not a heading.
    """
    lines = HTML_COMMENT.sub("", header).splitlines()
    bounds = [index for index, line in enumerate(lines) if MD_HEADING.match(line)] + [len(lines)]
    empty = []
    for start in (index for index, line in enumerate(lines) if line in PR_HEADINGS):
        end = next(bound for bound in bounds if bound > start)
        if not "\n".join(lines[start + 1 : end]).strip():
            empty.append(f"{lines[start]}: no text")
    return empty


def pr_header_problems(preset: dict) -> list[str]:
    """Missing template sections, sections without text, or verification claimed by the bot."""
    header = preset.get("prHeader")
    if not isinstance(header, str) or not header.strip():
        return ["prHeader"]
    problems = [heading for heading in PR_HEADINGS if heading not in header.splitlines()]
    problems.extend(empty_sections(header))
    checklist = PR_CHECKBOX.findall(header)
    items = {" ".join(item.split()) for item in checklist}
    problems.extend(item for item in PR_CHECKLIST if " ".join(item.split()) not in items)
    if re.search(r"\[[xX]\]", header):
        problems.append("ticked box")
    return problems


# The commands this repository's checklist names, lower-cased: the code spans
# of the template's checklist items. A preset item naming one is refused with
# or without backticks.
TEMPLATE_COMMANDS = tuple(
    span.lower() for item in PR_CHECKLIST for span in re.findall(r"`([^`]+)`", item)
)
HISS_WORDING = re.compile(r"\bhiss\b|\bpower-of-10\b", re.IGNORECASE)


def checklist_item_problem(item: str) -> str | None:
    """Why one whitespace-joined preset checklist item is not neutral, or None.

    A backtick or a template command (any case) names a command; that wins over
    HISS wording, the word HISS or Power-of-10 (any case).
    """
    lowered = item.lower()
    if "`" in item or any(command in lowered for command in TEMPLATE_COMMANDS):
        return f"names a command: {item}"
    if HISS_WORDING.search(item):
        return f"names HISS wording: {item}"
    return None


def neutral_header_problems(preset: dict) -> list[str]:
    """Preset header problems: missing or empty sections, a ticked box, or a non-neutral item."""
    header = preset.get("prHeader")
    if not isinstance(header, str) or not header.strip():
        return ["prHeader"]
    problems = [
        f"{heading}: missing" for heading in PR_HEADINGS if heading not in header.splitlines()
    ]
    problems.extend(empty_sections(header))
    if re.search(r"\[[xX]\]", header):
        problems.append("ticked box")
    for item in PR_CHECKBOX.findall(header):
        problem = checklist_item_problem(" ".join(item.split()))
        if problem:
            problems.append(problem)
    return problems


def test_preset_pr_header_names_no_command():
    assert neutral_header_problems(PRESET) == []


@pytest.mark.parametrize("item", COMMAND_CHECKLIST_ITEMS)
def test_planted_preset_header_naming_a_command_is_refused(item):
    header = PRESET["prHeader"] + f"\n{item}\n"
    problem = f"names a command: {' '.join(item.split())}"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == [problem]


def test_template_commands_are_the_checklist_code_spans():
    spans = [re.search(r"`([^`]+)`", item).group(1) for item in COMMAND_CHECKLIST_ITEMS]
    assert tuple(span.lower() for span in spans) == TEMPLATE_COMMANDS


@pytest.mark.parametrize("item", COMMAND_CHECKLIST_ITEMS)
def test_planted_preset_header_naming_a_plain_command_is_refused(item):
    plain = item.replace("`", "")
    header = PRESET["prHeader"] + f"\n{plain}\n"
    problem = f"names a command: {' '.join(plain.split())}"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == [problem]


def test_planted_preset_header_command_on_a_continuation_line_is_refused():
    item = f"- [ ] Local verification passed:\n  {TEMPLATE_COMMANDS[0]}"
    header = PRESET["prHeader"] + f"\n{item}\n"
    problem = f"names a command: {' '.join(item.split())}"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == [problem]


def test_planted_preset_header_upper_case_command_is_refused():
    item = f"- [ ] Run {TEMPLATE_COMMANDS[0].upper()}"
    header = PRESET["prHeader"] + f"\n{item}\n"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == [f"names a command: {item}"]


@pytest.mark.parametrize(
    "item",
    [
        "- [ ] No new HISS infractions",
        "- [ ] No new NASA Power-of-10 infractions",
        "- [ ] no new hiss findings",
    ],
)
def test_planted_preset_header_hiss_wording_is_refused(item):
    header = PRESET["prHeader"] + f"\n{item}\n"
    problem = f"names HISS wording: {item}"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == [problem]


@pytest.mark.parametrize(
    "item", ["- [ ] Check this change by hand", "- [ ] No hissing noise in the logs"]
)
def test_neutral_item_with_hiss_inside_a_word_is_accepted(item):
    header = PRESET["prHeader"] + f"\n{item}\n"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == []


@pytest.mark.parametrize("mark", ["x", "X"])
def test_planted_neutral_header_ticked_box_is_refused(mark):
    header = PRESET["prHeader"] + f"\n- [{mark}] Verification claimed by the bot\n"
    assert neutral_header_problems({**PRESET, "prHeader": header}) == ["ticked box"]


@pytest.mark.parametrize("missing", PR_HEADINGS)
def test_planted_neutral_header_missing_heading_is_refused(missing):
    header = PRESET["prHeader"].replace(missing, "")
    assert neutral_header_problems({**PRESET, "prHeader": header}) == [f"{missing}: missing"]


def test_own_pr_header_carries_the_repository_template():
    assert PR_HEADINGS and PR_CHECKLIST
    assert pr_header_problems(CONFIG) == []


def test_planted_same_pr_header_in_both_files_is_refused():
    assert said_twice({**CONFIG, "prHeader": PRESET["prHeader"]}, PRESET) == ["prHeader"]


def test_planted_preset_without_a_pr_header_is_refused():
    preset = {key: value for key, value in CONFIG.items() if key != "prHeader"}
    assert pr_header_problems(preset) == ["prHeader"]


@pytest.mark.parametrize("mark", ["x", "X"])
def test_planted_ticked_pr_header_is_refused(mark):
    header = CONFIG["prHeader"] + f"\n- [{mark}] Verification claimed by the bot\n"
    assert pr_header_problems({**CONFIG, "prHeader": header}) == ["ticked box"]


@pytest.mark.parametrize("missing", PR_HEADINGS + PR_CHECKLIST)
def test_planted_incomplete_pr_header_is_refused(missing):
    header = CONFIG["prHeader"].replace(missing, "")
    assert pr_header_problems({**CONFIG, "prHeader": header}) == [missing]


def test_pr_header_accepts_a_folded_checklist_item():
    header = re.sub(r"\n[ \t]+", " ", CONFIG["prHeader"])
    assert pr_header_problems({**CONFIG, "prHeader": header}) == []


def with_description(text: str) -> dict:
    """The repository header with the text under its Description heading swapped for `text`."""
    pattern = re.compile(rf"(?<=^{DESCRIPTION}\n).*?(?=^## )", re.DOTALL | re.MULTILINE)
    header, count = pattern.subn(lambda _: text, CONFIG["prHeader"], count=1)
    assert count == 1
    return {**CONFIG, "prHeader": header}


def test_planted_header_copied_from_the_template_is_refused():
    # The template leaves the Description to the author: a comment and no text.
    assert DESCRIPTION in PR_HEADINGS
    assert pr_header_problems({**CONFIG, "prHeader": PR_TEMPLATE}) == [f"{DESCRIPTION}: no text"]


@pytest.mark.parametrize(
    "text",
    [
        "\n",
        "\n  \t\n\n",
        "\n<!-- Summarize the changes and their architectural rationale. -->\n\n",
        "\n<!-- one -->\n<!-- two -->\n\n",
        "\n<!-- left open to the next heading\n\n",
        "\n### Notes\n\nText under a lower heading belongs to that heading.\n\n",
        "\n ### Notes\n\nOnly subsection text.\n\n",
        "\n###\n\nText under an empty heading belongs to that heading.\n\n",
    ],
    ids=[
        "blank",
        "whitespace",
        "comment",
        "two-comments",
        "open-comment",
        "lower-heading",
        "indented-heading",
        "empty-heading",
    ],
)
def test_planted_description_without_text_is_refused(text):
    assert pr_header_problems(with_description(text)) == [f"{DESCRIPTION}: no text"]


@pytest.mark.parametrize(
    "text",
    [
        "\nOne line.\n",
        "\n<!-- a note for maintainers -->\nRenovate proposes this update.\n\n",
        "\nText <!-- inline --> goes on.\n\n",
        "\n<!--\n### Maintainer instructions\n-->\n\nVisible description.\n\n",
        "\n    ### Four spaces make a code block, not a heading.\n\n",
    ],
    ids=["one-line", "comment-then-text", "inline-comment", "commented-heading", "code-block"],
)
def test_description_with_text_is_accepted(text):
    assert pr_header_problems(with_description(text)) == []


def test_preset_holds_only_what_is_the_same_in_every_repository():
    assert outside_the_preset(PRESET) == []


def test_no_value_stands_in_both_files():
    assert said_twice(CONFIG, PRESET) == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("enabledManagers", ["github-actions"]),
        ("pip-compile", {"managerFilePatterns": ["/^requirements/tools\\.txt$/"]}),
        ("ignorePaths", [".devcontainer/**"]),
        ("minimumReleaseAgee", "3 days"),
        ("rust-toolchain", SWITCH),
    ],
)
def test_planted_key_of_one_repository_is_refused_in_the_preset(key, value):
    preset = {**PRESET, key: value}
    assert outside_the_preset(preset) == [key]


@pytest.mark.parametrize("key", ["matchFileNames", "matchDepNames", "platformAutomerge"])
def test_planted_rule_for_one_repository_is_refused_in_the_preset(key):
    preset = copy.deepcopy(PRESET)
    preset["packageRules"][0][key] = ["x"]
    assert outside_the_preset(preset) == [f"packageRules[0].{key}"]


def test_planted_unknown_preset_manager_key_is_refused():
    """Both the preset and the consumer key list refuse a misspelt template."""
    preset = {"customManagers": [{"depNameTemplte": "other/tool"}]}
    assert outside_the_preset(preset) == ["customManagers[0].depNameTemplte"]
    assert unlisted_preset_keys(preset, PRESET_KEYS["keys"]) == ["customManagers[*].depNameTemplte"]


def test_planted_preset_file_is_refused():
    planted = json.loads((ROOT / PLANTED_PRESET).read_text(encoding="utf-8"))
    assert outside_the_preset(planted) == ["minimumReleaseAgee"]
    assert planted["automerge"] != PRESET["automerge"]


@pytest.mark.parametrize(
    ("key", "value"),
    [("minimumReleaseAge", "3 days"), ("automerge", False), ("description", ["x"])],
)
def test_planted_repeat_of_a_preset_value_is_refused(key, value):
    assert said_twice({**CONFIG, key: value}, PRESET) == [key]


def test_settings_sync_preset_switches_the_toolchain_manager_off_and_nothing_else():
    assert outside_settings_sync(SYNCED) == []
    assert {key: SYNCED[key] for key in HELD} == {"rust-toolchain": SWITCH}
    assert all(isinstance(line, str) and line for line in SYNCED["description"])


def test_no_preset_and_no_file_here_extends_the_settings_sync_preset():
    assert "extends" not in SYNCED
    assert not [
        entry for entry in PRESET["extends"] + CONFIG["extends"] if "settings-sync" in entry
    ]


@pytest.mark.parametrize(
    ("key", "value", "found"),
    [
        ("rust-toolchainn", SWITCH, ["rust-toolchainn"]),
        ("cargo", SWITCH, ["cargo"]),
        ("enabledManagers", ["cargo"], ["enabledManagers"]),
        ("extends", [REFERENCE], ["extends"]),
        (
            "packageRules",
            [{"matchManagers": ["rust-toolchain"], "enabled": False}],
            ["packageRules"],
        ),
        ("rust-toolchain", {"enabled": True}, ["rust-toolchain block"]),
        ("rust-toolchain", {}, ["rust-toolchain block"]),
        (
            "rust-toolchain",
            {**SWITCH, "managerFilePatterns": ["/^rust-toolchain$/"]},
            ["rust-toolchain block"],
        ),
    ],
)
def test_planted_change_of_the_settings_sync_preset_is_refused(key, value, found):
    assert outside_settings_sync({**SYNCED, key: value}) == found


def test_planted_settings_sync_file_is_refused():
    planted = json.loads((ROOT / PLANTED_SYNCED).read_text(encoding="utf-8"))
    assert outside_settings_sync(planted) == ["rust-toolchainn"]
    assert not HELD & set(planted)


def test_the_compiled_file_is_the_one_the_bot_is_pointed_at():
    assert any(pattern.search(TOOLS) for pattern in file_patterns(CONFIG["pip-compile"]))
    assert not any(
        pattern.search("requirements/tools.in") for pattern in file_patterns(CONFIG["pip-compile"])
    )


def test_header_of_the_compiled_file_is_one_the_bot_accepts():
    argv = header_command((ROOT / TOOLS).read_text(encoding="utf-8"))
    assert argv[:3] == ["uv", "pip", "compile"]
    assert refused(argv) == []
    assert f"--output-file={TOOLS}" in argv
    assert [arg for arg in argv[3:] if not arg.startswith("-")] == ["requirements/tools.in"]


def test_header_keeps_the_waiting_time_and_the_hashes():
    argv = header_command((ROOT / TOOLS).read_text(encoding="utf-8"))
    assert "--exclude-newer=P3D" in argv
    assert "--generate-hashes" in argv


def test_only_the_lock_cutoff_preset_skips_the_waiting_time_here():
    assert age_changes(CONFIG) == []
    assert nested_presets(CONFIG) == []
    assert age_changes(LOCK_CUTOFF) == [LOCK_REFRESH_RULE]
    assert preset_problems(LOCK_CUTOFF) == []


@pytest.mark.parametrize(
    ("planted", "found"),
    [
        ({"extends": [REFERENCE], "packageRules": [LOCK_REFRESH_RULE]}, []),
        ({"packageRules": [{"extends": ["local>x/y"]}]}, [["local>x/y"]]),
        ({"pip-compile": {"extends": ["local>x/y"]}}, [["local>x/y"]]),
        ({"gomod": {"packageRules": [{"extends": []}]}}, [[]]),
    ],
)
def test_planted_preset_below_the_top_level_is_seen(planted, found):
    assert nested_presets(planted) == found


@pytest.mark.parametrize(
    "change",
    [
        {"matchManagers": ["pip-compile", "github-actions"]},
        {"matchUpdateTypes": ["lockFileMaintenance", "minor"]},
        {"matchUpdateTypes": None},
        {"matchManagers": None},
        {"minimumReleaseAge": "3 days"},
    ],
)
def test_planted_wider_or_idle_lock_refresh_rule_is_refused(change):
    rule = {key: value for key, value in {**LOCK_REFRESH_RULE, **change}.items() if value}
    rule.setdefault("minimumReleaseAge", None)
    assert age_changes({"packageRules": [rule]}) != [LOCK_REFRESH_RULE]


@pytest.mark.parametrize(
    "planted",
    [
        {"minimumReleaseAge": None},
        {"pip-compile": {"minimumReleaseAge": None}},
        {"lockFileMaintenance": {"minimumReleaseAge": None}},
        {"packageRules": [{"minimumReleaseAgeBehaviour": "timestamp-optional"}]},
    ],
)
def test_planted_other_change_of_the_waiting_time_is_seen(planted):
    assert len(age_changes(planted)) == 1


def test_every_lock_the_bot_refreshes_waits_three_days_by_its_own_command():
    locks = refreshed_locks(tracked(ROOT), CONFIG)
    assert TOOLS in locks
    for name in locks:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert (name, cutoff_problems(header_command(text))) == (name, [])
    assert lock_cutoff.check_repository(ROOT) == ([f"{TOOLS}: --exclude-newer=P3D"], [])


def test_planted_lock_in_another_folder_is_found():
    config = {"pip-compile": {"managerFilePatterns": [r"/(^|/)x\.txt$/", r"/(^|/)lock$/"]}}
    names = ["apps/x.txt", "apps/lock", TOOLS]
    assert refreshed_locks(names, config) == ["apps/x.txt", "apps/lock"]


def test_planted_glob_for_the_locks_is_refused():
    config = {"pip-compile": {"managerFilePatterns": ["apps/*.txt"]}}
    with pytest.raises(LockCutoffError, match="unsupported file pattern"):
        refreshed_locks([TOOLS], config)


def test_no_uv_configuration_sets_a_cutoff_of_its_own():
    names = [name for name in tracked(ROOT) if Path(name).name in {"uv.toml", "pyproject.toml"}]
    assert "pyproject.toml" in names
    for name in names:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert (name, uv_cutoffs(name, text)) == (name, [])


@pytest.mark.parametrize(
    ("name", "text", "keys"),
    [
        ("uv.toml", 'exclude-newer = "P0D"', ["exclude-newer"]),
        (
            "requirements/uv.toml",
            'exclude-newer-package = { attrs = "2099-01-01T00:00:00Z" }',
            ["exclude-newer-package"],
        ),
        ("uv.toml", '[pip]\nexclude-newer = "P0D"', ["exclude-newer"]),
        ("uv.toml", '[[index]]\nname = "x"\nexclude-newer = "P0D"', ["exclude-newer"]),
        ("pyproject.toml", '[[tool.uv.index]]\nexclude-newer = "P0D"', ["exclude-newer"]),
        ("apps/pyproject.toml", '[tool.uv]\nexclude-newer = "P0D"', ["exclude-newer"]),
        ("pyproject.toml", '[tool.uv]\nexclude-newer = "P0D"', ["exclude-newer"]),
        ("pyproject.toml", '[tool.uv.pip]\nexclude-newer = "P0D"', ["exclude-newer"]),
        ("apps/pyproject.toml", '[tool.other]\nexclude-newer = "P0D"', []),
        ("uv.toml", "offline = true", []),
    ],
)
def test_planted_cutoff_in_a_uv_configuration_is_seen(name, text, keys):
    assert uv_cutoffs(name, text) == keys


@pytest.mark.parametrize(
    ("planted", "problems"),
    [
        ("", ["0 cutoffs"]),
        ("--exclude-newer=P2D", ["--exclude-newer=P2D"]),
        ("--exclude-newer=P0D", ["--exclude-newer=P0D"]),
        ("--exclude-newer=PT72H", ["--exclude-newer=PT72H"]),
        ("--exclude-newer=2026-12-24", ["--exclude-newer=2026-12-24"]),
        ("--exclude-newer P3D", ["--exclude-newer"]),
        ("--exclude-newer=P3DT0H", ["--exclude-newer=P3DT0H"]),
        ("--exclude-newer=P3D --exclude-newer=P0D", ["2 cutoffs"]),
        (
            "--exclude-newer=P3D --exclude-newer-package=attrs=P0D",
            ["--exclude-newer-package=attrs=P0D"],
        ),
        ("--exclude-newer=P3D", []),
        ("--exclude-newer=P14D", []),
    ],
)
def test_planted_lock_command_needs_a_cutoff_of_three_days(planted, problems):
    text = (ROOT / TOOLS).read_text(encoding="utf-8")
    assert text.count(" --exclude-newer=P3D ") == 1
    text = text.replace(" --exclude-newer=P3D ", f" {planted} " if planted else " ")
    assert cutoff_problems(header_command(text)) == problems


def test_header_is_the_command_of_the_makefile():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = re.search(r"^requirements:\n((?:\t.*\n)+)", makefile, re.M)
    assert recipe
    command = shlex.split(recipe[1].replace("\\\n", " "))
    command.remove("--quiet")
    assert command == header_command((ROOT / TOOLS).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "option",
    [
        "--no-header",
        "--no-annotate",
        "--quiet",
        "-o requirements/tools.txt",
        "--python-version 3.12",
        "--exclude-newer 2026-10-08T00:00:00Z",
        "--generate-hashes=yes",
    ],
)
def test_planted_header_option_is_refused(option):
    text = f"# made by uv:\n#    uv pip compile --universal {option} requirements/tools.in\n"
    assert refused(header_command(text)) == [option.split()[0]]


def test_planted_file_without_header_has_no_command():
    with pytest.raises(HeaderError, match="no command in the header"):
        header_command("attrs==26.1.0 \\\n    --hash=sha256:00\n")


def test_every_image_a_workflow_runs_is_read_by_the_bot():
    lines = 0
    for path in workflows():
        text = (ROOT / path).read_text(encoding="utf-8")
        assert len(image_matches(path, text)) == len(image_lines(text)), path
        lines += len(image_lines(text))
    assert lines == 1


def test_licence_image_is_read_with_its_release_and_its_digest():
    (found,) = image_matches(LICENCE, (ROOT / LICENCE).read_text(encoding="utf-8"))
    assert found["depName"] == "docker.io/fsfe/reuse"
    assert re.fullmatch(r"\d+\.\d+\.\d+", found["currentValue"])
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", found["currentDigest"])
    assert CONFIG["customManagers"][0]["datasourceTemplate"] == "docker"


def planted_licence(old: str, new: str) -> str:
    text = (ROOT / LICENCE).read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    return text.replace(old, new)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f"        # release {PINNED_RELEASE}\n", ""),
        (f"        # release {PINNED_RELEASE}\n", f"        # the release is {PINNED_RELEASE}\n"),
        ("docker.io/fsfe/reuse@sha256:", f"docker.io/fsfe/reuse:{PINNED_RELEASE}@sha256:"),
        ("docker.io/fsfe/reuse@", "docker.io/other/reuse@"),
        ("        uses: docker://", "        env: {}\n        uses: docker://"),
    ],
)
def test_planted_image_line_is_not_read(old, new):
    text = planted_licence(old, new)
    assert len(image_lines(text)) == 1
    assert image_matches(LICENCE, text) == []


def test_planted_image_in_another_workflow_is_not_read():
    text = (ROOT / LICENCE).read_text(encoding="utf-8")
    assert image_matches(".github/workflows/ci.yml", text) == []


@pytest.mark.parametrize("kind", ["docker", "github-runner"])
def test_actions_manager_proposes_no_image_and_no_machine(kind):
    rule = {"matchManagers": ["github-actions"], "matchDepTypes": [kind], "enabled": False}
    kept = [{key: entry[key] for key in rule if key in entry} for entry in rules()]
    assert rule in kept


PLANTED_PINS = ROOT / "tests/fixtures/update-bot/planted-tool-pins"
PIN_ENV = "tools/tool-versions.env"
TOOL_PINS = {
    "CARGO_DENY": ("EmbarkStudios/cargo-deny", "0.20.2"),
    "CARGO_SEMVER_CHECKS": ("obi1kenobi/cargo-semver-checks", "0.40.0"),
    "GITLEAKS": ("gitleaks/gitleaks", "8.20.0"),
    "GOLANGCI_LINT": ("golangci/golangci-lint", "2.1.0"),
    "TRIVY": ("aquasecurity/trivy", "0.60.0"),
    "CARGO_MUTANTS": ("sourcefrog/cargo-mutants", "25.0.0"),
}


def test_preset_tool_managers_read_only_workflows_and_version_files():
    """Each tool has one release manager and strips either spelling of the tag."""
    assert len(TOOL_MANAGERS) == len(TOOL_PINS)
    expected = {dep for dep, _ in TOOL_PINS.values()}
    assert {m["depNameTemplate"] for m in TOOL_MANAGERS} == expected
    for manager in TOOL_MANAGERS:
        assert manager["customType"] == "regex"
        assert manager["datasourceTemplate"] == "github-releases"
        assert manager["description"].strip()
        extract = python_pattern(manager["extractVersionTemplate"])
        for tag in ("0.22.3", "v0.22.3"):
            assert extract.fullmatch(tag)["version"] == "0.22.3"
        paths = file_patterns(manager)
        for path in (GATE, "sub/.github/workflows/build.yaml", PIN_ENV, "tool-versions.env"):
            assert any(pattern.search(path) for pattern in paths), path
        for path in (
            "ci.yml",
            GATE + ".bak",
            ".github/workflows/sub/a.yml",
            "my-tool-versions.env",
        ):
            assert not any(pattern.search(path) for pattern in paths), path


@pytest.mark.parametrize(
    ("path", "tools"), [(GATE, tuple(TOOL_PINS)), (PIN_ENV, ("GITLEAKS", "GOLANGCI_LINT"))]
)
def test_preset_updates_every_version_occurrence_inside_each_archive_pin(path, tools):
    """The archive URL follows the pin. Digests and versions outside the match stay put."""
    text = (PLANTED_PINS / path).read_text(encoding="utf-8")
    text += "\n# Outside the pins: " + " ".join(TOOL_PINS[tool][1] for tool in tools)
    matches = manager_matches(PRESET_MANAGERS, path, text)
    assert len(matches) == len(tools)
    for tool, (manager, match) in zip(
        tools, sorted(matches, key=lambda pair: pair[1].start()), strict=True
    ):
        dep, version = TOOL_PINS[tool]
        assert manager["depNameTemplate"] == dep
        assert match.groupdict() == {"currentValue": version}
        line = f'  {tool}_VERSION: "{version}"' if path == GATE else f"{tool}_VERSION={version}"
        assert match[0].lstrip("\n").startswith(line + "\n")
        expected = text.replace(line, line.replace(version, "99.0.0"))
        if path == PIN_ENV and tool == "GITLEAKS":
            base = f"# sha256-of: https://github.com/{dep}/releases/download"
            url = f"{base}/v{version}/gitleaks_{version}_linux_x64.tar.gz"
            assert url in match[0]
            expected = expected.replace(url, url.replace(version, "99.0.0"))
        replaced = match[0].replace(version, "99.0.0")
        updated = text[: match.start()] + replaced + text[match.end() :]
        assert updated == expected


@pytest.mark.parametrize("tool", TOOL_PINS)
def test_preset_accepts_only_archive_checksum_names(tool):
    """The platform can flank SHA256 on either side. Image keys never identify an archive."""
    prefix = f"{tool}_VERSION=1.2.3\n{tool}_"
    digest = "=" + "a" * 64
    for name in (
        "SHA256",
        "SHA256_LINUX",
        "MACOS_SHA256",
        "SHA256_DARWIN_ARM64",
        "WINDOWS_X64_MSVC_SHA256",
        "SHA256_LINUX_X86_64_GNU",
        "LINUX_AMD64_MUSL_SHA256",
        "SHA256_MACOS_AARCH64",
    ):
        assert len(manager_matches(PRESET_MANAGERS, PIN_ENV, prefix + name + digest)) == 1, name
    for name in (
        "IMAGE_SHA256",
        "SHA256_IMAGE",
        "LINUX_IMAGE_SHA256",
        "SHA256_LINUX_IMAGE",
        "LINUX_X64_IMAGE_SHA256",
        "SHA256_WINDOWS_ARM64_IMAGE",
        "X64_SHA256",
        "SHA256_LINUX_",
    ):
        assert not manager_matches(PRESET_MANAGERS, PIN_ENV, prefix + name + digest), name


@pytest.mark.parametrize("tool", TOOL_PINS)
@pytest.mark.parametrize("path", [GATE, PIN_ENV])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_preset_trailing_comments_require_whitespace(tool, path, eol):
    """Both assignments accept a separated comment and reject an attached hash."""
    digest = "a" * 64
    if path == GATE:
        version = f'  {tool}_VERSION: "1.2.3"'
        checksum = f'  {tool}_SHA256: "{digest}"'
    else:
        version = f"{tool}_VERSION=1.2.3"
        checksum = f"{tool}_SHA256={digest}"
    for first, last in ((" # release", ""), ("", "\t# archive"), ("\t# release", " # archive")):
        text = version + first + eol + checksum + last + eol
        ((_, match),) = manager_matches(PRESET_MANAGERS, path, text)
        assert match[0] == text
        assert match.groupdict() == {"currentValue": "1.2.3"}
    for text in (version + "#x" + eol + checksum, version + eol + checksum + "#x"):
        assert not manager_matches(PRESET_MANAGERS, path, text), text


@pytest.mark.parametrize(("tool", "pin"), TOOL_PINS.items())
def test_removing_a_preset_manager_leaves_its_tool_unmatched(tool, pin):
    """No other manager reads the removed manager's version line."""
    text = (PLANTED_PINS / GATE).read_text(encoding="utf-8")
    others = [m for m in PRESET_MANAGERS if m["depNameTemplate"] != pin[0]]
    matches = manager_matches(others, GATE, text)
    assert len(matches) == len(TOOL_PINS) - 1
    assert all(f"{tool}_VERSION:" not in match[0] for _, match in matches)


@pytest.mark.parametrize("tool", TOOL_PINS)
def test_preset_requires_a_bare_version_and_its_own_complete_archive_digest(tool):
    """Full-line comments may intervene. Other assignments and malformed pins break the pair."""
    version = f"{tool}_VERSION='1.2.3'\r\n"
    digest = f"{tool}_LINUX_X64_SHA256=" + "a" * 64
    good = version + "# archive\r\n" + digest
    assert len(manager_matches(PRESET_MANAGERS, PIN_ENV, good)) == 1
    for text in (
        "PREFIX_" + version + digest,
        version.replace("1.2.3", "v1.2.3") + digest,
        version.replace("1.2.3", "1.2.3-rc1") + digest,
        version + "OTHER=1\n" + digest,
        version + digest.replace(tool, "OTHER"),
        version + digest.replace("SHA256", "DIGEST"),
        version + digest[:-1],
        version + digest + "a",
        version + digest[:-1] + "z",
        version,
    ):
        assert not manager_matches(PRESET_MANAGERS, PIN_ENV, text), text


def test_preset_leaves_this_repository_to_its_own_managers(monkeypatch):
    """Scan tracked inputs outside the planted consumer, ignored by config:recommended."""
    monkeypatch.chdir(ROOT)
    paths = [pattern for manager in PRESET_MANAGERS for pattern in file_patterns(manager)]
    for raw in osv_locks.tracked_files():
        path = raw.decode("utf-8")
        if not any(pattern.search(path) for pattern in paths):
            continue
        source = ROOT / path
        if source.is_relative_to(PLANTED_PINS):
            continue
        assert not manager_matches(TOOL_MANAGERS, path, source.read_text(encoding="utf-8")), path
    text = (ROOT / GATE).read_text(encoding="utf-8")
    planted = text.replace('GITLEAKS_VERSION: "v', 'GITLEAKS_VERSION: "')
    assert manager_matches(PRESET_MANAGERS, GATE, planted)


def engine_pins(path: str, text: str) -> list[dict]:
    """What the shared engine manager reads in one file."""
    managers = [m for m in PRESET_MANAGERS if m["depNameTemplate"] == ENGINE_PIN]
    assert len(managers) == 1
    return [match.groupdict() for _, match in manager_matches(managers, path, text)]


def test_engine_manager_reads_the_pin_of_this_repository():
    """The digest in the workflow follows main of the engine repository."""
    pins = engine_pins(GATE, (ROOT / GATE).read_text(encoding="utf-8"))
    assert len(pins) == 1
    assert re.fullmatch(r"[0-9a-f]{40}", pins[0]["currentDigest"])
    (manager,) = (m for m in PRESET_MANAGERS if m["depNameTemplate"] == ENGINE_PIN)
    assert manager["currentValueTemplate"] == "main"
    assert manager["datasourceTemplate"] == "git-refs"
    assert manager["packageNameTemplate"] == "https://github.com/tekmora/praetor"


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("  PRAETOR_COMMIT: {sha}", 1),
        ('  PRAETOR_REF: "{sha}" # engine', 1),
        ("PRAETOR_REF='{sha}'\r", 1),
        ("  PRAETOR_REF: " + "a" * 7, 1),
        ("  PRAETOR_REF: " + "a" * 6, 0),
        ("  PRAETOR_REF: {sha}a", 0),
        ("  PRAETOR_COMMIT: " + "a" * 39, 0),
        ("  PRAETOR_REF: main", 0),
        ("  PRAETOR_REF: ${{{{ inputs.praetor-ref }}}}", 0),
        ("  OTHER_REF: {sha}", 0),
        ("  # PRAETOR_REF: {sha}", 0),
    ],
)
def test_engine_manager_reads_only_a_pinned_commit(line, found):
    text = "env:\n" + line.format(sha="b" * 40) + "\n"
    assert len(engine_pins(GATE, text)) == found
    assert engine_pins("tools/engine.env", text) == []


def test_the_engine_pin_moves_while_other_engine_packages_stay():
    """The adoption pull request moves the engine packages; only the workflow pin is proposed."""
    pin = ("custom.regex", "git-refs", "digest", "https://github.com/tekmora/praetor", None)
    assert disabled_package_rules(PRESET, *pin) == []
    for package in (
        "github.com/cordanaLLM/praetor",
        "github.com/cordanaLLM/praetor/cmd/standardsctl",
        "github.com/tekmora/praetor",
        "github.com/tekmora/praetor/cmd/standardsctl",
        "tekmora/praetor",
        "cordanaLLM/praetor",
    ):
        found = disabled_package_rules(PRESET, "gomod", "go", "minor", package, "require")
        assert [rule["description"].split(":")[0] for rule in found] == ["praetor-managed engine"]
    assert disabled_package_rules(PRESET, "gomod", "go", "minor", "tekmora/other", "require") == []


def test_shared_file_rule_names_only_the_files_the_engine_writes_everywhere():
    found = [rule for rule in PRESET["packageRules"] if "matchFileNames" in rule]
    assert [(rule["matchFileNames"], rule["enabled"]) for rule in found] == [(ENGINE_FILES, False)]
    image = ("dockerfile", "docker", "digest", "docker.io/library/debian", "stage")
    assert disabled_package_rules(PRESET, *image, ENGINE_FILES[1]) == found
    assert disabled_package_rules(PRESET, *image, "Dockerfile") == []
    planted = copy.deepcopy(PRESET)
    (rule,) = (rule for rule in planted["packageRules"] if "matchFileNames" in rule)
    rule["matchFileNames"].append(".github/workflows/reuse.yml")
    number = planted["packageRules"].index(rule)
    assert outside_the_preset(planted) == [f"packageRules[{number}].matchFileNames"]


def test_first_custom_manager_is_the_licence_manager():
    first = CONFIG["customManagers"][0]
    assert first["description"].startswith("The licence tool image")
    assert first["datasourceTemplate"] == "docker"
    assert first["managerFilePatterns"] == ["/^\\.github/workflows/licence\\.yml$/"]


def test_custom_tool_managers_declare_github_release_attachments():
    managers = tool_managers()
    assert len(managers) == 4
    for manager in managers:
        assert manager["datasourceTemplate"] == "github-release-attachments"
    assert {manager["depNameTemplate"] for manager in managers} == {
        "rhysd/actionlint",
        "gitleaks/gitleaks",
        "google/osv-scanner",
    }


def test_a_checksum_pin_reads_the_release_tag_itself():
    """The datasource fetches releases/tags/<currentValue> to map the checksum.

    A version stripped of its v by extractVersion names no release there, and
    the bot then proposes the version with no checksum.
    """
    for manager in tool_managers():
        if "(?<currentDigest>" in manager["matchStrings"][0]:
            assert "extractVersionTemplate" not in manager
            assert "(?<currentValue>v" in manager["matchStrings"][0]
        else:
            assert manager["extractVersionTemplate"] == "^v(?<version>.+)$"


def test_actionlint_is_read_with_release_and_checksum_in_gate_and_makefile():
    gate_text = (ROOT / GATE).read_text(encoding="utf-8")
    make_text = (ROOT / MAKEFILE).read_text(encoding="utf-8")

    ci_matches = [
        groups
        for mgr, groups in tool_matches(GATE, gate_text)
        if mgr["depNameTemplate"] == "rhysd/actionlint"
    ]
    assert len(ci_matches) == 1
    ci_actionlint = ci_matches[0]
    assert re.fullmatch(r"v\d+\.\d+\.\d+", ci_actionlint["currentValue"])
    assert re.fullmatch(r"[0-9a-f]{64}", ci_actionlint["currentDigest"])

    make_matches = [
        groups
        for mgr, groups in tool_matches(MAKEFILE, make_text)
        if mgr["depNameTemplate"] == "rhysd/actionlint"
    ]
    assert len(make_matches) == 1
    make_actionlint = make_matches[0]
    assert re.fullmatch(r"\d+\.\d+\.\d+", make_actionlint["currentValue"])

    assert ci_actionlint["currentValue"] == "v" + make_actionlint["currentValue"]


@pytest.mark.parametrize(
    ("path", "dep_name"),
    [
        pytest.param(GATE, "gitleaks/gitleaks", id="gitleaks_in_gate"),
        pytest.param(SECRET_SCAN, "gitleaks/gitleaks", id="gitleaks_in_secret_scan"),
        pytest.param(WORKFLOW_CHECK, "rhysd/actionlint", id="actionlint_in_workflow_check"),
    ],
)
def test_tool_is_read_with_release_and_checksum(path, dep_name):
    text = (ROOT / path).read_text(encoding="utf-8")
    matches = [
        groups for mgr, groups in tool_matches(path, text) if mgr["depNameTemplate"] == dep_name
    ]
    assert len(matches) == 1
    tool = matches[0]
    assert re.fullmatch(r"v\d+\.\d+\.\d+", tool["currentValue"])
    assert re.fullmatch(r"[0-9a-f]{64}", tool["currentDigest"])


@pytest.mark.parametrize(
    ("dep_name", "path", "new_version"),
    [
        ("rhysd/actionlint", GATE, "v1.7.13"),
        ("rhysd/actionlint", WORKFLOW_CHECK, "v1.7.13"),
        ("rhysd/actionlint", MAKEFILE, "1.7.13"),
        ("gitleaks/gitleaks", GATE, "v8.30.2"),
        ("gitleaks/gitleaks", SECRET_SCAN, "v8.30.2"),
    ],
)
def test_auto_replace_string_template_renders_and_rematches(dep_name, path, new_version):
    managers = [
        m
        for m in tool_managers()
        if m["depNameTemplate"] == dep_name
        and any(pattern.search(path) for pattern in file_patterns(m))
    ]
    assert len(managers) == 1
    manager = managers[0]
    template = manager.get("autoReplaceStringTemplate")
    assert template, f"missing autoReplaceStringTemplate for {dep_name} in {path}"

    rendered = template.replace(
        "{{{replace '^v' '' newValue}}}", new_version.removeprefix("v")
    ).replace("{{{newValue}}}", new_version)
    assert "{{" not in rendered.replace("{{{newDigest}}}", "")
    fake_digest = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    if "{{{newDigest}}}" in template:
        rendered = rendered.replace("{{{newDigest}}}", fake_digest)

    pattern = python_pattern(manager["matchStrings"][0])
    matches = list(pattern.finditer(rendered))
    assert len(matches) == 1
    matched_groups = matches[0].groupdict()
    assert matched_groups["currentValue"] == new_version
    if "{{{newDigest}}}" in template:
        assert matched_groups["currentDigest"] == fake_digest

    original_text = (ROOT / path).read_text(encoding="utf-8")
    (orig_match,) = pattern.finditer(original_text)
    old_version = orig_match.group("currentValue")
    assert old_version not in rendered


def planted_gate(old: str, new: str) -> str:
    text = (ROOT / GATE).read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    return text.replace(old, new)


def planted_makefile(old: str, new: str) -> str:
    text = (ROOT / MAKEFILE).read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    return text.replace(old, new)


@pytest.mark.parametrize(
    ("old", "new", "dep_name"),
    [
        (
            (
                "  # SHA-256 of actionlint_1.7.12_linux_amd64.tar.gz, "
                "from the release's checksum file.\n"
            ),
            "  # checksum of actionlint_1.7.12_linux_amd64.tar.gz\n",
            "rhysd/actionlint",
        ),
        (
            (
                "  # SHA-256 of actionlint_1.7.12_linux_amd64.tar.gz, "
                "from the release's checksum file.\n"
            ),
            "",
            "rhysd/actionlint",
        ),
        (
            (
                "  # SHA-256 of gitleaks_8.30.1_linux_x64.tar.gz, "
                "from the release's checksum file.\n"
            ),
            "  # checksum of gitleaks_8.30.1_linux_x64.tar.gz\n",
            "gitleaks/gitleaks",
        ),
        (
            (
                "  # SHA-256 of gitleaks_8.30.1_linux_x64.tar.gz, "
                "from the release's checksum file.\n"
            ),
            "",
            "gitleaks/gitleaks",
        ),
        (
            (
                '  ACTIONLINT_VERSION: "v1.7.12"\n'
                "  # SHA-256 of actionlint_1.7.12_linux_amd64.tar.gz, "
                "from the release's checksum file.\n"
                f'  ACTIONLINT_SHA256: "{ACTIONLINT_SHA}"\n'
            ),
            (
                '  ACTIONLINT_VERSION: "v1.7.12"\n'
                "  # SHA-256 of actionlint_1.7.12_linux_amd64.tar.gz, "
                "from the release's checksum file.\n"
                '  OTHER_VAR: "value"\n'
                f'  ACTIONLINT_SHA256: "{ACTIONLINT_SHA}"\n'
            ),
            "rhysd/actionlint",
        ),
        (
            (
                '  GITLEAKS_VERSION: "v8.30.1"\n'
                "  # SHA-256 of gitleaks_8.30.1_linux_x64.tar.gz, "
                "from the release's checksum file.\n"
                f'  GITLEAKS_SHA256: "{GITLEAKS_SHA}"\n'
            ),
            (
                '  GITLEAKS_VERSION: "v8.30.1"\n'
                "  # SHA-256 of gitleaks_8.30.1_linux_x64.tar.gz, "
                "from the release's checksum file.\n"
                '  OTHER_VAR: "value"\n'
                f'  GITLEAKS_SHA256: "{GITLEAKS_SHA}"\n'
            ),
            "gitleaks/gitleaks",
        ),
        (
            '  ACTIONLINT_VERSION: "v1.7.12"\n',
            '  ACTIONLINT_VERSION: "1.7.12"\n',
            "rhysd/actionlint",
        ),
        ('  GITLEAKS_VERSION: "v8.30.1"\n', '  GITLEAKS_VERSION: "8.30.1"\n', "gitleaks/gitleaks"),
    ],
)
def test_planted_ci_tool_pin_is_not_read(old, new, dep_name):
    text = planted_gate(old, new)
    matches = [m for mgr, m in tool_matches(GATE, text) if mgr["depNameTemplate"] == dep_name]
    assert matches == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("ACTIONLINT_VERSION := 1.7.12\n", "ACTIONLINT_VER := 1.7.12\n"),
        ("ACTIONLINT_VERSION := 1.7.12\n", "ACTIONLINT_VERSION = 1.7.12\n"),
        ("ACTIONLINT_VERSION := 1.7.12\n", ""),
    ],
)
def test_planted_makefile_tool_pin_is_not_read(old, new):
    text = planted_makefile(old, new)
    matches = [
        m for mgr, m in tool_matches(MAKEFILE, text) if mgr["depNameTemplate"] == "rhysd/actionlint"
    ]
    assert matches == []


HUB_MODULES = "hub/modules.toml"


def test_hub_module_manager_reads_every_pin():
    """The custom Go manager reads every [[modules]] pin in hub/modules.toml and rematches."""
    managers = hub_module_managers()
    assert len(managers) == 1
    assert managers[0]["customType"] == "regex"
    assert managers[0]["managerFilePatterns"] == [r"/^hub/modules\.toml$/"]

    raw = (ROOT / HUB_MODULES).read_text(encoding="utf-8")
    declared = tomllib.loads(raw)["modules"]
    matches = manager_matches(managers, HUB_MODULES, raw)
    assert [m.groupdict() for _, m in matches] == [
        {"depName": entry["module"], "currentValue": entry["version"]} for entry in declared
    ]

    first_match = matches[0][1]
    old_version = first_match.group("currentValue")
    replaced_span = first_match.group(0).replace(old_version, "v9.8.7")
    updated = raw[: first_match.start()] + replaced_span + raw[first_match.end() :]
    expected = [
        {"depName": entry["module"], "currentValue": entry["version"]} for entry in declared
    ]
    expected[0]["currentValue"] = "v9.8.7"
    assert hub_module_matches(HUB_MODULES, updated) == expected


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("modules.toml", 'module = "github.com/golusoris/golusoris"\nversion = "v0.23.1"\n'),
        (
            "sub/hub/modules.toml",
            'module = "github.com/golusoris/golusoris"\nversion = "v0.23.1"\n',
        ),
        (HUB_MODULES, 'module = "github.com/golusoris/golusoris"\nversion = "0.23.1"\n'),
        (HUB_MODULES, 'module = "github.com/golusoris/golusoris"\nversion = "v0.23"\n'),
        (
            HUB_MODULES,
            'module = "github.com/golusoris/golusoris"\nname = "x"\nversion = "v0.23.1"\n',
        ),
        (HUB_MODULES, '# module = "github.com/golusoris/golusoris"\nversion = "v0.23.1"\n'),
    ],
)
def test_planted_hub_module_pin_is_not_read(path: str, text: str):
    """Malformed or misplaced hub module pins are ignored by the custom Go manager."""
    assert hub_module_matches(path, text) == []


def _literal_entries(node: ast.AST):
    """Yield option keys assigned literal values or given literal fallbacks."""
    match node:
        case ast.Dict(keys=keys, values=values):
            for key, value in zip(keys, values, strict=True):
                if isinstance(key, ast.Constant) and isinstance(value, ast.Constant):
                    yield key.value
        case ast.keyword(arg=key, value=ast.Constant()):
            yield key
        case ast.Assign(
            targets=[ast.Subscript(slice=ast.Constant(value=key))], value=ast.Constant()
        ):
            yield key
        case ast.Call(
            func=ast.Attribute(attr="get" | "setdefault"),
            args=[ast.Constant(value=key), ast.Constant()],
        ):
            yield key


def _inline_defaults(source: str) -> set[str]:
    """Follow local helpers and constants reachable from batch_branch, excluding test data."""
    definitions = {}
    for statement in ast.parse(source).body:
        match statement:
            case ast.FunctionDef(name=name) | ast.Assign(targets=[ast.Name(id=name)]):
                definitions[name] = statement
            case ast.AnnAssign(target=ast.Name(id=name)):
                definitions[name] = statement
    keys = {path.rsplit(".", 1)[-1] for path in RENOVATE_FACTS}
    pending = {"batch_branch"}
    found = set()
    for _ in range(len(definitions)):
        if not pending:
            break
        definition = definitions.pop(pending.pop())
        for node in ast.walk(definition):
            if isinstance(node, ast.Name) and node.id in definitions:
                pending.add(node.id)
            found.update(_literal_entries(node))
    return keys & found


def test_branch_defaults_fact_limit(monkeypatch):
    """Read the last allowed fact and reject overflow instead of truncating it."""
    facts = {f"fact{i}": {"value": True} for i in range(MAX_FACTS)}
    monkeypatch.setitem(globals(), "RENOVATE_FACTS", facts)
    assert len(_branch_defaults("pin")) == MAX_FACTS
    facts["overflow"] = {"value": False}
    with pytest.raises(ValueError, match="facts"):
        _branch_defaults("pin")


def test_batch_branch_defaults_come_from_fixture():
    """No recorded default may be set literally by the emulation."""
    assert _inline_defaults(Path(__file__).read_text(encoding="utf-8")) == set()


def test_planted_inline_branch_default_is_refused():
    """Replay the former inline schedule default on a copy of this module."""
    source = Path(__file__).read_text(encoding="utf-8")
    planted, count = re.subn(
        r"(?m)^    current: dict = .+$", '    current: dict = {"updateNotScheduled": True}', source
    )
    assert count == 1
    assert "updateNotScheduled" in _inline_defaults(planted)


def test_planted_helper_and_constant_defaults_are_refused():
    """Follow a helper through to its module-level defaults, ignoring unrelated data."""
    planted = """
EXAMPLE = {"updateNotScheduled": True}
PINS = {"groupSlug": "example"}
def defaults():
    return dict(PINS, groupName="Example")
def batch_branch():
    return defaults()
"""
    assert _inline_defaults(planted) == {"groupName", "groupSlug"}


@pytest.mark.parametrize("kind", ["pin", "pinDigest"])
def test_branch_reads_each_update_type_independently(kind, monkeypatch):
    """A changed fixture affects the named type even when the real defaults coincide."""
    monkeypatch.setitem(RENOVATE_FACTS[f"{kind}.groupSlug"], "value", "separate")
    monkeypatch.setitem(RENOVATE_FACTS["updateNotScheduled"], "value", False)
    assert batch_branch({}, "npm", "npm", "example", kind) == ("separate", False)


def test_preset_batches_non_major_updates_per_manager():
    assert batch_problems(PRESET) == []
    assert batch_branch_problems(PRESET) == []
    assert consumer_group_problems(PRESET) == []
    assert templated_group_slug_problems(PRESET) == []


@pytest.mark.parametrize(
    ("name", "rules", "dependency", "expected_topic"),
    CONSUMER_GROUP_CASES,
    ids=[case[0] for case in CONSUMER_GROUP_CASES],
)
def test_consumer_group_positive_negative_and_boundary(name, rules, dependency, expected_topic):
    assert batch_branch(layered(PRESET, rules), *dependency)[0] == expected_topic, name


@pytest.mark.parametrize(
    ("label", "slug", "group_name", "manager", "expected"),
    BRANCH_TOPIC_CASES,
    ids=[case[0] for case in BRANCH_TOPIC_CASES],
)
def test_branch_topic_matches_renovate_generate_branch_name(
    label, slug, group_name, manager, expected
):
    assert _branch_topic(manager, group_name, slug) == expected, label


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{{manager}} tooling", "manager-tooling"),
        ("{{{groupName}}}", "groupname"),
        ("  npm  Tooling ", "npm-tooling"),
    ],
)
def test_slugify_matches_measured_slugify_output(text, expected):
    assert _slugify(text) == expected


@pytest.mark.parametrize("text", ["a$b", "a & b", "Ünï tools"])
def test_slugify_refuses_text_slugify_maps(text):
    with pytest.raises(ValueError, match="slugify maps"):
        _slugify(text)


def test_manager_non_major_group_slug_matches_the_group_name_slug():
    planted = copy.deepcopy(PRESET)
    planted["packageRules"][1]["groupSlug"] = "{{manager}}-non-major"
    assert consumer_group_problems(planted) == []
    assert batch_branch_problems(planted) == batch_branch_problems(PRESET)


def test_planted_batch_rule_without_group_slug_is_refused():
    planted = copy.deepcopy(PRESET)
    planted["packageRules"][1].pop("groupSlug", None)
    assert consumer_group_problems(planted) == [
        "templated-group-without-slug-npm",
        "templated-group-without-slug-gomod",
    ]
    assert templated_group_slug_problems(planted) == ["packageRules[1]"]


def test_pin_managers_have_distinct_batch_branch_topics():
    npm_topic = batch_branch(PRESET, "npm", "npm", "@types/node", "pin")
    gh_topic = batch_branch(PRESET, "github-actions", "github-tags", "actions/checkout", "pin")
    assert npm_topic[0] == "npm-pins-and-digests"
    assert gh_topic[0] == "github-actions-pins-and-digests"
    assert npm_topic[0] != gh_topic[0]


@pytest.mark.parametrize(
    ("name", "dependency", "expected"),
    BATCH_BRANCH_CASES,
    ids=[case[0] for case in BATCH_BRANCH_CASES],
)
def test_batch_branch_positive_negative_and_boundary_cases(name, dependency, expected):
    assert batch_branch(PRESET, *dependency) == expected, name


@pytest.mark.parametrize(
    "dependency",
    list(BATCH_OWN),
    ids=[f"own:{manager}:{kind}" for manager, _, _, kind in BATCH_OWN],
)
def test_batch_branch_own_release_schedule_empty(dependency):
    assert batch(PRESET, *dependency)[1] == []


@pytest.mark.parametrize(
    ("case", "problems"),
    [
        (
            "no-group-slug",
            [
                "pin-npm",
                "pin-github-actions",
                "pindigest-github-actions",
                "outside-flag:github-actions:digest",
                "outside-flag:npm:pin",
                "outside-flag:github-actions:pinDigest",
            ],
        ),
        (
            "update-not-scheduled-false",
            [
                *[row[0] for row in BATCH_BRANCH_POSITIVE],
                *[row[0] for row in BATCH_BRANCH_OUTSIDE_FLAG],
                "own-pin-npm",
            ],
        ),
    ],
    ids=["no-group-slug", "update-not-scheduled-false"],
)
def test_planted_batch_branch_defect_is_refused(case, problems):
    """Missing batch groupSlug or planted updateNotScheduled false is refused."""
    planted = copy.deepcopy(PRESET)
    match case:
        case "no-group-slug":
            planted["packageRules"][2].pop("groupSlug")
        case "update-not-scheduled-false":
            planted["packageRules"][1]["updateNotScheduled"] = False
        case _:
            pytest.fail(f"unknown planted case: {case}")
    assert batch_branch_problems(planted) == problems


def test_preset_proposes_every_update_at_any_time():
    """The preset imposes no schedule window on outside, major, or own updates."""
    assert schedule_problems(PRESET) == []


@pytest.mark.parametrize(
    ("case", "problems"),
    [
        ("batch-monday-window", [row[0] for row in BATCH_CASES[:7]]),
        ("top-level-monday-window", [row[0] for row in BATCH_CASES[:13]]),
        ("major-rule-window", [row[0] for row in BATCH_CASES[7:13]]),
    ],
    ids=["batch-monday-window", "top-level-monday-window", "major-rule-window"],
)
def test_planted_preset_schedule_window_is_refused(case, problems):
    """Any preset schedule window on batches, top level, or majors is refused."""
    planted = copy.deepcopy(PRESET)
    match case:
        case "batch-monday-window":
            planted["packageRules"][1]["schedule"] = MONDAY_WINDOW
        case "top-level-monday-window":
            planted["schedule"] = MONDAY_WINDOW
        case "major-rule-window":
            planted["packageRules"].append(
                {"matchUpdateTypes": ["major"], "schedule": MONDAY_WINDOW}
            )
        case _:
            pytest.fail(f"unknown planted case: {case}")
    assert schedule_problems(planted) == problems


@pytest.mark.parametrize(
    ("name", "dependency", "expected"), BATCH_CASES, ids=[case[0] for case in BATCH_CASES]
)
def test_batch_positive_negative_and_boundary_cases(name, dependency, expected):
    assert batch(PRESET, *dependency) == expected, name


MERGED_BATCH = [row for row in BATCH_CASES[:7] if row[2][0].endswith(" non-major")]
UNDATED_BATCH = [row for row in BATCH_CASES[:7] if row[2][0].endswith(" pins and digests")]


def test_two_managers_have_different_batch_groups():
    """Each manager resolves to its own non-major batch group with no schedule."""
    first = batch(PRESET, *BATCH_OUTSIDE[2])
    second = batch(PRESET, *BATCH_OUTSIDE[1])
    assert first == ("gomod non-major", None)
    assert second == ("pip-compile non-major", None)
    assert first[0] != second[0]


@pytest.mark.parametrize(
    ("case", "problems"),
    [
        ("a-monday-window", [row[0] for row in BATCH_CASES[:7]]),
        ("b-one-group", [row[0] for row in MERGED_BATCH]),
        ("c-majors-grouped", [row[0] for row in BATCH_CASES[7:13]]),
        ("d-own-group-inherited", [BATCH_CASES[13][0], BATCH_CASES[18][0]]),
        ("e-batch-after-own", [row[0] for row in (*UNDATED_BATCH, *BATCH_CASES[13:19])]),
        ("g-no-batch", [row[0] for row in MERGED_BATCH]),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_planted_batch_defect_is_refused(case, problems):
    """Planted batch grouping or schedule regressions are refused."""
    planted = copy.deepcopy(PRESET)
    rules = planted["packageRules"]
    match case:
        case "a-monday-window":
            rules[1]["schedule"] = MONDAY_WINDOW
        case "b-one-group":
            rules[1]["groupName"] = "non-major"
        case "c-majors-grouped":
            rules[1]["matchUpdateTypes"].append("major")
        case "d-own-group-inherited":
            _rule(planted, "Own GitHub releases").pop("groupName")
        case "e-batch-after-own":
            batch_rule = rules.pop(1)
            # Behind the last own-release rule, which is the npm one.
            rules.insert(len(rules) - 3, batch_rule)
        case "g-no-batch":
            rules.pop(1)
        case _:
            pytest.fail(f"unknown planted case: {case}")
    assert batch_problems(planted) == problems


def test_planted_batch_f_vulnerability_group_is_refused():
    planted = copy.deepcopy(PRESET)
    planted["vulnerabilityAlerts"]["groupName"] = "security"
    assert outside_the_preset(planted) == ["vulnerabilityAlerts.groupName"]


@pytest.mark.parametrize(
    "selector", ["matchManagers", "matchDatasources", "matchUpdateTypes", "matchPackageNames"]
)
def test_batch_skips_rules_with_a_nonmatching_selector(selector):
    planted = {"packageRules": [{selector: ["other"], "groupName": "wrong", "schedule": []}]}
    assert batch(planted, *BATCH_OUTSIDE[0]) == (None, None)


def test_batch_skips_enabled_rules():
    planted = {"packageRules": [{"enabled": False, "groupName": "wrong", "schedule": []}]}
    assert batch(planted, *BATCH_OUTSIDE[0]) == (None, None)


def test_batch_rule_count_boundaries():
    """Batch resolution handles 0, 49, and 50 packageRules and rejects 51."""
    assert batch({}, *BATCH_OUTSIDE[0]) == (None, None)
    rules = [{} for _ in range(MAX_RULES - 1)]
    assert batch({"packageRules": rules}, *BATCH_OUTSIDE[0]) == (None, None)
    rules.append({"groupName": "{{manager}} non-major", "schedule": MONDAY_WINDOW})
    assert batch({"packageRules": rules}, *BATCH_OUTSIDE[0]) == (
        "github-actions non-major",
        MONDAY_WINDOW,
    )
    with pytest.raises(ValueError, match="preset has 51 packageRules, at most 50 supported"):
        batch({"packageRules": [*rules, {}]}, *BATCH_OUTSIDE[0])


@pytest.mark.parametrize("org", ORGS)
@pytest.mark.parametrize(
    ("datasource", "template"),
    [
        ("github-tags", "{org}/repo"),
        ("go", "github.com/{org}/repo/v2"),
        ("docker", "ghcr.io/{org}/img"),
        ("npm", "@{org}/pkg"),
    ],
)
def test_own_releases_skip_the_waiting_time(org, datasource, template):
    package = template.format(org=org)
    assert release_age(PRESET, datasource, package) is None


ENGINE_OWNERS = ("cordanaLLM", "tekmora")
ENGINE_SUFFIXES = ("", ".git")


def without_engine_pin_rule(preset: dict) -> dict:
    """Return a deep copy of the preset without the git-refs engine pin rule."""
    planted = copy.deepcopy(preset)
    rules = [r for r in planted["packageRules"] if r.get("matchDatasources") != ["git-refs"]]
    planted["packageRules"] = rules
    return planted


@pytest.mark.parametrize("owner", ENGINE_OWNERS)
@pytest.mark.parametrize("suffix", ENGINE_SUFFIXES, ids=["bare", "dot-git"])
def test_engine_pin_skips_the_waiting_time(owner, suffix):
    """The Praetor engine git-refs pin skips the three-day release age for both owners."""
    package = f"https://github.com/{owner}/praetor{suffix}"
    assert release_age(PRESET, "git-refs", package, "digest") is None
    assert PRESET["packageRules"][-5]["matchDatasources"] == ["git-refs"]


@pytest.mark.parametrize(
    "package",
    [
        "https://github.com/notcordanallm/praetor",
        "https://github.com/cordanaLLM/praetor-x",
        "https://github.com/cordanaLLM/other",
        "https://example.com/cordanaLLM/praetor",
        "https://github.com/actions/checkout",
        "https://github.com/plurano/praetor",
        "https://github.com/tekmora/praetor/sub",
        "http://github.com/cordanaLLM/praetor",
    ],
)
def test_outside_git_refs_keep_the_waiting_time(package):
    """Outside or non-engine git-refs packages keep the three-day release age."""
    assert release_age(PRESET, "git-refs", package, "digest") == "3 days"


@pytest.mark.parametrize("owner", ENGINE_OWNERS)
@pytest.mark.parametrize("suffix", ENGINE_SUFFIXES, ids=["bare", "dot-git"])
def test_engine_url_under_git_tags_keeps_the_waiting_time(owner, suffix):
    """The engine URL under datasource git-tags still keeps the three-day release age."""
    package = f"https://github.com/{owner}/praetor{suffix}"
    assert release_age(PRESET, "git-tags", package, "digest") == "3 days"
    assert release_age(PRESET, "git-tags", package) == "3 days"


@pytest.mark.parametrize("owner", ENGINE_OWNERS)
@pytest.mark.parametrize("suffix", ENGINE_SUFFIXES, ids=["bare", "dot-git"])
def test_planted_preset_without_engine_pin_rule_holds_engine_pin(owner, suffix):
    """Removing the git-refs engine rule restores the three-day hold on the engine pin."""
    planted = without_engine_pin_rule(PRESET)
    assert len(planted["packageRules"]) == len(PRESET["packageRules"]) - 1
    package = f"https://github.com/{owner}/praetor{suffix}"
    assert release_age(planted, "git-refs", package, "digest") == "3 days"


def test_planted_broad_git_refs_rule_is_refused():
    """An owner wildcard on the git-refs rule is caught by own_pattern_problems."""
    planted = copy.deepcopy(PRESET)
    pattern = r"/^https:\/\/github\.com\/[^/]+\/praetor(\.git)?$/i"
    planted["packageRules"][-5]["matchPackageNames"] = [pattern]
    problems = own_pattern_problems(planted)
    assert "git-refs:https://github.com/notcordanallm/praetor" in problems


@pytest.mark.parametrize(
    ("datasource", "package"),
    [
        ("github-tags", "actions/checkout"),
        ("go", "golang.org/x/net"),
        ("docker", "docker.io/library/python"),
        ("npm", "@types/node"),
        ("github-tags", "lusoris-x/repo"),
        ("github-tags", "notplurano/repo"),
        ("go", "github.com/plurano"),
        ("docker", "ghcr.io/plurano"),
    ],
)
def test_outside_releases_keep_the_waiting_time(datasource, package):
    assert release_age(PRESET, datasource, package) == "3 days"


def test_docker_digest_rule_has_a_pr_body_explanation():
    assert digest_rule_problems(PRESET) == []
    assert PRESET["packageRules"][-2]["matchUpdateTypes"] == ["digest"]
    assert PRESET["packageRules"][-4]["matchDatasources"] == ["npm"]


@pytest.mark.parametrize(
    ("image", "looked_up"),
    [
        ("registry.example.com/library/tool", False),
        ("example.org/tool", False),
        ("ghcr.invalid/owner/tool", False),
        ("registry.example.invalid/library/tool", False),
        ("localhost:5000/tool", False),
        ("Registry.Example.COM:5000/tool", False),
        ("ghcr.io/example/tool", True),
        # Without a dot or a port the first part is a Docker Hub account.
        ("example/tool", True),
        ("test/tool", True),
        ("docker.io/example/tool", True),
        ("registry.myexample.com/tool", True),
        ("registry.example.community/tool", True),
        ("registry.invalid.io/tool", True),
        ("test-registry.io/tool", True),
    ],
)
def test_a_reserved_registry_name_is_not_looked_up(image, looked_up):
    off = disabled_package_rules(PRESET, "helm-values", "docker", "minor", image, "image")
    assert (off == []) is looked_up


@pytest.mark.parametrize(
    "package", ["docker.io/library/ubuntu", "ubuntu", "docker.io/library/python"]
)
def test_outside_docker_digest_updates_skip_the_release_age(package):
    assert release_age(PRESET, "docker", package, "digest") is None


@pytest.mark.parametrize("update_type", ["major", "minor", "patch", None])
def test_outside_docker_releases_keep_the_release_age(update_type):
    assert release_age(PRESET, "docker", "docker.io/library/ubuntu", update_type) == "3 days"


@pytest.mark.parametrize("org", ORGS)
def test_own_docker_digest_updates_skip_the_release_age(org):
    assert release_age(PRESET, "docker", f"ghcr.io/{org}/img", "digest") is None


@pytest.mark.parametrize("fork", FORKS)
def test_fork_docker_digest_updates_keep_the_release_age(fork):
    assert release_age(PRESET, "docker", f"ghcr.io/{fork}", "digest") == "3 days"


@pytest.mark.parametrize(
    ("datasource", "package"),
    [("github-digest", "actions/checkout"), ("npm", "@types/node")],
)
def test_outside_non_docker_digest_updates_keep_the_release_age(datasource, package):
    assert release_age(PRESET, datasource, package, "digest") == "3 days"


def test_planted_missing_docker_digest_rule_is_refused():
    preset = copy.deepcopy(PRESET)
    preset["packageRules"].pop(-2)
    assert release_age(preset, "docker", "docker.io/library/ubuntu", "digest") == "3 days"
    assert digest_rule_problems(preset)


def test_planted_docker_digest_rule_without_update_types_is_refused():
    preset = copy.deepcopy(PRESET)
    del preset["packageRules"][-2]["matchUpdateTypes"]
    assert release_age(preset, "docker", "docker.io/library/ubuntu", "major") is None
    assert digest_rule_problems(preset)


def test_planted_docker_digest_rule_after_forks_is_refused():
    preset = copy.deepcopy(PRESET)
    preset["packageRules"].append(preset["packageRules"].pop(-2))
    # The rule excludes our namespaces, and with them our forks; without that the order decides.
    assert held_forks(preset) == []
    del preset["packageRules"][-1]["matchPackageNames"]
    assert release_age(preset, "docker", "ghcr.io/lusoris/llama-swap", "digest") is None
    problems = held_forks(preset)
    assert "docker:ghcr.io/lusoris/llama-swap@digest" in problems
    assert "docker:ghcr.io/lusoris/llama-swap" not in problems


@pytest.mark.parametrize("age", [None, "3 days"])
def test_planted_docker_digest_rule_with_a_release_age_is_refused(age):
    preset = copy.deepcopy(PRESET)
    rule = preset["packageRules"][-2]
    del rule["minimumReleaseAge"]
    if age is not None:
        rule["minimumReleaseAge"] = age
    assert digest_rule_problems(preset) == ["digest minimumReleaseAge"]


@pytest.mark.parametrize("notes", [None, [], "digest update", [""], [1]])
def test_planted_docker_digest_rule_without_pr_body_notes_is_refused(notes):
    preset = copy.deepcopy(PRESET)
    rule = preset["packageRules"][-2]
    del rule["prBodyNotes"]
    if notes is not None:
        rule["prBodyNotes"] = notes
    assert digest_rule_problems(preset) == ["digest prBodyNotes"]


@pytest.mark.parametrize(
    "note",
    [
        "Updates are fine.",
        "Digest updates wait for no release age because a re-pushed tag restarts the age.",
        "Digest updates wait for no release age, except forks keep three days.",
        "Updates wait for no release age because a re-pushed tag restarts the age; forks wait.",
        "Digest updates skip the wait because a re-pushed tag restarts the age; forks wait.",
    ],
    ids=["irrelevant", "no-fork-exception", "no-reason", "no-digest", "no-release-age"],
)
def test_planted_docker_digest_rule_with_incomplete_pr_body_explanation_is_refused(note):
    preset = copy.deepcopy(PRESET)
    preset["packageRules"][-2]["prBodyNotes"] = [note]
    assert digest_rule_problems(preset) == ["digest prBodyNotes"]


def test_planted_docker_digest_rule_with_uppercase_pr_body_explanation_is_accepted():
    preset = copy.deepcopy(PRESET)
    notes = preset["packageRules"][-2]["prBodyNotes"]
    notes[0] = notes[0].upper()
    assert digest_rule_problems(preset) == []


def test_planted_docker_digest_rule_with_singular_pr_body_note_is_refused():
    preset = copy.deepcopy(PRESET)
    rule = preset["packageRules"][-2]
    rule["prBodyNote"] = rule.pop("prBodyNotes")[0]
    assert outside_the_preset(preset) == [
        f"packageRules[{len(preset['packageRules']) - 2}].prBodyNote"
    ]


@pytest.mark.parametrize("fork", FORKS)
@pytest.mark.parametrize(
    ("datasource", "template"),
    [
        ("github-tags", "{fork}"),
        ("go", "github.com/{fork}"),
        ("docker", "ghcr.io/{fork}"),
    ],
)
def test_forks_of_outside_projects_keep_the_waiting_time(fork, datasource, template):
    package = template.format(fork=fork)
    assert release_age(PRESET, datasource, package) == "3 days"


@pytest.mark.parametrize(
    ("datasource", "package"),
    [
        ("github-tags", "LUSORIS/Llama-Swap"),
        ("go", "github.com/LUSORIS/Llama-Swap"),
        ("docker", "ghcr.io/LUSORIS/Llama-Swap"),
    ],
)
def test_mixed_case_forks_keep_the_waiting_time(datasource, package):
    assert release_age(PRESET, datasource, package) == "3 days"


def test_forks_are_held_in_preset():
    assert held_forks(PRESET) == []
    assert own_pattern_problems(PRESET) == []


def test_fork_rule_is_the_last_rule_and_holds_three_days():
    last_rule = PRESET["packageRules"][-1]
    assert last_rule["minimumReleaseAge"] == "3 days"
    assert "matchDatasources" not in last_rule
    assert any("llama-swap" in pattern for pattern in last_rule.get("matchPackageNames", []))


def test_planted_fork_rule_before_own_rules_leaves_fork_unheld():
    planted = copy.deepcopy(PRESET)
    fork_rule = planted["packageRules"].pop()
    planted["packageRules"].insert(1, fork_rule)
    problems = held_forks(planted)
    assert problems != []
    assert "github-tags:lusoris/llama-swap" in problems
    assert release_age(planted, "github-tags", "lusoris/llama-swap") is None


def test_planted_unanchored_own_rule_is_refused():
    planted = copy.deepcopy(PRESET)
    patterns = _rule(planted, "Own GitHub releases")["matchPackageNames"]
    _rule(planted, "Own GitHub releases")["matchPackageNames"] = [
        p.replace("/^", "/") for p in patterns
    ]
    problems = own_pattern_problems(planted)
    assert "github-tags:evilplurano/x" in problems
    assert release_age(planted, "github-tags", "evilplurano/x") is None


def test_planted_missing_fork_in_fork_rule_is_refused():
    planted = copy.deepcopy(PRESET)
    patterns = planted["packageRules"][-1]["matchPackageNames"]
    planted["packageRules"][-1]["matchPackageNames"] = [
        p.replace("llama-swap|", "") for p in patterns
    ]
    problems = held_forks(planted)
    assert "github-tags:lusoris/llama-swap" in problems
    assert release_age(planted, "github-tags", "lusoris/llama-swap") is None


# Renovate 44.181.7 gives a reusable workflow pin the dependency type `workflow`
# (measured with --dry-run=lookup) and a step's action pin `action`.
@pytest.mark.parametrize("dep_type", ["workflow", "action"])
def test_preset_permits_horistes_digest_updates(dep_type):
    """default.json lets plurano/horistes digest updates through at once and disables none."""
    assert release_age(PRESET, "github-digest", "plurano/horistes") is None
    found = disabled_package_rules(
        PRESET, "github-actions", "github-digest", "digest", "plurano/horistes", dep_type
    )
    assert found == []


def test_planted_presets_refuse_disabled_or_aged_horistes_digest():
    """A preset that disables or delays plurano/horistes digest updates is refused."""
    planted_disabled = copy.deepcopy(PRESET)
    planted_disabled["packageRules"].append(
        {
            "matchPackageNames": ["plurano/horistes"],
            "matchUpdateTypes": ["digest"],
            "enabled": False,
        }
    )
    disabled = disabled_package_rules(
        planted_disabled,
        "github-actions",
        "github-digest",
        "digest",
        "plurano/horistes",
        "workflow",
    )
    assert disabled == [planted_disabled["packageRules"][-1]]

    planted_delayed = copy.deepcopy(PRESET)
    for rule in planted_delayed["packageRules"]:
        if "github-digest" in rule.get("matchDatasources", []):
            rule["minimumReleaseAge"] = "3 days"
    assert release_age(planted_delayed, "github-digest", "plurano/horistes") == "3 days"


def test_planted_preset_with_glob_plurano_star_disables_package():
    """A planted preset disabling plurano/* matches plurano/horistes."""
    planted = copy.deepcopy(PRESET)
    planted["packageRules"].append(
        {
            "matchPackageNames": ["plurano/*"],
            "matchUpdateTypes": ["digest"],
            "enabled": False,
        }
    )
    disabled = disabled_package_rules(
        planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
    )
    assert disabled == [planted["packageRules"][-1]]


def test_planted_preset_with_glob_plurano_double_star_disables_package():
    """A planted preset disabling plurano/** matches plurano/horistes."""
    planted = copy.deepcopy(PRESET)
    planted["packageRules"].append(
        {
            "matchPackageNames": ["plurano/**"],
            "matchUpdateTypes": ["digest"],
            "enabled": False,
        }
    )
    disabled = disabled_package_rules(
        planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
    )
    assert disabled == [planted["packageRules"][-1]]


def test_planted_preset_with_star_alone_disables_package():
    """A planted preset disabling * matches any package."""
    planted = copy.deepcopy(PRESET)
    planted["packageRules"].append(
        {
            "matchPackageNames": ["*"],
            "matchUpdateTypes": ["digest"],
            "enabled": False,
        }
    )
    disabled = disabled_package_rules(
        planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
    )
    assert disabled == [planted["packageRules"][-1]]


def test_planted_preset_with_positive_and_negative_patterns_excludes_package():
    """A negative pattern in matchPackageNames excludes the package from disabling."""
    planted = copy.deepcopy(PRESET)
    planted["packageRules"].append(
        {
            "matchPackageNames": ["/^plurano/", "!plurano/horistes"],
            "matchUpdateTypes": ["digest"],
            "enabled": False,
        }
    )
    disabled = disabled_package_rules(
        planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
    )
    assert disabled == []


def test_preset_with_more_than_50_rules_fails_with_error():
    """A preset with more than 50 packageRules raises an error instead of silently passing."""
    planted = copy.deepcopy(PRESET)
    while len(planted["packageRules"]) < 59:
        planted["packageRules"].append({"matchPackageNames": ["other/dep"], "enabled": True})
    planted["packageRules"].append(
        {
            "matchPackageNames": ["plurano/horistes"],
            "matchUpdateTypes": ["digest"],
            "enabled": False,
        }
    )
    assert len(planted["packageRules"]) == 60
    with pytest.raises(ValueError, match="at most 50"):
        disabled_package_rules(
            planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
        )


def test_unsupported_brace_glob_pattern_fails_with_error():
    """A glob pattern containing braces raises an error naming the pattern."""
    planted = copy.deepcopy(PRESET)
    planted["packageRules"].append(
        {
            "matchPackageNames": ["plurano/{a,b}"],
            "enabled": False,
        }
    )
    with pytest.raises(ValueError, match=r"unsupported glob pattern `plurano/\{a,b\}`"):
        disabled_package_rules(
            planted, "github-actions", "github-digest", "digest", "plurano/a", "workflow"
        )


def test_rule_with_more_than_50_patterns_fails_with_error():
    """A disabling rule with more than 50 package patterns raises an error naming the count."""
    planted = copy.deepcopy(PRESET)
    names = [f"other/dep-{index}" for index in range(50)] + ["plurano/horistes"]
    planted["packageRules"].append({"matchPackageNames": names, "enabled": False})
    with pytest.raises(ValueError, match="rule has 51 patterns, at most 50"):
        disabled_package_rules(
            planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
        )


def test_preset_at_both_50_bounds_is_read_to_its_end():
    """Exactly 50 rules, the last with exactly 50 patterns: its last pattern still disables."""
    planted = copy.deepcopy(PRESET)
    while len(planted["packageRules"]) < 49:
        planted["packageRules"].append({"matchPackageNames": ["other/dep"], "enabled": True})
    names = [f"other/dep-{index}" for index in range(49)] + ["plurano/horistes"]
    last = {"matchPackageNames": names, "matchUpdateTypes": ["digest"], "enabled": False}
    planted["packageRules"].append(last)
    assert len(planted["packageRules"]) == 50
    found = disabled_package_rules(
        planted, "github-actions", "github-digest", "digest", "plurano/horistes", "workflow"
    )
    assert found == [last]


PRESET_KEYS = json.loads((ROOT / ".config/preset-keys.json").read_text(encoding="utf-8"))


def preset_key_paths(preset: dict) -> dict[str, set[str]]:
    """Every object of the preset by its path (list items as [*]), with the keys it holds."""
    paths: dict[str, set[str]] = {}
    stack: list[tuple[str, object]] = [("", preset)]
    for _ in range(10_000):
        if not stack:
            return paths
        path, node = stack.pop()
        if isinstance(node, dict):
            paths.setdefault(path, set()).update(node)
            stack.extend((f"{path}.{key}" if path else key, value) for key, value in node.items())
        elif isinstance(node, list):
            stack.extend((f"{path}[*]", value) for value in node)
    raise AssertionError("preset holds more than 10000 values")


def unlisted_preset_keys(preset: dict, listed: dict[str, list[str]]) -> list[str]:
    """Key paths of the preset that the recorded key list does not hold."""
    found = preset_key_paths(preset)
    return sorted(
        f"{path}.{key}" if path else key
        for path, keys in found.items()
        for key in keys - set(listed.get(path, []))
    )


def preset_key_failure(unlisted: list[str]) -> str:
    """The failure text: which keys, which consumers refuse them, and what the change owes."""
    consumers = "; ".join(
        f"{c['repository']} {c['path']} ({c['checks']})" for c in PRESET_KEYS["consumers"]
    )
    return (
        f"default.json holds keys .config/preset-keys.json does not list: {', '.join(unlisted)}. "
        f"These consumers refuse keys they do not know: {consumers}. Add each key to the list in "
        "this change and add a line to the change text that tells those consumers."
    )


def test_every_preset_key_is_listed_for_the_consumers_that_validate_keys():
    unlisted = unlisted_preset_keys(PRESET, PRESET_KEYS["keys"])
    assert not unlisted, preset_key_failure(unlisted)


@pytest.mark.parametrize(
    ("where", "key", "found"),
    [
        ("packageRules[*]", "plantedKey", ["packageRules[*].plantedKey"]),
        ("", "plantedTopKey", ["plantedTopKey"]),
        ("vulnerabilityAlerts", "plantedAlertKey", ["vulnerabilityAlerts.plantedAlertKey"]),
        ("packageRules[*]", "schedule", []),
        ("", "automerge", []),
    ],
    ids=[
        "unlisted-rule-key",
        "unlisted-top-key",
        "unlisted-nested-key",
        "listed-rule-key",
        "listed-top-key",
    ],
)
def test_planted_preset_key_fails_unless_listed(where, key, found):
    planted = copy.deepcopy(PRESET)
    target = {"": planted, "vulnerabilityAlerts": planted["vulnerabilityAlerts"]}.get(
        where, planted["packageRules"][0]
    )
    target[key] = True
    assert unlisted_preset_keys(planted, PRESET_KEYS["keys"]) == found


def test_planted_list_without_the_a54cadd_key_names_it_and_its_consumers():
    """The key list as it stood before a54cadd: updateNotScheduled is named with SnatchArr."""
    planted = copy.deepcopy(PRESET)
    planted["packageRules"][1]["updateNotScheduled"] = False
    listed = copy.deepcopy(PRESET_KEYS["keys"])
    listed["packageRules[*]"].remove("updateNotScheduled")
    unlisted = unlisted_preset_keys(planted, listed)
    assert unlisted == ["packageRules[*].updateNotScheduled"]
    text = preset_key_failure(unlisted)
    assert "lusoris/SnatchArr tools/ci/renovate_presets_judge.py" in text
    assert "plurano/golusoris scripts/ci/renovate-policy-test.py" in text
