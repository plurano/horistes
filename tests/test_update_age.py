# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Which updates have no release age left.

update_age_table.json holds the rows and the answer each has to get. It is the same file in the
operations repository, whose landing helper judges by the same module.
"""

import gzip
import io
import json
import tarfile
import time
from pathlib import Path

import pytest
import taken_over_age
import update_age

ROOT = Path(__file__).resolve().parent.parent
TABLE = json.loads(Path(__file__).with_name("update_age_table.json").read_text(encoding="utf-8"))
SHARED_PRESET = (ROOT / "default.json").read_text(encoding="utf-8")
RULES = update_age.own_rules(json.dumps(TABLE["preset"]))
HEAD = TABLE["head"]
OWN = next(row for row in TABLE["changes"] if row["change"] == "a reusable workflow")["files"]


def test_git_blob_name():
    # git hash-object --stdin </dev/null in a Git repository using SHA-1.
    assert update_age.git_object_id("blob", b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_reject_unknown_object_type():
    with pytest.raises(ValueError, match="unsupported Git object type"):
        update_age.git_object_id("other", b"")


def test_reject_unknown_yaml_tag():
    with pytest.raises(ValueError, match="not plain YAML"):
        taken_over_age.without_exceptions("exceptions: !unsupported []")


def named(key):
    """A test id of the first characters of one field."""
    return lambda row: str(row[key])[:70]


def test_the_preset_of_the_table_decides_like_the_shared_one():
    """A new own organisation or another age has to reach the table, and with it both readers."""
    preset = update_age.settings(SHARED_PRESET)
    assert update_age.own_rules(SHARED_PRESET) == RULES
    for key in ("extends", "minimumReleaseAge"):
        assert preset[key] == TABLE["preset"][key]
    good = update_age.settings('{"extends": ["github>plurano/horistes"]}')
    assert update_age.config_gap(good, preset, RULES, 3, OWN) == ""
    longer = "a release age of '3 days' where 4 days are asked for"
    assert longer in update_age.config_gap(good, preset, RULES, 4, OWN)
    digest = next(row for row in TABLE["successes"] if row["success"] == "an outside digest alone")
    assert update_age.config_gap(good, preset, RULES, 3, digest["files"]) == digest["gap"]


def test_every_preset_of_the_list_was_judged():
    judged = {row["name"] for row in TABLE["presets"] if row["judged"]}
    assert judged | {update_age.SHARED} == update_age.PRESETS
    assert all(row["line"] and row["brings"] for row in TABLE["presets"])


@pytest.mark.parametrize("row", TABLE["pushes"], ids=range(len(TABLE["pushes"])))
def test_only_renovates_newest_push_makes_a_head_its_own(row):
    assert update_age.pushed(row["rows"], HEAD) is row["ours"]


@pytest.mark.parametrize("head", [None, ""])
def test_without_a_head_nothing_is_proven(head):
    push, commit = TABLE["pushes"][0]["rows"][0], TABLE["commits"][0]["rows"][0]
    assert not update_age.pushed([{**push, "after": head}], head)
    assert update_age.commit_gap([{**commit, "sha": head}], head)


@pytest.mark.parametrize("row", TABLE["statuses"], ids=range(len(TABLE["statuses"])))
def test_only_renovates_newest_success_lets_a_head_through(row):
    listed = [TABLE["job"]] * row["above"] + row["rows"]
    assert update_age.status_gap(listed[: update_age.STATUS_PAGE]) == row["gap"]


@pytest.mark.parametrize("row", TABLE["commits"], ids=range(len(TABLE["commits"])))
def test_only_one_commit_the_forge_signed_for_renovate_counts(row):
    assert update_age.commit_gap(row["rows"], HEAD) == row["gap"]


@pytest.mark.parametrize("row", TABLE["settings"], ids=named("text"))
def test_settings_take_from_a_success_what_the_table_says(row):
    if "unread" in row:
        with pytest.raises(ValueError) as refusal:
            update_age.settings(row["text"])
        assert str(refusal.value).startswith(row["unread"])
        return
    given = update_age.settings(row["text"])
    assert update_age.config_gap(given, TABLE["preset"], RULES, TABLE["days"], OWN) == row["gap"]


@pytest.mark.parametrize("row", TABLE["changes"], ids=named("change"))
def test_only_a_change_of_known_lines_moves_an_own_project(row):
    def read(path):
        return row["texts"][path]

    def holds(repository, commit):
        if repository == update_age.ENGINE:
            return commit in row["engine"]
        return commit not in row.get("strays", [])

    for files in (row["files"], row["files"][::-1]):
        assert update_age.content_gap(files, RULES, read, holds) == row["gap"]


@pytest.mark.parametrize("row", TABLE["successes"], ids=named("success"))
def test_a_success_says_nothing_of_a_package_without_an_age(row):
    """The preset gives a new digest of an image none, so one passes with the group it stands in."""
    kept = [
        rule
        for rule in TABLE["preset"]["packageRules"]
        if not rule.keys() & set(row.get("rules_left_out", []))
    ]
    preset = {**TABLE["preset"], **row.get("more", {})}
    preset["packageRules"] = kept + row.get("more_rules", [])
    given = {"extends": [update_age.SHARED]}
    assert update_age.config_gap(given, preset, RULES, TABLE["days"], row["files"]) == row["gap"]


@pytest.mark.parametrize(
    ("age", "days"),
    [
        ("4320 minutes", 3),
        ("72 hours", 3),
        ("3 days", 3),
        ("1 week", 7),
        ("1 month", 30),
        ("1 year", 365),
    ],
)
def test_every_unit_of_an_age_has_its_length(age, days):
    assert not update_age.shorter(age, days)
    assert update_age.shorter(age, days + 0.001)


def test_a_long_line_of_digests_is_read_once():
    line = f"+{'a' * 200_000} " + f"{'b' * 250}/x:1@sha256:{'c' * 64} " * 3_000
    start = time.process_time()
    assert update_age.outside_digest(line, RULES)
    assert not update_age.outside_digest(f"+{'a/' * 200_000}", RULES)
    own = f"ghcr.io/plurano/base:1@sha256:{'c' * 64} " * 3_000
    assert not update_age.outside_digest(own, RULES)
    assert time.process_time() - start < 2


def test_the_table_has_both_answers_everywhere():
    for part, key in (
        ("statuses", "gap"),
        ("commits", "gap"),
        ("changes", "gap"),
        ("successes", "gap"),
    ):
        assert {bool(row[key]) for row in TABLE[part]} == {True, False}
    kinds = {row.get("gap") == "" if "gap" in row else None for row in TABLE["settings"]}
    assert kinds == {True, False, None}


@pytest.mark.parametrize("extra", [{}, {"patch": None}])
def test_nothing_is_asked_about_a_change_with_an_unknown_line(extra):
    """A read of a file or of the engine costs a call, so the lines are judged first."""
    pin = next(row for row in TABLE["changes"] if row["change"] == "the engine pin PRAETOR_REF")
    module = next(row for row in TABLE["changes"] if row["change"] == "an own module")
    other = {**pin["files"][0], "filename": "z", **extra}
    files = [*pin["files"], *module["files"], other]
    assert update_age.content_gap(files, RULES, pytest.fail, pytest.fail)


@pytest.mark.parametrize(("count", "whole"), [(299, True), (300, False), (301, False)])
def test_a_full_list_of_files_may_hide_more(count, whole):
    files = [{**OWN[0], "filename": f".github/workflows/{number}.yml"} for number in range(count)]
    given = {"extends": [update_age.SHARED]}
    content = update_age.content_gap(files, RULES, pytest.fail, lambda *_: True)
    for gap in (content, update_age.config_gap(given, TABLE["preset"], RULES, 3, files)):
        assert (gap == "") is whole
        assert whole or gap.startswith("the forge does not list every file the head changes")


def test_a_failed_read_is_no_answer():
    """The caller keeps the wait on anything raised here."""
    pin = next(row for row in TABLE["changes"] if row["change"] == "the engine pin PRAETOR_REF")

    def fail(*_):
        raise OSError("planted")

    with pytest.raises(OSError, match="planted"):
        update_age.content_gap(pin["files"], RULES, fail, fail)


@pytest.mark.parametrize("answer", [{"message": "Not Found"}, None, "x"])
def test_an_answer_that_is_no_list_is_refused(answer):
    for call in (update_age.pushed, update_age.commit_gap):
        with pytest.raises(ValueError, match="are no list"):
            call(answer, HEAD)
    with pytest.raises(ValueError, match="are no list"):
        update_age.status_gap(answer)


@pytest.mark.parametrize("row", [None, 3, [], {}, {"state": "success"}, {"context": None}])
def test_a_status_without_a_name_refuses_the_whole_list(row):
    """It may be the one that counts."""
    with pytest.raises(ValueError, match="names no context"):
        update_age.status_gap([TABLE["job"], row])


OPEN = [
    '{"a": "' + '\\"' * 16_384,
    "{" + "/* " * 16_384,
    "{" + "[ " * 16_384,
    '{"a": "' + '\\"' * 131_072,
    "{" + "/* " * 87_381,
    "{" + "// " * 87_381,
    '{"a": [' + "1, " * 87_381,
    '{"a": [' + "[" * 262_000,
    "{" + ", " * 131_072,
]


@pytest.mark.parametrize("text", OPEN, ids=range(len(OPEN)))
def test_an_open_text_is_read_once(text):
    """The short ones come first: a reader that goes back over them fails there in seconds."""
    start = time.process_time()
    with pytest.raises(ValueError, match="was not read"):
        update_age.settings(text)
    assert time.process_time() - start < 1


def test_a_configuration_past_a_bound_is_not_read_in_part():
    limit = update_age.MAX_BYTES
    assert update_age.settings('{"a": "' + "x" * (limit - 9) + '"}')
    for letter, count in (("x", limit - 8), ("\u00e4", limit // 2)):
        with pytest.raises(ValueError, match=f"more than {limit} bytes"):
            update_age.settings('{"a": "' + letter * count + '"}')
    with pytest.raises(ValueError, match="more than 100000 values"):
        update_age.settings(json.dumps({"a": [0] * update_age.MAX_VALUES}))


FREE = {"matchPackageNames": ["/^plurano\\//i"], "minimumReleaseAge": None}


@pytest.mark.parametrize(
    ("rules", "waits"),
    [
        ([], True),
        ([FREE], False),
        ([FREE, {**FREE, "minimumReleaseAge": "3 days"}], True),
        ([{**FREE, "minimumReleaseAge": "3 days"}, FREE], False),
        ([{**FREE, "matchDatasources": ["github-tags", "npm"]}], False),
        ([{**FREE, "matchDatasources": "npm"}], True),
        ([{**FREE, "matchUpdateTypes": ["digest"]}], True),
        ([{**FREE, "excludePackageNames": ["x"]}], True),
        ([{"minimumReleaseAge": None}], True),
        ([{"matchDatasources": ["github-tags"], "minimumReleaseAge": None}], True),
        ([FREE, {"matchDepNames": ["x"], "minimumReleaseAge": "3 days"}], True),
        ([FREE, {"matchDepNames": ["x"], "groupName": "x"}], False),
        ([{**FREE, "matchPackageNames": ["/^PLURANO\\//"]}], True),
        ([{**FREE, "matchPackageNames": "/^plurano\\//"}], False),
    ],
)
def test_the_last_rule_of_the_preset_that_matches_decides(rules, waits):
    """A rule with a condition this reader does not judge never exempts, but it can hold."""
    read = update_age.own_rules(json.dumps({"packageRules": rules}))
    gap = update_age.content_gap(OWN, read, pytest.fail, lambda *_: True)
    assert bool(gap) is waits


@pytest.mark.parametrize("name", ["plurano/horistes", "plurano/*", "!/x/", "/^plurano/x", ""])
def test_a_name_in_an_unknown_form_refuses_the_preset(name):
    with pytest.raises(ValueError, match="unknown form"):
        update_age.own_rules(json.dumps({"packageRules": [{**FREE, "matchPackageNames": [name]}]}))


def taken(row):
    """What the third proof says of the shared scenario after the edits of this row."""
    case = json.loads(json.dumps(TABLE["taken"]["scenario"]))
    for keys, value in row["edits"]:
        target = case
        for key in keys[:-1]:
            target = target[key]
        if keys[-1] == "+":
            target.append(value)
        else:
            target[keys[-1]] = value
    head, texts = case["head"], case["texts"]
    forge = taken_over_age.Forge(
        compare=lambda base, _sha: {"files": case["files"], "merge_base_commit": {"sha": base}},
        text=lambda file, commit: texts["head" if commit == head else "base"][file],
        engine=lambda file, _commit: case["engine"][file],
        names=lambda _commit: case["names"],
        blob=lambda sha: case["blobs"][sha].encode(),
        tree=lambda _commit: case["tree"],
        holds=lambda _repository, commit: commit not in case["strays"],
        signed=lambda _payload, signature: "fleet-key" in signature,
    )
    rows = (case["pull"], case["pushes"], case["commits"])
    return taken_over_age.taken_over_gap(head, *rows, RULES, forge)


@pytest.mark.parametrize("row", TABLE["taken"]["rows"], ids=named("case"))
def test_a_taken_over_head_needs_proven_commits_and_own_moves_alone(row):
    assert taken(row) == row["gap"]


def test_the_rows_of_a_taken_over_head_have_both_answers():
    assert {bool(row["gap"]) for row in TABLE["taken"]["rows"]} == {True, False}


def archive(*entries, form=tarfile.USTAR_FORMAT):
    """A tar stream of (name, type, content) entries."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=form) as tar:
        for name, kind, content in entries:
            info = tarfile.TarInfo(name)
            info.type, info.size = kind, len(content)
            tar.addfile(info, io.BytesIO(content))
    return raw.getvalue()


PLAIN = archive(("a/b", tarfile.REGTYPE, b"x" * 700), ("c", tarfile.REGTYPE, b""))
END = 512 + 1024 + 512


def test_a_plain_archive_is_read_whole():
    assert list(taken_over_age.members(PLAIN)) == [("a/b", b"x" * 700), ("c", b"")]
    assert taken_over_age.unpacked(gzip.compress(PLAIN)) == PLAIN


@pytest.mark.parametrize(
    "stream",
    [
        archive(("l", tarfile.SYMTYPE, b"")),
        archive(("d", tarfile.DIRTYPE, b"")),
        archive(("\u00e4" * 200, tarfile.REGTYPE, b"y"), form=tarfile.PAX_FORMAT),
        archive(("n" * 300, tarfile.REGTYPE, b"y"), form=tarfile.GNU_FORMAT),
        PLAIN[:END] + bytes(512) + PLAIN,
        PLAIN[:END],
        PLAIN[:800],
    ],
    ids=["link", "folder", "pax", "gnu", "a second archive", "no end", "a cut file"],
)
def test_another_form_of_archive_is_refused(stream):
    """What the build would unpack and this reader would not see keeps the wait."""
    with pytest.raises(update_age.OtherChangeError):
        list(taken_over_age.members(stream))


@pytest.mark.parametrize(
    "packed",
    [
        gzip.compress(PLAIN) * 2,
        gzip.compress(PLAIN)[:-9],
        gzip.compress(bytes(taken_over_age.ARCHIVE_BYTES + 1), 1),
    ],
    ids=["two streams", "a cut stream", "past the bound"],
)
def test_another_form_of_stream_is_refused(packed):
    with pytest.raises(update_age.OtherChangeError):
        taken_over_age.unpacked(packed)


def test_go_imports_ignore_parentheses_and_paths_in_comments():
    source = """import (
    "app/first" // "app/ignored"
    /*
    ) "app/skipped"
    */
    alias "app/last"
)
import "app/single"
"""
    assert taken_over_age.imported(source, "app") == ["first", "last", "single"]
