# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Verify the signed head of a branch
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

from update_age import (
    CONFIG,
    ENGINE,
    FILE_LIMIT,
    GLOB,
    MAX_BYTES,
    REQUIRE,
    SHARED,
    WORKFLOW,
    OtherChangeError,
    check_moves,
    forge_signed,
    git_object_id,
    is_renovate,
    no_number,
    own_moves,
    pinned,
    settings,
    text_lines,
    unique,
)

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
# Keep quoted strings intact. A closing parenthesis in a comment cannot end the import block.
GO_TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|`[^`]*`', re.DOTALL)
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
    try:
        commit = git_object_id("commit", body)
    except ValueError:
        return False
    return commit == row["sha"] and signed(payload, signature) is True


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
    ids = [row.get("sha") for row in commits]
    valid = all(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha) for sha in ids)
    if not valid or len(ids) != pull["commits"] or len(set(ids)) != len(ids) or head not in ids:
        return "the forge does not list every commit of the pull request"
    ours = {
        push.get("after")
        for push in pushes
        if isinstance(push, dict) and push.get("after") and is_renovate(push.get("actor"))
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
    source = GO_TOKEN.sub(lambda hit: " " if hit[0].startswith("/") else hit[0], source)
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
        if git_object_id("blob", framed[-1]) != names[part]:
            raise OtherChangeError(f"{part} was not read as the head holds it, {STAY}")
    packed = base64.b64decode(b"".join(framed), validate=True)
    if hashlib.sha256(packed).hexdigest() != total:
        raise OtherChangeError(f"the source archive does not have the sum {DOCKERFILE} checks")
    tree, held = forge.tree(commit), {}
    for name, content in members(unpacked(packed)):
        if name in held or tree.get(name) != git_object_id("blob", content):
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
        reader = Unique(source)
        try:
            body = reader.get_single_data()
        finally:
            reader.dispose()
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
        if len(raw) > MAX_BYTES or file.get("sha") != git_object_id("blob", raw):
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
