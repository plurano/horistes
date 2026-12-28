# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Which dependency updates have no release age left to wait for (decision record 0141 of
plurano/horistes, order engine-renovate-double-age-wait-20261224).

The merge train and the landing helper ask here before they hold an update of Renovate for the
opening time of its pull request. This file is the same in both repositories, byte for byte,
and so is the table of answers its tests read. Nothing here asks the forge; rows are those of
its REST lists.

Two proofs end the wait, each by itself, and both only for a head that Renovate's app pushed
itself (pushed). A job that may write contents can put a commit on the branch in Renovate's
name, and Renovate would then write its status on that one.

- status_gap and config_gap: the newest renovate/stability-days status of the exact head is a
  success, and Renovate's app wrote it. A job of the pull request can run code of the new
  package, so a status of any other account proves nothing. The success proves the wait of the
  configuration alone, so that has to ask for the full age. The shared preset asks none for a
  new digest of an image, so a change with one of an outside image is not proven.
- commit_gap and content_gap: the head is the one commit of its pull request, signed by the
  forge for Renovate, and every line it changes moves an own project and nothing else.

A third proof stands beside these two, for a head the fleet pushed (taken_over_gap): the branch
of an update that the fleet repaired (order engine-age-gate-own-pin-taken-over-20261226).

- Each commit of the pull request is either one that the forge signed for Renovate and Renovate's
  app itself pushed, or one that the fleet's signing key signed. The caller checks the signature,
  this module binds it to the commit. Their order is free, an account name proves nothing.
- Every file that differs from the base is of a closed list, and each is proven by its
  structure; no free text is judged. A workflow: only pin lines of own projects differ. A context
  file the engine compiles: nothing runs it. renovate.json: a new file can add the shared preset
  alone as the sole change. Existing files can only add or expand disabling rules.
  A ruleset: strict JSON. .standards.yaml: only its exceptions differ. The
  devcontainer files: the engine's own at the commit the head pins. Any other file keeps the wait.

A missing, pending or unread status proves nothing for any package, and neither does a name in
a title, a message or a configuration. Each answers "" or the cause that keeps the wait.
"""

import base64
import contextlib
import fnmatch
import hashlib
import json
import posixpath
import re
import zlib
from typing import NamedTuple

CONTEXT = "renovate/stability-days"
BOT = "renovate"
# The file of a repository that holds its own Renovate settings.
CONFIG = "renovate.json"
# The most statuses the forge lists at once. A job can write as many above the one that counts.
STATUS_PAGE = 100
# The most files the forge names in a comparison or a commit; a full list may hide more.
FILE_LIMIT = 300
# minimumReleaseAgeBehaviour: under any other value a release without a date passes at once,
# with the same success.
DATED = "timestamp-required"
SHARED = "github>plurano/horistes"
# The presets a configuration may extend, by their full names: the shared one at its newest
# commit and the built-in ones of Renovate that were read with all they extend, at the line of
# lib/config/presets/internal in 45.51.4. None sets an age or changes the status. Any other
# entry is a gap: another name for a preset, one with an argument, which can bring in any
# text (save the zone of :timezone, ZONED), or config:best-practices, which gives some
# updates of npm no age.
PRESETS = frozenset(
    {
        SHARED,
        "config:recommended",  # config.preset.ts:26
        ":dependencyDashboard",  # default.preset.ts:130
        ":gitSignOff",  # default.preset.ts:284
        ":maintainLockFilesWeekly",  # default.preset.ts:363
        ":semanticCommits",  # default.preset.ts:524
        ":timezone",  # default.preset.ts:689
        "docker:pinDigests",  # docker.preset.ts:36
        "helpers:disableTypesNodeMajor",  # helpers.preset.ts:4
        "helpers:pinGitHubActionDigests",  # helpers.preset.ts:118
        "helpers:pinGitHubActionDigestsToSemver",  # helpers.preset.ts:127
    }
)
# :timezone with its argument, which fills the timezone field and nothing else. Only a plain zone
# name is taken: Renovate puts the text of an argument into the preset as it stands.
ZONED = re.compile(r":timezone\([A-Za-z]+(?:/[A-Za-z0-9_+-]+){0,2}\)")
# Settings that change an age or the status in ways this reader does not follow.
UNJUDGED = {
    "ignorePresets",
    "stabilityDays",
    "statusCheckNames",
    "statusCheckWhen",
    "unpublishSafe",
}
# The forms of an age this reader knows, in days. Renovate takes one it cannot read as no wait.
AGE = re.compile(r"([0-9]{1,4}) ?(minute|hour|day|week|month|year)s?")
DAYS = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}
LOCK_FILES = "lockFileMaintenance"
# Renovate reads renovate.json as JSON with comments and trailing commas and refuses anything
# else, a doubled key included (lib/config/parse.ts of 45.51.4). Strings come first: no comment
# starts in one. An open string or comment runs to the end, so no character is read twice.
QUOTED = r"""("(?:[^"\\]++|\\.?)*+(?:"|\Z))"""
COMMENTS = re.compile(QUOTED + r"|(//[^\n]*|/\*.*?(?:\*/|\Z))", re.DOTALL)
COMMAS = re.compile(QUOTED + r"|([\[{]\s*+,)|,(?=\s*[}\]])", re.DOTALL)
# A line end some readers take for the end of a line comment and others do not.
LINE_END = re.compile("\r(?!\\Z)|[\u2028\u2029]")
# A configuration with more bytes or values is refused, never read in part. The forge serves
# files up to 1 MB.
MAX_BYTES = 512 * 1024
MAX_VALUES = 100_000
GITHUB = frozenset(
    {"github-tags", "github-releases", "github-digest", "github-release-attachments", "git-refs"}
)
# The repository of the Praetor engine, and the name its adoption gives the pin of a workflow
# (decision record 0132 of plurano/horistes).
ENGINE = "tekmora/praetor"
ENGINE_PIN = "praetor-workflow-engine-pin"
# The account of commits the forge makes and signs itself.
FORGE_COMMITTER = "web-flow"
# The conditions of a package rule that this reader judges.
RULE_MATCHES = frozenset({"matchDatasources", "matchPackageNames"})
GLOB = re.compile(r"[*?\[\]{}()!]")
# What a rule without an age may hold beside its names. Renovate joins conditions by "and", so
# these only narrow the rule. It turns old names such as matchPackagePatterns into further
# package names, and a preset in the rule can bring names of its own: neither is listed.
RULE_KEY = re.compile(
    r"match(?:BaseBranches|Categories|Confidence|Current(?:Age|Value|Version)|Datasources"
    r"|DepTypes|FileNames|IsBreaking|Jsonata|Managers|NewValue|RegistryUrls|Repositories"
    r"|SourceUrls|UpdateTypes)|addLabels|automerge|dependencyDashboardApproval|description"
    r"|enabled|group(?:Name|Slug)|labels|minimumReleaseAge|prBodyNotes|prPriority"
    r"|rangeStrategy|schedule|semanticCommit(?:Scope|Type)"
)
# The one kind of outside update the shared preset may give no age, by the conditions of its rule:
# a new digest of a container image. Renovate joins conditions by "and", so further ones only make
# it narrower, and each line with such a digest is told by itself (IMAGE).
IMAGE_DIGESTS = {"matchDatasources": ["docker"], "matchUpdateTypes": ["digest"]}
DIGEST = re.compile(r"sha256:[0-9a-f]")
# What stands before a digest: the key of a package's hash in a lock file of pip, uv or mise, or
# an image. An image is read back to a character no name can hold, at most so far.
PACKAGE_HASH = re.compile(r"(?:--hash=|\b(?:hash|checksum) = \")\Z")
IMAGE = re.compile(r"[^\w./:-]([\w./:-]+?)(?::[\w.-]+)?@\Z", re.ASCII)
IMAGE_LENGTH = 300
# A comment without a character that some reader of YAML takes for the end of the line.
COMMENT = r"[^\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]*"
# The closed list of lines that move an own project. Only "new" may differ between the old and
# the new line, and what stands outside every group: the comment that names a commit's version.
WORKFLOW = re.compile(r"\.github/workflows/[^/]+\.ya?ml")
USES = re.compile(
    r"(?P<same>[ \t]*(?:-[ \t]+)?uses:[ \t]+(?P<name>[\w.-]+/[\w.-]+)(?:/[\w./-]+)?@)"
    rf"(?P<new>[0-9a-f]{{40}})(?:[ \t]+#{COMMENT})?",
    re.ASCII,
)
# The keys the manager of the engine pin matches (internal/adopt/renovate_pin.go of the engine).
PIN = re.compile(
    r"(?P<same>[ \t]*PRAETOR_(?:COMMIT|REF)[ \t]*[:=][ \t]*[\"']?)"
    rf"(?P<new>[0-9a-f]{{40}})(?P<rest>[\"']?[ \t]*(?:#{COMMENT})?)"
)
GO_MOD = re.compile(r"(?:.+/)?go\.mod")
REQUIRE = re.compile(
    r"(?P<same>(?:[ \t]*|require[ \t]+)(?P<name>[\w.~/-]+))[ \t]+(?P<new>v[\w.+-]+)"
    rf"(?P<rest>[ \t]*(?://{COMMENT})?)",
    re.ASCII,
)
LINES = ((WORKFLOW, USES, GITHUB), (WORKFLOW, PIN, None), (GO_MOD, REQUIRE, frozenset({"go"})))
REQUIRE_BLOCK = re.compile(r"^require[ \t]*\(([^)]*)\)", re.MULTILINE)
GO_SUM = re.compile(r"(?:.+/)?go\.sum")
SUM = re.compile(r"([\w.~/-]+) v[\w.+-]+(?:/go\.mod)? h1:[A-Za-z0-9+/]{43}=", re.ASCII)


class OtherChangeError(Exception):
    """A change that is not the move of an own project; the text says which."""


def is_names(value):
    """Whether a value is one string or a list of strings."""
    listing = isinstance(value, list) and all(isinstance(name, str) for name in value)
    return listing or isinstance(value, str)


# The settings this module judges, each with the test of its type. Another type anywhere makes
# the whole configuration unread: what Renovate would do with it is unknown.
FORMS = {
    **dict.fromkeys(
        ("extends", "matchDatasources", "matchDepNames", "matchPackageNames", "matchUpdateTypes"),
        is_names,
    ),
    **dict.fromkeys(
        ("branchName", "branchTopic", "groupName", "minimumReleaseAge"),
        lambda value: isinstance(value, str | None),
    ),
    "minimumReleaseAgeBehaviour": lambda value: isinstance(value, str),
    "packageRules": lambda value: (
        isinstance(value, list) and all(isinstance(rule, dict) for rule in value)
    ),
    **dict.fromkeys((LOCK_FILES, "vulnerabilityAlerts"), lambda value: isinstance(value, dict)),
}


def is_renovate(actor):
    """Whether an actor of a REST or GraphQL answer is Renovate's app, not a person of that name."""
    if not isinstance(actor, dict):
        return False
    name = str(actor.get("login") or "").casefold()
    app = "Bot" in (actor.get("type"), actor.get("__typename")) or name.endswith("[bot]")
    return app and name.removesuffix("[bot]") == BOT


def pushed(rows, head):
    """Whether the newest push of a branch is Renovate's and left the branch at this head.

    rows are the forge's activity rows of the branch, which run from the newest on.
    """
    if not isinstance(rows, list):
        raise ValueError("the pushes of the branch are no list")
    newest = rows[0] if rows and isinstance(rows[0], dict) else {}
    return bool(head) and newest.get("after") == head and is_renovate(newest.get("actor"))


def status_gap(statuses):
    """Why Renovate has not let this head through, or ""; statuses run from the newest on."""
    if not isinstance(statuses, list):
        raise ValueError("the statuses of the head are no list")
    if not all(isinstance(row, dict) and isinstance(row.get("context"), str) for row in statuses):
        raise ValueError("a status of the head names no context")
    newest = next((row for row in statuses if row["context"] == CONTEXT), None)
    if newest is None and len(statuses) >= STATUS_PAGE:
        return f"the newest {STATUS_PAGE} statuses of the head hold no release-age status"
    if newest is None:
        return "the head has no release-age status"
    if not is_renovate(newest.get("creator")):
        return "the release-age status of the head was not written by Renovate"
    state = newest.get("state")
    return "" if state == "success" else f"the release-age status of the head is {state}"


def plain_json(text):
    """A configuration without its comments and trailing commas."""

    def without_comment(found):
        if found[2] is None:
            return found[1]
        if found[2].startswith("//") and LINE_END.search(found[2]):
            raise ValueError("a comment holds a line end that not every reader takes for one")
        if found[2].startswith("/*") and not found[2].endswith("*/", 2):
            raise ValueError("a comment is never closed")
        return " "

    def without_comma(found):
        if found[2]:
            raise ValueError("a comma stands before the first entry")
        return found[1] or ""

    return COMMAS.sub(without_comma, COMMENTS.sub(without_comment, text))


def unique(pairs):
    """One object of a configuration; Renovate refuses a file with a doubled key."""
    given = dict(pairs)
    if len(given) < len(pairs):
        names = [key for key, _ in pairs]
        twice = next(key for key in names if names.count(key) > 1)
        raise ValueError(f"{twice} stands twice in one object")
    return given


def no_number(name):
    """Refuse NaN and Infinity, which are no JSON."""
    raise ValueError(f"{name} is no JSON value")


def settings(text):
    """The values of a Renovate configuration as Renovate itself reads renovate.json."""
    unread = "the Renovate configuration was not read"
    if len(text.encode()) > MAX_BYTES:
        raise ValueError(f"{unread}: it has more than {MAX_BYTES} bytes")
    try:
        body = json.loads(plain_json(text), object_pairs_hook=unique, parse_constant=no_number)
    except (RecursionError, ValueError) as err:
        raise ValueError(f"{unread}: {err}") from err
    if not isinstance(body, dict):
        raise ValueError(f"{unread}: it is no object")
    for key, value in (entry for _, given in objects(body) for entry in given.items()):
        if key in FORMS and not FORMS[key](value):
            raise ValueError(f"{unread}: {key} has a value of the wrong type")
    return body


def listed(value):
    """The entries of a setting that takes one string or a list of them."""
    return [value] if isinstance(value, str) else value


def objects(body):
    """(name, object) of every object in a configuration, at any depth; name is the key above it."""
    left = [("", body)]
    for _ in range(MAX_VALUES):
        if not left:
            return
        name, value = left.pop()
        if isinstance(value, dict):
            yield name, value
            left += value.items()
        elif isinstance(value, list):
            left += [(name, item) for item in value]
    raise ValueError(f"the Renovate configuration has more than {MAX_VALUES} values")


def shorter(age, days):
    """Whether a release age is under so many days, or in a form this reader does not know."""
    found = AGE.fullmatch(age)
    return not found or int(found[1]) * DAYS[found[2]] < days


def object_gap(given, days):
    """Why one object of a configuration takes the proof from a success, or ""."""
    for name in listed(given.get("extends", [])):
        if (":timezone" if ZONED.fullmatch(name) else name) not in PRESETS:
            return f"the Renovate configuration extends {name}, which is not a judged preset"
    for key in sorted(UNJUDGED & given.keys()):
        return f"the Renovate configuration sets {key}, which is not judged here"
    behaviour = given.get("minimumReleaseAgeBehaviour", DATED)
    if behaviour != DATED:
        return f"Renovate lets a release without a date pass at once here ({behaviour})"
    age = given.get("minimumReleaseAge")
    if age is not None and shorter(age, days):
        return (
            f"the Renovate configuration sets a release age of {age!r} "
            f"where {days:g} days are asked for"
        )
    return ""


def release_gap(body, days):
    """Why no success of Renovate proves an age of so many days under this configuration, or "".

    The forge does not tell which rule let a release through, so one shorter wait is enough.
    An age of null is judged by exemption_gap, for the settings of a repository alone.
    """
    found = (object_gap(given, days) for _, given in objects(body))
    return next((gap for gap in found if gap), "")


def package_waits(name, rules, sources=None):
    """Whether the last matching rule gives a package a wait; without sources any source counts."""
    waits = True
    for limited, names, wait in rules:
        known = sources is None or limited is None or limited & sources
        if known and (names is None or any(pattern.search(name) for pattern in names)):
            waits = wait
    return waits


def own_name(name, rules):
    """Whether a rule's package name is one own project, or all that lies under one."""
    plain = name.removesuffix("/**")
    pattern = plain.startswith("/") or GLOB.search(plain)
    return not pattern and not package_waits(plain, rules)


def own_rule(given, rules, lock_files_alone):
    """Whether a package rule is about own projects, the engine pin or lock files alone."""
    names, pins = (listed(given.get(key)) for key in ("matchPackageNames", "matchDepNames"))
    others = given.keys() - {"matchPackageNames", "matchDepNames"}
    if not all(map(RULE_KEY.fullmatch, others)) or (names is not None and pins is not None):
        return False
    if listed(given.get("matchUpdateTypes")) == [LOCK_FILES]:
        return lock_files_alone
    if pins:
        return pins == [ENGINE_PIN]
    return bool(names) and all(own_name(entry, rules) for entry in names)


def frees_outside(name, given, rules, lock_files_alone):
    """Whether an object of a repository's settings gives outside packages no wait.

    An update of a group gets its success once the others have waited, so a package without a
    wait passes with them. Own projects need none, and nobody asks one of a security update.
    """
    if given.get("minimumReleaseAge", "") is not None or name == "vulnerabilityAlerts":
        return False
    return name != "packageRules" or not own_rule(given, rules, lock_files_alone)


def exemption_gap(body, rules):
    """Why a success leaves out some outside packages under a repository's settings, or "".

    rules are those of the shared preset. Its own exemptions stand: own projects, and a new
    digest of a container image, since a re-pushed tag restarts its age. Renovate gives lock
    file maintenance a branch of its own, but a group or a branch template can end that.
    """
    joins = ("branchName", "branchTopic", "groupName")
    alone = not any(given.get(key) for _, given in objects(body) for key in joins)
    if any(frees_outside(*found, rules, alone) for found in objects(body)):
        return "the Renovate configuration sets no release age for some outside packages"
    if SHARED in listed(body.get("extends", [])) or body.get("minimumReleaseAge") is not None:
        return ""
    return "the Renovate configuration sets no release age for every package"


def outside_digest(line, rules):
    """The image of the first outside digest in a line, "?" where none is named, or ""."""
    for found in DIGEST.finditer(line):
        start = max(0, found.start() - IMAGE_LENGTH)
        before = line[start : found.start()] if start else f" {line[: found.start()]}"
        image = IMAGE.search(before)
        if image and not package_waits(image[1], rules, frozenset({"docker"})):
            continue
        if not PACKAGE_HASH.search(before):
            return image[1] if image else "?"
    return ""


def ageless_gap(preset, files, rules):
    """Why a success may cover an outside package that the shared preset gives no age, or "".

    Renovate writes the success of a group once the parts with an age have waited. A rule of the
    preset without an age names own projects (age_rule) or the digests of images. Any other one
    frees packages that no line of the change tells.
    """
    digests = False
    for name, given in objects(preset):
        if given.get("minimumReleaseAge", "") is not None or name == "vulnerabilityAlerts":
            continue
        images = all(listed(given.get(key)) == kind for key, kind in IMAGE_DIGESTS.items())
        if name != "packageRules" or not (images or age_rule(given)):
            return "the shared preset gives packages no age by a rule that is not judged here"
        digests = digests or images
    if not digests:
        return ""
    if not 0 < len(files) < FILE_LIMIT:
        return "the forge does not list every file the head changes"
    for file in files:
        lines = changed_lines(file)
        if len(lines) != file["changes"]:
            return f"the forge shows no whole change of {file['filename']}"
        if image := next(filter(None, (outside_digest(line[1:], rules) for line in lines)), ""):
            return f"{file['filename']} holds a digest of the image {image}, which has no age"
    return ""


def config_gap(given, preset, rules, days, files):
    """Why Renovate's success proves less than so many days here, or "".

    given are the settings of the repository, preset and rules those of the shared preset, files
    the forge's rows of the change.
    """
    said = release_gap(given, days) or exemption_gap(given, rules) or release_gap(preset, days)
    said = said or ageless_gap(preset, files, rules)
    return f"{said}, so the status proves no age" if said else ""


def name_pattern(name):
    """One matchPackageNames entry of the shared preset: /expression/ with an optional i."""
    form = re.fullmatch(r"/(.*)/(i?)", name)
    if not form:
        raise ValueError(f"the preset names packages in an unknown form: {name!r}")
    return re.compile(form[1], re.ASCII | (re.IGNORECASE if form[2] else 0))


def age_rule(rule):
    """(datasources, name patterns, waits) of a rule that sets the wait; None matches everything.

    A rule with a condition this reader does not judge never exempts a package. When it sets
    a wait it is taken to match, so it can only make an update wait.
    """
    waits = rule["minimumReleaseAge"] is not None
    conditions = {key for key in rule if key.startswith(("match", "exclude"))}
    if "matchPackageNames" in conditions and conditions <= RULE_MATCHES:
        names = [name_pattern(name) for name in listed(rule["matchPackageNames"])]
        limited = "matchDatasources" in rule
        return frozenset(listed(rule["matchDatasources"])) if limited else None, names, waits
    return (None, None, True) if waits else None


def own_rules(text):
    """The rules of the shared preset that decide a wait, in their order.

    They hold the one list of the fleet's organisations, and the forks that keep their wait.
    """
    given = settings(text)["packageRules"]
    read = [age_rule(rule) for rule in given if "minimumReleaseAge" in rule]
    return tuple(rule for rule in read if rule is not None)


def forge_signed(row):
    """Whether the forge signed the commit of this row for Renovate's app."""
    signed = row["commit"]["verification"]["verified"] is True
    by_forge = (row.get("committer") or {}).get("login") == FORGE_COMMITTER
    return signed and by_forge and is_renovate(row.get("author"))


def commit_gap(commits, head):
    """Why a pull request is not one commit, its head, that the forge signed for Renovate, or "".

    Two rows of its commits are enough to tell that there is more than one.
    """
    if not isinstance(commits, list):
        raise ValueError("the commits of the pull request are no list")
    if len(commits) != 1:
        return "the pull request is not one commit"
    row = commits[0]
    if isinstance(row, dict) and head and row.get("sha") == head and forge_signed(row):
        return ""
    return "its commit is not the head as the forge signed it for Renovate"


def changed_lines(file):
    """The changed lines of one file as far as the forge shows them, with their sign."""
    return [line for line in (file.get("patch") or "").split("\n") if line[:1] in ("+", "-")]


def text_lines(file):
    """The changed lines, with their sign, of a file whose every change the forge shows."""
    lines = changed_lines(file)
    if not lines or len(lines) != file["changes"]:
        raise OtherChangeError(f"the forge shows no whole change of {file['filename']}")
    return lines


def whole_diff(file):
    """(old, new) changed lines of one modified file the forge lists with every change it has."""
    if file["status"] != "modified":
        raise OtherChangeError(f"the forge shows no whole change of {file['filename']}")
    lines = text_lines(file)
    return tuple([line[1:] for line in lines if line[0] == sign] for sign in "-+")


def own_move(path, old, new, rules):
    """The new line as a match of its form, where it moves an own project and nothing else."""
    for files, form, sources in LINES:
        was, now = form.fullmatch(old), form.fullmatch(new)
        if not files.fullmatch(path) or not was or not now:
            continue
        if any(was[key] != now[key] for key in form.groupindex if key != "new"):
            continue
        if sources and package_waits(now["name"], rules, sources):
            raise OtherChangeError(f"{path} moves {now['name']}, which is no own project")
        return now
    raise OtherChangeError(f"{path} changes more than the version of an own project")


def own_moves(files, rules):
    """{path: matches} of every changed line. A go.sum may follow the go.mod beside it, alone."""
    moves = {}
    for file in sorted(files, key=lambda file: file["filename"]):
        path, (old, new) = file["filename"], whole_diff(file)
        if GO_SUM.fullmatch(path):
            names = {move["name"] for move in moves.get(path.removesuffix("sum") + "mod", [])}
            sums = [SUM.fullmatch(line) for line in old + new]
            if not all(found and found[1] in names for found in sums):
                raise OtherChangeError(f"{path} changes sums of more than an own project")
        elif len(old) != len(new):
            raise OtherChangeError(f"{path} changes more than the version of an own project")
        else:
            moves[path] = [own_move(path, *pair, rules) for pair in zip(old, new, strict=True)]
    return moves


def pinned(move):
    """The repository whose commit a line of a workflow names."""
    return ENGINE if move.re is PIN else move["name"]


def check_requires(path, text, moves):
    """Hold go.mod lines that stand in no require directive, or whose module has a replace."""
    required = "\n".join(REQUIRE_BLOCK.findall(text)).split("\n")
    for move in moves:
        if not move.string.startswith("require") and move.string not in required:
            raise OtherChangeError(f"{path} names {move['name']} outside a require directive")
        if any("=>" in line and move["name"] in line for line in text.split("\n")):
            raise OtherChangeError(f"{path} replaces {move['name']}")


def check_moves(moves, read, holds):
    """Hold moved commits to the default branch of their repository, and modules to require."""
    found = [move for matches in moves.values() for move in matches if move.re is not REQUIRE]
    for repository, commit in sorted({(pinned(move), move["new"]) for move in found}):
        if not holds(repository, commit):
            where = f"on the default branch of {repository}"
            raise OtherChangeError(f"{commit[:12]} is not {where}")
    for path, matches in moves.items():
        if GO_MOD.fullmatch(path):
            check_requires(path, read(path), matches)


def content_gap(files, rules, read, holds):
    """Why the changed lines of a head move more than own projects, or "".

    files are the forge's rows of the change, rules those of the shared preset. read(path) is
    a file of the head, and holds(repository, commit) says whether the default branch of a
    repository has a commit. Both are asked only when every line has a form of the closed list.
    """
    if not 0 < len(files) < FILE_LIMIT:
        return "the forge does not list every file the head changes"
    try:
        check_moves(own_moves(files, rules), read, holds)
    except OtherChangeError as err:
        return str(err)
    return ""


# The third proof. The forge lists 100 commits at once; a longer pull request is not read.
COMMIT_LIMIT = 100
# The files the engine compiles from AGENTS.md for its clients; nothing runs them.
CONTEXT_FILES = (
    ".codex/rules.md",
    ".cursor/rules/hiss-invariants.mdc",
    ".gemini/GEMINI.md",
    ".github/copilot-instructions.md",
    ".windsurfrules",
    "CLAUDE.md",
)
RULESET = re.compile(r"\.github/rulesets/[\w-]+\.json", re.ASCII)
STANDARDS = ".standards.yaml"
# What every hold of an unread or unlisted file ends with.
STAY = "so the three days stay"
# What a rule may hold that switches updates off.
SWITCH_KEYS = frozenset(
    {
        "description",
        "enabled",
        "matchDatasources",
        "matchDepNames",
        "matchFileNames",
        "matchManagers",
        "matchPackageNames",
    }
)
# The devcontainer files the engine renders (internal/devcontainer of the engine).
DOCKERFILE = ".devcontainer/Dockerfile.praetor"
DEVCONTAINER = ".devcontainer/devcontainer.json"
PART = re.compile(r"\.devcontainer/praetor-source\.[0-9]{3}\.b64")
BUNDLE = re.compile(rf"{re.escape(DOCKERFILE)}|{re.escape(DEVCONTAINER)}|{PART.pattern}")
PART_LIMIT = 12  # maxBootstrapParts of the engine
ARCHIVE_BYTES = 64 * 1024 * 1024
SOURCE_LINE = re.compile(
    r"\A# Praetor bootstrap v1; selected source digest (sha256:[0-9a-f]{64})\n"
)
COPIES = re.compile(r'(?:^COPY \["praetor-source\.[^\n]*\n)+', re.MULTILINE)
ARCHIVE_SUM = re.compile(
    r"(?<=^RUN echo ')[0-9a-f]{64}(?=  /tmp/praetor-source\.tar\.gz' )", re.MULTILINE
)
BUILDER = re.compile(r"^FROM (\S+) AS praetor_build$", re.MULTILINE)
RUNTIME = re.compile(r"^FROM (\S+)$", re.MULTILINE)
LINTER = re.compile(
    r"^RUN GOBIN=/out /usr/local/go/bin/go install -trimpath "
    r"github\.com/golangci/golangci-lint/v2/cmd/golangci-lint@(\S+)$",
    re.MULTILINE,
)
GO_FEATURE = re.compile(r'^\tGoFeatureRef +=[ ]"([^"\n]+)"$', re.MULTILINE)
ENGINE_SOURCE = "internal/devcontainer/devcontainer.go"
GO_DEFAULT = re.compile(r'^\tDefaultGoVersion +=[ ]"([0-9]+(?:\.[0-9]+){1,2})"$', re.MULTILINE)
TAR_SIZE = re.compile(rb"[0-7]{11}\x00")
# What the engine captures of its source (internal/devcontainer/bootstrap_closure.go).
BUILD_PACKAGE = "cmd/standardsctl"
MODULE_FILES = frozenset({"go.mod", "go.sum", "LICENSE"})
GO_MODULE = re.compile(r"^module[ \t]+(\S+)", re.MULTILINE)
GO_IMPORTS = re.compile(
    r'^import[ \t]*\((.*?)^[ \t]*\)|^import[ \t]+(?:[\w.]+[ \t]+)?("[^"\n]*")',
    re.MULTILINE | re.DOTALL,
)
GO_EMBED = re.compile(r"^//go:embed[ \t]+(.+)$", re.MULTILINE)
NAMED = re.compile(r'"([^"\n]+)"')


class Forge(NamedTuple):
    """The reads of the third proof, given by the caller; each raises where it has no answer."""

    compare: object  # (base commit, head) -> the forge's comparison
    text: object  # (path, commit) -> a file of the repository
    engine: object  # (path, commit) -> a file of the engine
    names: object  # (commit) -> {name: blob sha} of the plain files in .devcontainer
    blob: object  # (sha) -> the bytes of a blob of the repository
    tree: object  # (commit) -> {path: blob sha} of the engine, whole
    holds: object  # (repository, commit) -> whether its default branch has the commit
    signed: object  # (payload, signature) -> whether the fleet's key made the signature


def git_sha(kind, body):
    """The name git gives an object."""
    return hashlib.sha1(b"%s %d\0" % (kind, len(body)) + body, usedforsecurity=False).hexdigest()


def fleet_signed(row, signed):
    """Whether the fleet's key signed this very commit. The commit is rebuilt from what was
    signed and the signature, so a signature of another commit does not count.
    """
    proof = row["commit"]["verification"]
    payload, signature = proof.get("payload"), proof.get("signature")
    if not isinstance(payload, str) or not isinstance(signature, str):
        return False
    headers, gap, message = payload.partition("\n\n")
    block = signature.removesuffix("\n").replace("\n", "\n ")
    body = f"{headers}\ngpgsig {block}{gap}{message}".encode()
    return git_sha(b"commit", body) == row["sha"] and signed(payload, signature) is True


def branch_gap(head, pull, pushes):
    """Why the pull request is not at this head, or too long to be read whole, or ""."""
    if not isinstance(pushes, list) or not isinstance(pull, dict):
        raise ValueError("the pull request or the pushes of its branch are no answer")
    newest = pushes[0] if pushes and isinstance(pushes[0], dict) else {}
    if not head or pull["head"]["sha"] != head or newest.get("after") != head:
        return "the branch has moved past the head that was judged"
    if not 0 < pull["commits"] <= COMMIT_LIMIT:
        return (
            f"the pull request has {pull['commits']} commits, more than {COMMIT_LIMIT} are not read"
        )
    if not 0 < pull["changed_files"] < FILE_LIMIT:
        count = pull["changed_files"]
        return f"the pull request changes {count} files, the forge does not list so many"
    return ""


def commits_gap(head, pull, commits, pushes, signed):
    """Why some commit of the pull request is neither Renovate's nor the fleet's, or ""."""
    if not isinstance(commits, list):
        raise ValueError("the commits of the pull request are no list")
    if len(commits) != pull["commits"] or head not in {row["sha"] for row in commits}:
        return "the forge does not list every commit of the pull request"
    ours = {
        push.get("after")
        for push in pushes
        if isinstance(push, dict) and is_renovate(push.get("actor"))
    }
    for row in commits:
        if not (forge_signed(row) and row["sha"] in ours or fleet_signed(row, signed)):
            return (
                f"commit {row['sha'][:12]} is neither one the forge signed for Renovate and its "
                "app pushed, nor signed with the fleet key"
            )
    return ""


def canonical(value):
    """One text for equal JSON values; true is not 1 there."""
    return json.dumps(value, sort_keys=True)


def gains_names(old, new):
    """Whether a rule is its base rule switching off more packages: a rule that switches updates
    off, the same but for further package names, none of which takes one out ("!").
    """
    names, more = old.get("matchPackageNames"), new.get("matchPackageNames")
    if old.get("enabled") is not False or not all(isinstance(n, list) for n in (names, more)):
        return False
    same = canonical({**old, "matchPackageNames": []}) == canonical(
        {**new, "matchPackageNames": []}
    )
    return same and set(names) <= set(more) and not any(name.startswith("!") for name in more)


def check_switches(old, new):
    """Hold a Renovate configuration that differs from its base in more than rules that switch
    updates off: such a rule added, or one that gains package names. Everything else is as it was,
    every age included.
    """
    want, given = settings(old), settings(new)
    left = want.pop("packageRules", [])
    added = []
    for rule in given.pop("packageRules", []):
        if left and (canonical(rule) == canonical(left[0]) or gains_names(left[0], rule)):
            left.pop(0)
        else:
            added.append(rule)
    off = all(rule.get("enabled") is False and rule.keys() <= SWITCH_KEYS for rule in added)
    if left or not off or canonical(want) != canonical(given):
        raise OtherChangeError(f"{CONFIG} changes more than rules that switch updates off")


def part_name(number):
    """The name of one part of the source archive."""
    return f"praetor-source.{number:03}.b64"


def dockerfile_form(text):
    """(the Dockerfile without what the captured source sets, the sum of its archive, the number
    of its parts).
    """
    head, copies, sums = SOURCE_LINE.match(text), COPIES.findall(text), ARCHIVE_SUM.findall(text)
    count = copies[0].count("\n") if len(copies) == 1 else 0
    lines = "".join(
        f'COPY ["{part_name(number)}", "/tmp/praetor-source/{number:03}.b64"]\n'
        for number in range(min(count, PART_LIMIT))
    )
    if not head or len(sums) != 1 or not count or copies[0] != lines:
        raise OtherChangeError(f"{DOCKERFILE} is not in the form of the engine's rendering")
    form = ARCHIVE_SUM.sub("*", COPIES.sub("COPY *\n", text[head.end() :]))
    return form, sums[0], count


def unpacked(packed):
    """The content of one gzip stream up to ARCHIVE_BYTES; anything behind it refuses."""
    reader = zlib.decompressobj(wbits=31)
    content = reader.decompress(packed, ARCHIVE_BYTES)
    if not reader.eof or reader.unused_data:
        raise OtherChangeError("the source archive is not one whole gzip stream within its bound")
    return content


def members(tar):
    """(name, content) of each file of an archive in the ustar form the engine writes. Any other
    entry or form refuses it, so the build cannot unpack what was not read here.
    """
    at = 0
    while at + 512 <= len(tar):
        header = tar[at : at + 512]
        if not any(header) and not any(tar[at:]):
            return
        plain = header[156:157] == b"0" and header[257:265] == b"ustar\x0000"
        if not plain or any(header[157:257]) or not TAR_SIZE.fullmatch(header[124:136]):
            break
        size = int(header[124:135], 8)
        content = tar[at + 512 : at + 512 + size]
        if len(content) != size:
            break
        name, folder = header[:100].split(b"\0")[0], header[345:500].split(b"\0")[0]
        yield (folder + b"/" + name if folder else name).decode(), content
        at += 512 + (size + 511) // 512 * 512
    raise OtherChangeError("the source archive is not a plain archive of files")


def embedded(folder, source, tree):
    """(the files the go:embed lines of one Go file match, those of them that may be left out): a
    pattern with a wildcard may leave out a file that the Go file itself names in a string.
    """
    wanted, optional = set(), set()
    named = {posixpath.join(folder, name) for name in NAMED.findall(source)}
    for word in " ".join(GO_EMBED.findall(source)).split():
        pattern = posixpath.join(folder, word).split("/")
        found = {
            path
            for path in tree
            if path.count("/") == len(pattern) - 1
            and all(map(fnmatch.fnmatchcase, path.split("/"), pattern))
        }
        if not found:
            raise OtherChangeError(f"{folder} embeds {word}, which names no file, {STAY}")
        wanted |= found
        if GLOB.search(word):
            optional |= found & named
    return wanted, optional


def imported(source, module):
    """The folders of the module's packages that one Go file imports."""
    names = [
        name
        for block, single in GO_IMPORTS.findall(source)
        for name in NAMED.findall(block or single)
    ]
    return [name.removeprefix(f"{module}/") for name in names if name.startswith(f"{module}/")]


def check_complete(held, tree):
    """Hold an archive without a file that the engine's capture holds: the module files, each Go
    file of every package the build reaches and what those embed.
    """
    for name in sorted(MODULE_FILES - held.keys()):
        raise OtherChangeError(f"the source archive lacks {name}, {STAY}")
    module = GO_MODULE.search(held["go.mod"].decode())[1]
    folders = {}
    for path in tree:
        folders.setdefault(posixpath.dirname(path), []).append(path)
    wanted, optional, queue = set(), set(), [BUILD_PACKAGE]
    for folder in queue:  # each folder enters once, so the tree bounds the walk
        for path in folders.get(folder, []):
            if path.endswith(".go") and not path.endswith("_test.go"):
                source = held.get(path, b"").decode()
                queue += [name for name in imported(source, module) if name not in queue]
                more, spare = embedded(folder, source, tree)
                wanted |= more | {path}
                optional |= spare
    if not folders.get(BUILD_PACKAGE):
        raise OtherChangeError(f"the engine has no {BUILD_PACKAGE} to build, {STAY}")
    for name in sorted(wanted - optional - held.keys()):
        raise OtherChangeError(f"the source archive lacks {name}, {STAY}")


def source_digest(held):
    """The digest the engine records of its captured source (bootstrapSourceDigest)."""
    total = hashlib.sha256()
    for name in sorted(held):
        total.update(name.encode() + b"\0" + hashlib.sha256(held[name]).digest())
    return f"sha256:{total.hexdigest()}"


def check_archive(forge, head, commit, dockerfile, total, count):
    """Hold the parts at the head: their sum is the one the Dockerfile checks, the archive holds
    the whole source the engine captures, every file the engine's own byte for byte, and the
    Dockerfile names the digest of exactly these files.
    """
    names, framed = forge.names(head), []
    for number in range(count):
        part = part_name(number)
        if part not in names:
            raise OtherChangeError(f".devcontainer/{part} is missing at the head, {STAY}")
        framed.append(forge.blob(names[part]))
        if git_sha(b"blob", framed[-1]) != names[part]:
            raise OtherChangeError(f"{part} was not read as the head holds it, {STAY}")
    packed = base64.b64decode(b"".join(framed), validate=True)
    if hashlib.sha256(packed).hexdigest() != total:
        raise OtherChangeError(f"the source archive does not have the sum {DOCKERFILE} checks")
    tree, held = forge.tree(commit), {}
    for name, content in members(unpacked(packed)):
        if name in held or tree.get(name) != git_sha(b"blob", content):
            where = f"no file of {ENGINE} at {commit[:12]}"
            raise OtherChangeError(f"the source archive holds {name}, which is {where}")
        held[name] = content
    check_complete(held, tree)
    if source_digest(held) != SOURCE_LINE.match(dockerfile)[1]:
        raise OtherChangeError(f"{DOCKERFILE} names another source digest than its archive has")


def recorded(dockerfile, total, count):
    """What devcontainer.json records of a Dockerfile and its archive."""
    spec = {
        "version": 1,
        "state": "source-bundle",
        "builderImage": BUILDER.search(dockerfile)[1],
        "baseImage": RUNTIME.search(dockerfile)[1],
        "sourceSHA256": SOURCE_LINE.match(dockerfile)[1],
        "archiveSHA256": f"sha256:{total}",
        "archiveParts": count,
        "dockerfileSHA256": f"sha256:{hashlib.sha256(dockerfile.encode()).hexdigest()}",
    }
    if linter := LINTER.search(dockerfile):
        spec["golangciLintVersion"] = linter[1]
    return spec


def check_devcontainer(old, new, spec, source):
    """Hold a devcontainer.json that differs from its base in more than the record of the bundle
    and the engine's defaults of its Go feature, which its source at the pinned commit names.
    """
    want, given = (
        json.loads(text, object_pairs_hook=unique, parse_constant=no_number) for text in (old, new)
    )
    want["customizations"]["praetor"]["bootstrap"] = spec
    features, versions = GO_FEATURE.findall(source), GO_DEFAULT.findall(source)
    if len(features) != 1 or len(versions) != 1:
        raise OtherChangeError(f"{ENGINE_SOURCE} of the engine names no default Go")
    feature, default = features[0], {"installGoTools": False, "version": versions[0]}
    moved = given.get("features", {}).get(feature)
    if feature in want.get("features", {}) and canonical(moved) == canonical(default):
        want["features"][feature] = default
    if canonical(want) != canonical(given):
        raise OtherChangeError(f"{DEVCONTAINER} changes more than the bundle of the engine")


def check_bundle(files, moves, forge, head, base):
    """Hold the devcontainer files to the engine at the one commit this pull request pins it to:
    the Dockerfile is the engine's own there but for its source, the archive holds the engine's
    files alone, and devcontainer.json records those two.
    """
    commits = {
        move["new"]
        for matches in moves.values()
        for move in matches
        if move.re is not REQUIRE and pinned(move) == ENGINE
    }
    if len(commits) != 1:
        raise OtherChangeError(f"{files[0]['filename']} changes without one new pin of {ENGINE}")
    commit = commits.pop()
    dockerfile = forge.text(DOCKERFILE, head)
    form, total, count = dockerfile_form(dockerfile)
    if form != dockerfile_form(forge.engine(DOCKERFILE, commit))[0]:
        where = f"the engine's own at {commit[:12]}"
        raise OtherChangeError(f"{DOCKERFILE} is not {where}")
    parts = {f".devcontainer/{part_name(number)}" for number in range(count)}
    for file in files:
        name = file["filename"]
        if PART.fullmatch(name) and (name in parts) == (file["status"] == "removed"):
            raise OtherChangeError(f"{name} does not fit the parts {DOCKERFILE} copies")
    check_archive(forge, head, commit, dockerfile, total, count)
    spec = recorded(dockerfile, total, count)
    source = forge.engine(ENGINE_SOURCE, commit)
    check_devcontainer(forge.text(DEVCONTAINER, base), forge.text(DEVCONTAINER, head), spec, source)


def without_exceptions(source):
    """.standards.yaml without its exceptions, as one text to compare; a doubled key refuses."""
    import yaml  # the train imports this module on a runner and never asks this

    class Unique(yaml.SafeLoader):
        """A loader that refuses a key that stands twice."""

    def mapping(loader, node):
        names = [key.value for key, _ in node.value]
        if len(set(names)) < len(names):
            raise ValueError("a key stands twice in one object")
        return loader.construct_mapping(node)

    Unique.add_constructor("tag:yaml.org,2002:map", mapping)
    try:
        body = yaml.load(source, Unique)
    except yaml.YAMLError as err:
        raise ValueError(f"not plain YAML ({type(err).__name__})") from err
    if not isinstance(body, dict):
        raise ValueError("it is no mapping")
    body.pop("exceptions", None)
    return json.dumps(body, sort_keys=True, default=repr)


def check_exceptions(old, new):
    """Hold a .standards.yaml that differs from its base outside its exceptions."""
    if without_exceptions(old) != without_exceptions(new):
        raise OtherChangeError(f"{STANDARDS} changes more than its exceptions, {STAY}")


@contextlib.contextmanager
def reading(path):
    """Content that cannot be read is a hold that names its file."""
    try:
        yield
    except (
        AttributeError,
        IndexError,
        KeyError,
        RecursionError,
        TypeError,
        ValueError,
        zlib.error,
    ) as err:
        raise OtherChangeError(
            f"{path} was not read ({type(err).__name__}: {err}), {STAY}"
        ) from err


# The closed list of the files a taken-over head may change.
KINDS = (
    ("workflow", WORKFLOW),
    ("context", re.compile("|".join(map(re.escape, CONTEXT_FILES)))),
    ("renovate", re.compile(re.escape(CONFIG))),
    ("standards", re.compile(re.escape(STANDARDS))),
    ("ruleset", RULESET),
    ("bundle", BUNDLE),
)


def by_kind(files):
    """{kind: files}. The first file outside the list is named, and so is a new, renamed or
    removed one, save a part of the source archive.
    """
    kinds = {}
    for file in sorted(files, key=lambda file: file["filename"]):
        path, status = file["filename"], file["status"]
        kind = next((kind for kind, form in KINDS if form.fullmatch(path)), None)
        if kind is None:
            raise OtherChangeError(f"{path} is not a file this proof reads, {STAY}")
        if status != "modified" and not (PART.fullmatch(path) and status in ("added", "removed")):
            raise OtherChangeError(f"{path} is {status}, which this proof does not read, {STAY}")
        kinds.setdefault(kind, []).append(file)
    return kinds


def check_onboarding(file, forge, head):
    """Prove the head adds the shared preset alone, with no age override or other package."""
    with reading(CONFIG):
        text = forge.text(CONFIG, head)
        raw = text.encode()
        if len(raw) > MAX_BYTES or file.get("sha") != git_sha(b"blob", raw):
            raise OtherChangeError(f"{CONFIG} does not match the added blob, {STAY}")
        body = json.loads(text, object_pairs_hook=unique, parse_constant=no_number)
        if body != {
            "$schema": "https://docs.renovatebot.com/renovate-schema.json",
            "extends": [SHARED],
        }:
            raise OtherChangeError(f"{CONFIG} must add only the shared preset, {STAY}")


def check_files(files, rules, forge, head, base):
    """Judge every file of a taken-over head by its structure."""
    if len(files) == 1 and files[0]["filename"] == CONFIG and files[0]["status"] == "added":
        check_onboarding(files[0], forge, head)
        return
    kinds = by_kind(files)
    moves = own_moves(kinds.get("workflow", []), rules)
    check_moves(moves, None, forge.holds)
    for file in kinds.get("context", []):
        text_lines(file)
    for kind, same in (("renovate", check_switches), ("standards", check_exceptions)):
        for file in kinds.get(kind, []):
            path = file["filename"]
            with reading(path):
                same(forge.text(path, base), forge.text(path, head))
    for file in kinds.get("ruleset", []):
        with reading(file["filename"]):
            given = forge.text(file["filename"], head)
            json.loads(given, object_pairs_hook=unique, parse_constant=no_number)
    if "bundle" in kinds:
        with reading(DEVCONTAINER):
            check_bundle(kinds["bundle"], moves, forge, head, base)


def taken_over_gap(head, pull, pushes, commits, rules, forge):
    """Why a head the fleet pushed is not proven to move own projects alone, or "".

    pull is the forge's row of the pull request, pushes the newest 100 of its branch, commits its
    first 100 and rules those of the shared preset; forge is a Forge.
    """
    said = branch_gap(head, pull, pushes)
    said = said or commits_gap(head, pull, commits, pushes, forge.signed)
    if said:
        return said
    change = forge.compare(pull["base"]["sha"], head)
    if len(change["files"]) != pull["changed_files"]:
        return "the forge does not list every file the head changes"
    try:
        check_files(change["files"], rules, forge, head, change["merge_base_commit"]["sha"])
    except OtherChangeError as err:
        return str(err)
    return ""
