# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the check of the preset's fork list against a synthetic forge."""

from __future__ import annotations

import json
import sys

import forge
import preset_forks
import pytest
from conftest import ROOT

PRESET = json.loads((ROOT / "default.json").read_text(encoding="utf-8"))


def fork(name, **changes):
    """One row of the forge's listing of repositories."""
    return {"full_name": name, "fork": True, "private": False, **changes}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run the command on a preset, with the given rows and root projects as the forge."""

    def call(rows=(), sources=None, preset=PRESET):
        asked = []

        def paged(path, key):
            assert key is None
            asked.append(path)
            owner = path.removeprefix("users/").removesuffix("/repos?type=owner")
            return [r for r in rows if str(r["full_name"]).lower().startswith(f"{owner}/")]

        def api(path):
            asked.append(path)
            full = (sources or {}).get(path.removeprefix("repos/"))
            parent = {"parent": {"full_name": "tekmora/between"}}
            return {**parent, "source": {"full_name": full}} if full else parent

        monkeypatch.setattr(forge, "paged", paged)
        monkeypatch.setattr(forge, "api", api)
        file = tmp_path / "preset.json"
        file.write_text(json.dumps(preset), encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["preset_forks.py", "check", str(file)])
        try:
            code = preset_forks.main()
        except SystemExit as stop:
            code = stop.code
        out = capsys.readouterr()
        return code, out.out, out.err, asked

    return call


def without(preset, start, **changes):
    """A copy of the preset whose rules of that description are changed."""
    copy = json.loads(json.dumps(preset))
    for rule in copy["packageRules"]:
        if rule.get("description", "").startswith(start):
            rule.update(changes)
    return copy


def test_listed_forks_pass_without_a_second_read(run):
    code, out, err, asked = run([fork("lusoris/llama-swap"), fork("vidiko/FFmpeg")])
    assert (code, err) == (0, "")
    assert out == "2 public forks read, 0 missing\n"
    owners = preset_forks.own_organisations(PRESET)
    assert asked == [f"users/{owner}/repos?type=owner" for owner in owners]
    assert {"lusoris", "goph-arr"} <= set(owners)


def test_a_new_fork_of_an_outside_project_is_named(run):
    rows = [fork("tekmora/new-fork"), fork("lusoris/llama-swap-ui")]
    sources = {"tekmora/new-fork": "outside/new", "lusoris/llama-swap-ui": "outside/ui"}
    code, out, err, _ = run(rows, sources)
    assert code == 1
    assert "tekmora/new-fork: fork of outside/new" in err
    assert "lusoris/llama-swap-ui: fork of outside/ui" in err
    assert out == "2 public forks read, 2 missing\n"


@pytest.mark.parametrize("rule", ["keep the three-day", "keep the release age"])
def test_one_rule_without_the_fork_is_enough_to_fail(run, rule):
    start = preset_forks.FORKS + rule
    preset = without(PRESET, start, matchPackageNames=["/^lusoris\\/other(\\/|$)/i"])
    code, _, err, _ = run([fork("vidiko/zimg")], {"vidiko/zimg": "sekrit-twc/zimg"}, preset)
    assert code == 1
    assert "vidiko/zimg" in err


@pytest.mark.parametrize(
    "known",
    [
        r"(github\.com\/|ghcr\.io\/|@)",
        r"(ghcr\.io\/|@)?",
        r"(github\.com\/|@)?",
        r"(github\.com\/|ghcr\.io\/)?",
    ],
    ids=["no-plain-name", "no-github-address", "no-image-address", "no-npm-name"],
)
def test_a_rule_that_misses_one_form_of_the_name_fails(run, known):
    preset = without(PRESET, preset_forks.FORKS, matchPackageNames=[f"/^{known}vidiko\\/zimg$/i"])
    code, _, err, _ = run([fork("vidiko/zimg")], {"vidiko/zimg": "sekrit-twc/zimg"}, preset)
    assert code == 1
    assert "vidiko/zimg: fork of sekrit-twc/zimg" in err


@pytest.mark.parametrize(
    "row",
    [
        fork("tekmora/own-copy"),
        fork("tekmora/plain", fork=False),
        fork("tekmora/hidden", private=True),
        {"full_name": "tekmora/unknown", "fork": True},
    ],
    ids=["own-source", "no-fork", "private", "unknown-visibility"],
)
def test_other_repositories_need_no_entry(run, row):
    code, out, err, _ = run([row], {"tekmora/own-copy": "Plurano/own-copy"})
    assert (code, err) == (0, "")
    assert "hidden" not in out


def test_a_fork_without_a_known_source_is_not_judged(run):
    code, _, err, _ = run([fork("tekmora/new-fork")])
    assert code == 2
    assert "no source of the fork tekmora/new-fork" in err


@pytest.mark.parametrize("start", [preset_forks.OWN, preset_forks.FORKS])
def test_a_missing_rule_is_refused(run, start):
    code, out, err, asked = run(preset=without(PRESET, start, description="Something else"))
    assert (code, out, asked) == (2, "", [])
    assert f"no rule '{start}...'" in err


@pytest.mark.parametrize("preset", [[], None, {}, {"packageRules": None}, {"packageRules": [None]}])
def test_a_malformed_preset_is_refused(run, preset):
    code, out, err, asked = run(preset=preset)
    assert (code, out, asked) == (2, "", [])
    assert "error:" in err


@pytest.mark.parametrize("start", [preset_forks.OWN, preset_forks.FORKS])
@pytest.mark.parametrize("names", [None, [], ["/^(a)\\//i", "/^(b)\\//i"], ["lusoris/**"]])
def test_an_unreadable_rule_is_refused(run, start, names):
    code, out, err, _ = run(preset=without(PRESET, start, matchPackageNames=names))
    assert (code, out) == (2, "")
    assert "the rule" in err or "no rule" in err


@pytest.mark.parametrize(
    "pattern",
    ["/^(a|)\\//i", "/^()\\//i", "/^(a|B)\\//i", "/^(a|b.*)\\//i", "(a)\\//i", "/^(a)/i", "/^(a"],
    ids=["empty-name", "no-name", "capital", "wildcard", "no-start", "no-slash", "no-end"],
)
def test_a_rule_without_a_plain_list_of_organisations_is_refused(run, pattern):
    code, out, err, asked = run(
        preset=without(PRESET, preset_forks.OWN, matchPackageNames=[pattern])
    )
    assert (code, out, asked) == (2, "", [])
    assert "is no plain list of organisations" in err


def test_a_broken_expression_is_refused(run):
    code, out, err, _ = run(preset=without(PRESET, preset_forks.FORKS, matchPackageNames=["/(/i"]))
    assert (code, out) == (2, "")
    assert "holds a broken expression" in err


def test_a_failed_read_is_refused(run, monkeypatch):
    def fail(path, *, token=None):
        raise forge.ForgeError(f"GET {path}: 500")

    with monkeypatch.context() as patch:
        patch.setattr(preset_forks, "outside_source", lambda *_: fail("repos/x/y"))
        code, out, err, _ = run([fork("tekmora/new-fork")])
    assert (code, out) == (2, "")
    assert "GET repos/x/y: 500" in err


def test_too_many_organisations_are_refused():
    names = "|".join(f"org{n}" for n in range(preset_forks.MAX_OWNERS + 1))
    preset = without(PRESET, preset_forks.OWN, matchPackageNames=[f"/^({names})\\//i"])
    with pytest.raises(ValueError, match="more than 50 organisations"):
        preset_forks.own_organisations(preset)
