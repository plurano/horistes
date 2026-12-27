# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Caller templates: the tool renders what the engine's template call renders, or refuses.

The expected texts of the first table are what Go 1.27.1 text/template printed
for the same template and values, with the delimiters `<%` and `%>` and a
struct as context. The second table holds what the tool refuses; Go renders
some of it, and none of it is needed by a caller.
"""

from __future__ import annotations

import json
import sys

import pytest
from conftest import CALLER_IDS, CALLER_TEMPLATES, REUSABLE, ROOT
from test_lint import actionlint, zizmor

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
import render

# The runner label a consumer's adoption declares to actionlint, as here.
ACTIONLINT_CONFIG = ("-config-file", str(ROOT / ".github/actionlint.yaml"))
CONTEXT = {
    "RunnerTag": "ubuntu-26.04",
    "HasGPU": True,
    "Count": 7,
    "Shared": render.SAMPLE["Shared"],
    "Licence": render.SAMPLE["Licence"],
    "RequiredChecks": render.SAMPLE["RequiredChecks"],
}
COMMIT = render.SAMPLE["Shared"]["Commit"]
REAL = "templates/callers/licence.yml.tmpl"
REAL_SCORECARD = "templates/callers/scorecard.yml.tmpl"
TEMPLATE = "templates/callers/licence.yml.tmpl"
CALLED = ".github/workflows/licence.yml"
ISSUE = "tekmora/praetor#1212"
GOOD = f"""\
<%- /*
Required check: the job `result` reports the calling job's name ({ISSUE}).
*/ -%>
# SPDX-<%/* */%>FileCopyrightText: <% .Licence.CopyrightText %>
# SPDX-<%/* */%>License-Identifier: <% .Licence.Identifier %>
---
name: Licence check
on:
  pull_request:
permissions: {{}}
jobs:
  licence:
    name: Licence
    permissions:
      contents: read
    uses: <% .Shared.Repository %>/{CALLED}@<% .Shared.Commit %> # <% .Shared.Version %>
    with:
      path: docs

  result:
    name: Licence
    needs: licence
    if: always()
    runs-on: <% .RunnerTag %>
    timeout-minutes: 5
    permissions: {{}}
    steps:
      - name: Fail unless the licence check passed
        if: needs.licence.result != 'success'
        shell: bash
        run: |
          echo "The licence check did not pass."
          exit 1
"""
USES = f"    uses: <% .Shared.Repository %>/{CALLED}@<% .Shared.Commit %> # <% .Shared.Version %>\n"
EXCEPTIONS = f"""\
---
exceptions:
  - rule: required-check-is-reported
    path: .github/rulesets/main.json
    issue: {ISSUE}
    reason: the engine declares a name no run reports
    expires: "2026-12-31"
"""
DRAFT_ERROR = (
    'echo "::error title=Gate not run on a draft::The gate did not run because '
    'the pull request is a draft. It runs when the pull request is marked ready for review."'
)
TAIL_CONCURRENCY_GROUP = (
    "required-checks-${{ github.workflow }}-${{ github.event.pull_request.head.sha || github.sha }}"
)
RENDERED_REQUIRED = (
    '["Licence", "Secret scan", "Sign-off", "Workflow check", "Developer\'\'s certificate"]'
)
RENDERED = f"""\
# SPDX-FileCopyrightText: 2026 Owner <owner@example.org>
# SPDX-License-Identifier: EUPL-1.2
---
# Licence check: every file carries its licence information. The job is the
# shared workflow of owner/shared, named by commit.
name: Licence check

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, converted_to_draft]
  push:
    branches: ["main"]
  merge_group:

permissions: {{}}

concurrency:
  group: licence-${{{{ github.ref }}}}
  cancel-in-progress: true

jobs:
  # On a draft the licence call is skipped and spends no runner; the result job
  # still takes one runner briefly to report the draft; the check turns red
  # again when a ready pull request is converted to a draft.
  licence:
    name: Licence
    if: >-
      github.event_name != 'pull_request'
      || github.event.pull_request.draft == false
    permissions:
      contents: read
    uses: owner/shared/{CALLED}@{COMMIT} # v1.2.3
    with:
      runner: ubuntu-26.04

  # The forge reports the calling job above only as "Licence / REUSE lint",
  # never as "Licence", so a rule set that requires "Licence" waits forever.
  # This job reports "Licence" and fails unless the licence check passed; it
  # runs under always() so a failed, cancelled or skipped check still reports
  # here.
  result:
    name: Licence
    needs: licence
    if: always()
    runs-on: ubuntu-26.04
    timeout-minutes: 5
    permissions: {{}}
    steps:
      - name: Report the draft
        if: needs.licence.result == 'skipped'
        shell: bash
        run: >
          echo "::error title=Gate not run on a draft::The gate did not run
          because the pull request is a draft.
          It runs when the pull request is marked ready for review."

          exit 1
      - name: Fail unless the licence check passed
        if: needs.licence.result != 'success'
        shell: bash
        run: |
          echo "The licence check did not pass or was skipped on a draft."
          exit 1

  # One-shot tail after the gate result: same-repository pull requests only;
  # fork heads are judged by the scheduled sweep. Group keys caller and head
  # SHA so concurrent callers do not cancel one another (ADR-0108).
  required-checks:
    name: Required checks
    needs: result
    if: >-
      always()
      && (github.event_name != 'pull_request'
      || (github.event.pull_request.draft == false
      && github.event.pull_request.head.repo.full_name == github.repository))
    concurrency:
      group: {TAIL_CONCURRENCY_GROUP}
      cancel-in-progress: false
    permissions:
      contents: read # checks out the required-checks judge at its pinned commit
      checks: read # lists check runs on the target commit
      actions: read # lists workflow runs on the target commit
      statuses: write # posts the required-checks commit status
    uses: owner/shared/.github/workflows/required-checks.yml@{COMMIT} # v1.2.3
    with:
      runner: ubuntu-26.04
      required: '{RENDERED_REQUIRED}'
      pull-request-only: '["Sign-off"]'
      not-owed: '[]'
      apps: '{{}}'
"""


RENDERED_SCORECARD = f"""\
# SPDX-FileCopyrightText: 2026 Owner <owner@example.org>
# SPDX-License-Identifier: EUPL-1.2
---
# Scorecard: the supply-chain checks of this repository, reported to code
# scanning. The job is the shared workflow of owner/shared, named
# by commit. It runs in a public repository only.
name: Scorecard check

on:
  push:
    branches: [main]
  schedule:
    - cron: "23 4 * * 2"
  workflow_dispatch:

permissions: {{}}

concurrency:
  group: scorecard-${{{{ github.ref }}}}
  cancel-in-progress: true

jobs:
  scorecard:
    name: Scorecard
    permissions:
      contents: read
      security-events: write # the findings go to the forge's code scanning
      id-token: write # asked for by the called job; used only for a publication
    uses: owner/shared/.github/workflows/scorecard.yml@{COMMIT} # v1.2.3
    with:
      outside_hosts: {render.PUBLIC}
      publish: {render.PUBLIC}
"""


def check(tree, template=GOOD, called=REUSABLE, exceptions=EXCEPTIONS, hosts=""):
    files = {TEMPLATE: template, CALLED: called}
    if exceptions:
        files["exceptions.yaml"] = exceptions
    if hosts:
        files["hosts.toml"] = hosts
    return tree.write(files).tool("render.py", "check")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a <% .RunnerTag %> b", "a ubuntu-26.04 b"),
        ("a <%.RunnerTag%> b", "a ubuntu-26.04 b"),
        ("a <%\n.RunnerTag\n%> b", "a ubuntu-26.04 b"),
        ("a  <%- .RunnerTag -%>  \n b", "aubuntu-26.04b"),
        ("a <% .RunnerTag -%>\n\n  b", "a ubuntu-26.04b"),
        ("a\t\r\n<%- .Shared.Version -%>\r\n\tb", "av1.2.3b"),
        ("a <%-\t.RunnerTag %> b", "aubuntu-26.04 b"),
        ("a <% .HasGPU %> <% .Count %> b", "a true 7 b"),
        ("a <% .RunnerTag %><% .Count %> b", "a ubuntu-26.047 b"),
        ("a <<% .Count %>> b", "a <7> b"),
        ("${{ github.ref }} <% .RunnerTag %> ${{ x }}", "${{ github.ref }} ubuntu-26.04 ${{ x }}"),
        ("a <%/* note */%> b", "a  b"),
        ("a <%/**/%> b", "a  b"),
        ("a <%- /* note */ -%> \n b", "ab"),
        ("a <%-\n/* note */\t-%> b", "ab"),
        ("a <%/* note %> still */%> b", "a  b"),
    ],
)
def test_renders_what_the_engine_renders(text, expected):
    assert render.render(text, CONTEXT, "t") == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("a <% hostedGateOn %> b", "neither a field nor a note", id="function"),
        pytest.param('a <% .RunnerTag | printf "%s" %> b', "neither a field", id="pipeline"),
        pytest.param("a <% if .HasGPU %>x<% end %> b", "neither a field", id="condition"),
        pytest.param("a <% . %> b", "neither a field", id="whole-context"),
        pytest.param("a <% %> b", "neither a field", id="empty-action"),
        pytest.param("a <%-.RunnerTag%> b", "neither a field", id="trim-marker-without-space"),
        pytest.param("a <%- .RunnerTag-%> b", "neither a field", id="closing-marker-without-space"),
        pytest.param("a <%-x.RunnerTag %> b", "neither a field", id="text-behind-the-marker"),
        pytest.param("a <% .Missing %> b", "holds no field .Missing", id="undeclared-field"),
        pytest.param("a <% .Shared.Missing %> b", "holds no field", id="undeclared-inner-field"),
        pytest.param("a <% .runnerTag %> b", "holds no field", id="field-in-other-case"),
        pytest.param("a <% .Shared.Commit.X %> b", "holds no field", id="field-of-a-text"),
        pytest.param("a <% .Shared %> b", "no text, number or truth value", id="group-as-value"),
        pytest.param("a <% .RunnerTag b", "opened and not closed", id="unclosed-action"),
        pytest.param("a %> b", "closing delimiter is left", id="stray-closing-delimiter"),
        pytest.param("a <% /* note */ %> b", "neither a field", id="note-after-a-space"),
        pytest.param("a <%/* note */ %> b", "does not end at the closing", id="note-then-space"),
        pytest.param("a <%/* one */ two */%> b", "does not end at the closing", id="note-twice"),
        pytest.param("a <%/* never closed %> b", "note is opened and not closed", id="open-note"),
        pytest.param("", "template is empty", id="empty-template"),
    ],
)
def test_refuses_what_it_does_not_render(text, message):
    with pytest.raises(ciwf.ReadError, match=message):
        render.render(text, CONTEXT, "t")


def test_refusal_names_the_line_and_the_engine_issue():
    with pytest.raises(ciwf.ReadError) as caught:
        render.render("a\nb\n<% hostedGateOn %>\n", CONTEXT, "t.tmpl")
    assert str(caught.value).startswith("t.tmpl:3: ")
    assert "tekmora/praetor#1211" in str(caught.value)


def test_live_files_name_the_engine_under_its_present_address():
    """The engine moved to tekmora; its former address must not come back in the files read here.

    default.json names both owners on purpose, for consumers that still pin the former one; the
    next test holds the two together. Dated records and planted old addresses in tests are not
    live files.
    """
    templates = sorted((ROOT / "templates/callers").glob("*.yml.tmpl"))
    workflows = sorted((ROOT / ".github/workflows").glob("*.yml"))
    tools = sorted((ROOT / "tools").glob("*.py"))
    assert templates
    assert workflows
    assert tools
    files = [*templates, *workflows, *tools, ROOT / "exceptions.yaml"]
    former = "cordanaLLM/praetor"
    found = [
        str(path.relative_to(ROOT)) for path in files if former in path.read_text(encoding="utf-8")
    ]
    assert found == []


def test_the_preset_names_the_engine_under_both_addresses():
    """A package rule that names the engine by one of its two addresses names the other as well."""
    preset = json.loads((ROOT / "default.json").read_text(encoding="utf-8"))
    former, present = "cordanaLLM/praetor", "tekmora/praetor"
    listed = [rule.get("matchPackageNames", []) for rule in preset["packageRules"]]
    rules = [names for names in listed if any(former in n or present in n for n in names)]
    assert rules
    for names in rules:
        old = {name for name in names if former in name}
        assert {name.replace(former, present) for name in old} == {
            name for name in names if present in name
        }


def test_value_that_is_a_fraction_or_a_list_is_refused():
    for value in (1.5, ["a"], None):
        with pytest.raises(ciwf.ReadError, match="no text, number or truth value"):
            render.render("<% .Value %>", {"Value": value}, "t")


def test_value_is_not_read_as_template_text():
    assert render.render("<% .Value %>", {"Value": "<% .Other %> %>"}, "t") == "<% .Other %> %>"


def rendered_real_template(template=REAL):
    return render.render((ROOT / template).read_text(encoding="utf-8"), render.SAMPLE, template)


def test_licence_template_renders_into_the_recorded_caller():
    assert rendered_real_template() == RENDERED


@pytest.mark.parametrize(
    "template",
    [REAL, "templates/callers/required-checks.yml.tmpl"],
    ids=["licence", "sweep"],
)
def test_required_checks_quoted_json_round_trips(template):
    name = "Developer's certificate"
    inputs = {
        "required": [name, "Issuer's review"],
        "pull-request-only": [name],
        "not-owed": ["Issuer's review"],
        "apps": {name: "external-app"},
    }
    context = {
        **CONTEXT,
        "RequiredChecks": {
            field: json.dumps(inputs[key])
            for field, key in zip(
                ("Required", "PullRequestOnly", "NotOwed", "Apps"), inputs, strict=True
            )
        },
    }
    source = (ROOT / template).read_text(encoding="utf-8")
    doc = ciwf.loads(render.render(source, context, template), template)
    passed = doc["jobs"]["required-checks"]["with"]
    assert {key: json.loads(passed[key]) for key in inputs} == inputs


@pytest.mark.parametrize(
    ("required", "override", "expected"),
    [
        (["Licence", "Sign-off"], {}, ["Sign-off"]),
        (["Licence"], {}, []),
        (["Licence", "Sign-off"], {"PullRequestOnly": '["Licence"]'}, ["Licence"]),
    ],
    ids=["proposal-only", "absent", "explicit-override"],
)
def test_rendered_sign_off_defaults_to_proposals(required, override, expected):
    producer = "templates/callers/sign-off.yml.tmpl"
    assert set(ciwf.triggers(ciwf.loads(rendered_real_template(producer), producer))) == {
        "pull_request",
        "merge_group",
    }
    context = {
        **CONTEXT,
        "RequiredChecks": {
            "Required": json.dumps(required),
            "NotOwed": "[]",
            "Apps": "{}",
            **override,
        },
    }
    source = (ROOT / REAL).read_text(encoding="utf-8")
    doc = ciwf.loads(render.render(source, context, REAL), REAL)
    passed = doc["jobs"]["required-checks"]["with"]
    assert json.loads(passed["pull-request-only"]) == expected
    assert render._tail_problems(doc["jobs"]["required-checks"], doc, ROOT) == []


@pytest.mark.parametrize(
    "required",
    ["[" + "9" * 5000 + "]", '["Sign-off", NaN]'],
    ids=["huge-int", "nan-constant"],
)
def test_policy_default_reports_json_conversion_errors(required):
    context = {
        **CONTEXT,
        "RequiredChecks": {"Required": required, "NotOwed": "[]", "Apps": "{}"},
    }
    source = (ROOT / REAL).read_text(encoding="utf-8")
    with pytest.raises(ciwf.ReadError, match=r"\.RequiredChecks\.Required"):
        render.render(source, context, REAL)


def test_policy_default_reports_mocked_decoder_recursion_error(monkeypatch):
    """A mocked decoder RecursionError on tiny input surfaces as the named ReadError."""

    def recursing_loads(*args, **kwargs):
        raise RecursionError("mocked decoder failure")

    monkeypatch.setattr("json.loads", recursing_loads)
    context = {
        **CONTEXT,
        "RequiredChecks": {"Required": "[]", "NotOwed": "[]", "Apps": "{}"},
    }
    source = (ROOT / REAL).read_text(encoding="utf-8")
    with pytest.raises(ciwf.ReadError, match=r"\.RequiredChecks\.Required.*nesting too deep"):
        render.render(source, context, REAL)


def _tail_documents(source=RENDERED):
    doc = ciwf.loads(source, REAL)
    return doc["jobs"]["required-checks"], doc


@pytest.mark.parametrize("value", [7, ["a"], "x", None])
def test_tail_non_mapping_with_reports_one_problem(value):
    tail, doc = _tail_documents()
    tail["with"] = value
    assert render._tail_problems(tail, doc, ROOT) == [
        "job required-checks passes a with that is not a mapping"
    ]


def test_tail_empty_with_reports_missing_fields():
    tail, doc = _tail_documents()
    tail["with"] = {}
    problems = render._tail_problems(tail, doc, ROOT)
    assert all(
        f"job `required-checks` does not pass `{key}`" in problems for key in render.TAIL_WITH
    )


def test_tail_refuses_non_string_input_keys():
    tail, doc = _tail_documents()
    tail["with"].update({"extra": "value", 7: "value"})
    problems = render._tail_problems(tail, doc, ROOT)
    assert "job `required-checks` passes `7`, which the tail does not declare" in problems
    assert "job `required-checks` passes `extra`, which the tail does not declare" in problems


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("required", "not JSON", "required: invalid JSON"),
        ("apps", "[]", "apps: must be a JSON object"),
        ("pull-request-only", '["Missing"]', "pull-request-only: unknown context"),
        ("required", 7, "passes `required` as a non-string policy value"),
        ("required", "[]", "required: must not be empty"),
    ],
)
def test_tail_reports_invalid_judge_policy(field, value, message):
    tail, doc = _tail_documents()
    tail["with"][field] = value
    problems = render._tail_problems(tail, doc, ROOT)
    assert len(problems) == 1
    assert message in problems[0]
    if isinstance(value, str):
        assert problems[0].startswith("job required-checks passes a policy the judge refuses: ")


@pytest.mark.parametrize("name", ["Build", "Bob's check"])
def test_tail_accepts_smallest_policy_with_default_proposal_subset(name):
    context = {
        **CONTEXT,
        "RequiredChecks": {"Required": json.dumps([name]), "NotOwed": "[]", "Apps": "{}"},
    }
    source = (ROOT / REAL).read_text(encoding="utf-8")
    rendered = render.render(source, context, REAL)
    tail, doc = _tail_documents(rendered)
    assert json.loads(tail["with"]["required"]) == [name]
    assert tail["with"]["pull-request-only"] == "[]"
    assert render._tail_problems(tail, doc, ROOT) == []


def test_tail_accepts_sample_policy():
    tail, doc = _tail_documents()
    assert render._tail_problems(tail, doc, ROOT) == []


def test_tail_runner_input_requires_string(tree):
    source = (ROOT / REAL).read_text(encoding="utf-8")
    files = {
        name: (ROOT / name).read_text(encoding="utf-8")
        for name in (CALLED, render.TAIL_WORKFLOW, "hosts.toml")
    }
    tree.write({**files, "exceptions.yaml": EXCEPTIONS, REAL: source})
    assert tree.tool("render.py", "check").returncode == 0

    target = "      runner: <% .RunnerTag %>\n      required:"
    rendered_target = "      runner: ubuntu-26.04\n      required:"

    for blank in ('""', '"   "'):
        empty_tail, empty_doc = _tail_documents(
            RENDERED.replace(rendered_target, f"      runner: {blank}\n      required:")
        )
        assert render._tail_problems(empty_tail, empty_doc, ROOT) == [
            "job required-checks passes an empty `runner` value"
        ]
        tree.write({REAL: source.replace(target, f"      runner: {blank}\n      required:")})
        done_empty = tree.tool("render.py", "check")
        assert done_empty.returncode == 1, done_empty.stdout
        assert "job required-checks passes an empty `runner` value" in done_empty.stderr

    one_char_tail, one_char_doc = _tail_documents(
        RENDERED.replace(rendered_target, "      runner: x\n      required:")
    )
    assert render._tail_problems(one_char_tail, one_char_doc, ROOT) == []
    tree.write({REAL: source.replace(target, "      runner: x\n      required:")})
    assert tree.tool("render.py", "check").returncode == 0

    seq_tail, seq_doc = _tail_documents(
        RENDERED.replace(rendered_target, "      runner: [ubuntu-26.04]\n      required:")
    )
    assert render._tail_problems(seq_tail, seq_doc, ROOT) == [
        "job required-checks passes `runner` as a non-string value"
    ]
    tree.write({REAL: source.replace(target, "      runner: [ubuntu-26.04]\n      required:")})
    done = tree.tool("render.py", "check")
    assert done.returncode == 1, done.stdout
    assert "passes `runner` as a non-string value" in done.stderr


@pytest.mark.parametrize(
    ("branch", "pattern"),
    [("main", "main"), ("release/stable", "release/stable"), ("!ship+1,yes", r"\!ship\+1,yes")],
)
def test_licence_push_is_one_literal_default_branch(branch, pattern):
    text = render.render((ROOT / REAL).read_text(), {**CONTEXT, "DefaultBranch": branch}, REAL)
    doc = ciwf.loads(text, REAL)
    assert ciwf.triggers(doc)["push"]["branches"] == [pattern]
    assert doc["jobs"]["licence"]["name"] == doc["jobs"]["result"]["name"] == "Licence"


@pytest.mark.parametrize("branch", ["", "release/**", "main\n  forged: true", True])
def test_licence_refuses_invalid_branch(branch):
    with pytest.raises(ciwf.ReadError, match="DefaultBranch"):
        render.render((ROOT / REAL).read_text(), {**CONTEXT, "DefaultBranch": branch}, REAL)


def test_scorecard_template_renders_into_the_recorded_caller():
    assert rendered_real_template(REAL_SCORECARD) == RENDERED_SCORECARD


@pytest.mark.parametrize(
    ("template", "name"),
    sorted(CALLER_TEMPLATES.items()),
    ids=CALLER_IDS,
)
def test_rendered_caller_passes_both_linters(tree, template, name):
    """A rendered caller passes actionlint and zizmor checks."""
    tree.write({name: rendered_real_template(template)})
    done = actionlint(tree, name, *ACTIONLINT_CONFIG)
    assert done.returncode == 0, done.stdout + done.stderr
    done = zizmor(tree)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("template", "name"),
    sorted(CALLER_TEMPLATES.items()),
    ids=CALLER_IDS,
)
def test_rendered_caller_fails_each_linter_on_its_planted_defect(tree, template, name):
    """Each linter rejects its planted defect in every rendered caller."""
    text = rendered_real_template(template)
    pin = "@" + render.SAMPLE["Shared"]["Commit"]
    pin_uses = sum(1 for line in text.splitlines() if "uses:" in line and pin in line)
    assert pin_uses >= 1
    assert text.count(pin) == pin_uses

    tree.write({name: text.rstrip() + "\nbogus-key: 1\n"})
    done = actionlint(tree, name, *ACTIONLINT_CONFIG)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "unexpected key" in done.stdout + done.stderr

    start = 0
    for _ in range(pin_uses):
        idx = text.find(pin, start)
        assert idx != -1
        planted = text[:idx] + "@main" + text[idx + len(pin) :]
        tree.write({name: planted})
        done = zizmor(tree)
        assert done.returncode != 0, done.stdout + done.stderr
        assert "unpinned-uses" in done.stdout + done.stderr
        start = idx + len(pin)


def test_good_template_passes(tree):
    done = check(tree)
    assert done.returncode == 0, done.stderr
    assert "1 caller template(s)" in done.stdout


def test_planted_templates_differ_from_the_good_one():
    planted = [
        case.values[0] for case in (*PLANTED, *PLANTED_RESULT, *PLANTED_CALLED, *PLANTED_PUBLIC)
    ]
    assert len({GOOD, REUSABLE, *planted}) == len(planted) + 2


PLANTED = [
    pytest.param(
        GOOD.replace("@<% .Shared.Commit %>", "@<% .Shared.Version %>"),
        "not named by the commit field alone",
        id="named-by-version",
    ),
    pytest.param(
        GOOD.replace("@<% .Shared.Commit %>", "@main"),
        "not named by the commit field alone",
        id="named-by-branch",
    ),
    pytest.param(
        GOOD.replace("<% .Shared.Repository %>", "plurano/horistes"),
        "calls plurano/horistes, not the shared repository's field",
        id="repository-written-out",
    ),
    pytest.param(
        GOOD.replace(" # <% .Shared.Version %>", ""),
        "version field is not written",
        id="no-version-comment",
    ),
    pytest.param(
        GOOD.replace("      path: docs\n", "      path: docs\n      branch: main\n"),
        "passes `branch`, which .github/workflows/licence.yml does not declare",
        id="input-not-declared",
    ),
    pytest.param(
        GOOD.replace(f"{CALLED}@", ".github/workflows/absent.yml@"),
        "absent.yml is no reusable workflow of this repository",
        id="called-file-absent",
    ),
    pytest.param(
        GOOD.replace("contents: read", "contents: write"),
        f"the job grants `contents: write`, which {CALLED} does not ask for",
        id="write-scope",
    ),
    pytest.param(
        GOOD.replace("      contents: read\n", "      contents: read\n      actions: read\n"),
        f"the job grants `actions: read`, which {CALLED} does not ask for",
        id="scope-not-asked-for",
    ),
    pytest.param(
        GOOD.replace("    permissions:\n      contents: read\n", "    permissions: {}\n"),
        f"the job does not grant `contents: read`, which {CALLED} asks for",
        id="scope-not-granted",
    ),
    pytest.param(
        GOOD.replace("    permissions:\n      contents: read\n", ""),
        f"the job does not grant `contents: read`, which {CALLED} asks for",
        id="grant-left-to-the-empty-workflow-level",
    ),
    pytest.param(
        GOOD.replace("\npermissions: {}\n", "\n").replace(
            "    permissions:\n      contents: read\n", ""
        ),
        "the job's permissions name no scopes: <unset>",
        id="no-permissions",
    ),
    pytest.param(
        GOOD.replace("    permissions:\n      contents: read\n", "    permissions: read-all\n"),
        "the job's permissions name no scopes: read-all",
        id="permissions-by-word",
    ),
    pytest.param(
        GOOD.replace("    with:\n", "    secrets: inherit\n    with:\n"),
        f"the job passes secrets as `inherit`; it names each one {CALLED} declares",
        id="secrets-inherit",
    ),
    pytest.param(
        GOOD.replace("    with:\n", "    secrets:\n      key: ${{ secrets.KEY }}\n    with:\n"),
        f"the job passes the secret `key`, which {CALLED} does not declare",
        id="secret-not-declared",
    ),
    pytest.param(
        GOOD.replace("    with:\n", "    secrets:\n      token: ${{ github.token }}\n    with:\n"),
        "the job passes the secret `token` as something other than one secret",
        id="secret-not-a-secret",
    ),
    pytest.param(
        GOOD.replace("    with:\n", "    secrets:\n      token: planted-value\n    with:\n"),
        "the job passes the secret `token` as something other than one secret",
        id="secret-written-out",
    ),
    pytest.param(
        GOOD.replace(
            "    with:\n",
            "    secrets:\n      token: ${{ secrets.A }}${{ secrets.B }}\n    with:\n",
        ),
        "something other than one secret of the repository",
        id="two-secrets-in-one",
    ),
    pytest.param(
        GOOD.replace(USES, "    runs-on: ubuntu-26.04\n    steps:\n      - run: reuse lint\n"),
        "steps of its own",
        id="own-steps",
    ),
    pytest.param(
        GOOD + f"  second:\n{USES}",
        "exactly one job",
        id="two-jobs",
    ),
    pytest.param(GOOD + "  stray: {}\n", "job `stray` is not classified", id="stray-job"),
    pytest.param(
        GOOD + "  required-checks: null\n",
        "job `required-checks` is not classified",
        id="malformed-tail",
    ),
    pytest.param(
        GOOD.replace("on:\n  pull_request:\n", "on: <% hostedGateOn %>\n"),
        "neither a field nor a note",
        id="engine-function",
    ),
    pytest.param(
        GOOD.replace("<% .Shared.Version %>", "<% .Shared.Tag %>"),
        "holds no field .Shared.Tag",
        id="undeclared-field",
    ),
    pytest.param(
        GOOD.replace("name: Licence check\n", "name: [Licence check\n"),
        "is no YAML",
        id="no-yaml",
    ),
    pytest.param(
        GOOD.replace(f" ({ISSUE})", ""),
        f"note does not name {ISSUE}",
        id="note-without-the-open-issue",
    ),
    pytest.param(
        GOOD.replace(
            "# SPDX-<%/* */%>FileCopyrightText: <% .Licence.CopyrightText %>\n"
            "# SPDX-<%/* */%>License-Identifier: <% .Licence.Identifier %>\n",
            "",
        ),
        "the rendered caller does not start with the two SPDX header lines",
        id="no-spdx-header",
    ),
    pytest.param(
        GOOD.replace("# SPDX-<%/* */%>License-Identifier: <% .Licence.Identifier %>\n", ""),
        "the rendered caller does not start with the two SPDX header lines",
        id="spdx-missing-identifier",
    ),
    pytest.param(
        GOOD.replace("    permissions:\n", "    if: always()\n    permissions:\n"),
        f"the call job has `if: always()`, not `{render.DRAFT_IF}`",
        id="call-job-with-other-if",
    ),
]


@pytest.mark.parametrize(("template", "message"), PLANTED)
def test_planted_template_fails(tree, template, message):
    done = check(tree, template)
    assert done.returncode == 1, done.stdout
    assert message in done.stderr
    assert f"FAIL: {TEMPLATE}:" in done.stderr


RESULT_JOB = GOOD[GOOD.index("\n  result:\n") :]
STEP_IF = "if: needs.licence.result != 'success'"
ECHO = 'echo "The licence check did not pass."'
DRAFT_STEP = f"""\
      - name: Report the draft
        if: needs.licence.result == 'skipped'
        shell: bash
        run: |
          {DRAFT_ERROR}
          exit 1
"""
DRAFT_CALL_IF = """\
    if: >-
      github.event_name != 'pull_request'
      || github.event.pull_request.draft == false
"""
DRAFT_TYPES = "    types: [opened, synchronize, reopened, ready_for_review, converted_to_draft]\n"
DRAFT_GOOD = (
    GOOD.replace("  pull_request:\n", f"  pull_request:\n{DRAFT_TYPES}")
    .replace("    permissions:\n", f"{DRAFT_CALL_IF}    permissions:\n")
    .replace("    steps:\n", f"    steps:\n{DRAFT_STEP}")
)
TWO_STEPS_GOOD = DRAFT_GOOD
PLANTED_RESULT = [
    pytest.param(
        GOOD.replace(RESULT_JOB, "\n"),
        "the caller runs on pull requests and no job `result` reports `Licence`",
        id="result-missing",
    ),
    pytest.param(
        GOOD.replace("    if: always()\n", "    if: success()\n"),
        "job `result` has `if: success()`, not `always()`",
        id="result-without-always",
    ),
    pytest.param(
        GOOD.replace("    if: always()\n", ""),
        "job `result` has keys other than",
        id="result-without-condition",
    ),
    pytest.param(
        GOOD.replace("    needs: licence\n", "    needs: [licence, other]\n"),
        "job `result` has `needs: ['licence', 'other']`, not `licence`",
        id="result-needs-more",
    ),
    pytest.param(
        GOOD.replace("    name: Licence\n    needs:", "    name: Licence result\n    needs:"),
        "job `result` has `name: Licence result`, not `Licence`",
        id="result-under-another-name",
    ),
    pytest.param(
        GOOD.replace(
            "    permissions: {}\n    steps:", "    permissions:\n      contents: write\n    steps:"
        ),
        "job `result` has `permissions: {'contents': 'write'}`, not `{}`",
        id="result-with-scopes",
    ),
    pytest.param(
        GOOD.replace(
            "    timeout-minutes: 5\n", "    timeout-minutes: 5\n    continue-on-error: true\n"
        ),
        "job `result` has keys other than",
        id="result-may-fail",
    ),
    pytest.param(
        GOOD.replace("timeout-minutes: 5", "timeout-minutes: 60"),
        "job `result` has no timeout of 1 to 10 minutes",
        id="result-timeout-too-long",
    ),
    pytest.param(
        GOOD.replace("timeout-minutes: 5", "timeout-minutes: 0"),
        "job `result` has no timeout of 1 to 10 minutes",
        id="result-timeout-zero",
    ),
    pytest.param(
        GOOD + "      - name: Second\n        run: exit 0\n",
        "the draft report step of job `result` does not run on `needs.licence.result == 'skipped'`",
        id="result-second-step",
    ),
    pytest.param(
        TWO_STEPS_GOOD.replace(
            "if: needs.licence.result == 'skipped'", "if: needs.licence.result == 'failure'"
        ),
        "the draft report step of job `result` does not run on `needs.licence.result == 'skipped'`",
        id="draft-report-passes-a-cancelled-call",
    ),
    pytest.param(
        TWO_STEPS_GOOD.replace(
            DRAFT_ERROR,
            "curl -fsS https://example.org",
        ),
        "the draft report step of job `result` does more than print a line and `exit 1`",
        id="draft-report-step-runs-a-command",
    ),
    pytest.param(
        TWO_STEPS_GOOD + "      - name: Third\n        run: exit 0\n",
        "a caller holds one step, or two when the first reports a draft",
        id="result-three-steps",
    ),
    pytest.param(
        GOOD.replace(STEP_IF, "if: needs.licence.result == 'failure'"),
        "the step of job `result` does not run on `needs.licence.result != 'success'`",
        id="result-passes-a-cancelled-call",
    ),
    pytest.param(
        GOOD.replace(STEP_IF + "\n", STEP_IF + "\n        continue-on-error: true\n"),
        "the step of job `result` has keys other than",
        id="result-step-may-fail",
    ),
    pytest.param(
        GOOD.replace("shell: bash", "shell: pwsh"),
        "the step of job `result` does not run in bash",
        id="result-step-in-another-shell",
    ),
    pytest.param(
        GOOD.replace("exit 1", "exit 0"),
        "the step of job `result` does more than print a line and `exit 1`",
        id="result-step-passes",
    ),
    pytest.param(
        GOOD.replace(ECHO, "curl -fsS https://example.org"),
        "the step of job `result` does more than print a line and `exit 1`",
        id="result-step-runs-a-command",
    ),
    pytest.param(
        GOOD.replace(ECHO, 'echo "$(id)"'),
        "the step of job `result` does more than print a line and `exit 1`",
        id="result-step-expands",
    ),
]


@pytest.mark.parametrize(("template", "message"), PLANTED_RESULT)
def test_planted_result_job_fails(tree, template, message):
    done = check(tree, template)
    assert done.returncode == 1, done.stdout
    assert message in done.stderr


def test_draft_handling_caller_passes(tree):
    """A draft-handling caller with call if, draft step and types passes."""
    assert check(tree, DRAFT_GOOD).returncode == 0


def test_draft_step_without_call_if_fails(tree):
    """A draft-handling caller whose call job lacks the draft condition fails."""
    without_call_if = DRAFT_GOOD.replace(DRAFT_CALL_IF, "")
    done = check(tree, without_call_if)
    assert done.returncode == 1, done.stdout
    assert f"the call job has no `if: {render.DRAFT_IF}`" in done.stderr


def test_call_if_without_draft_step_fails(tree):
    """A draft-handling caller whose result job lacks the draft report step fails."""
    without_draft_step = DRAFT_GOOD.replace(DRAFT_STEP, "")
    done = check(tree, without_draft_step)
    assert done.returncode == 1, done.stdout
    assert "job `result` has no draft report step" in done.stderr


def test_draft_handling_without_converted_to_draft_fails(tree):
    """A draft-handling caller whose pull_request trigger misses converted_to_draft fails."""
    without_converted = DRAFT_GOOD.replace(", converted_to_draft", "")
    done = check(tree, without_converted)
    assert done.returncode == 1, done.stdout
    assert "on.pull_request.types does not contain `converted_to_draft`" in done.stderr


def test_draft_handling_without_ready_for_review_fails(tree):
    """A draft-handling caller whose pull_request trigger misses ready_for_review fails."""
    without_ready = DRAFT_GOOD.replace(", ready_for_review", "")
    done = check(tree, without_ready)
    assert done.returncode == 1, done.stdout
    assert "on.pull_request.types does not contain `ready_for_review`" in done.stderr


def test_draft_report_step_with_only_exit_fails(tree):
    """A draft report step with only exit 1 fails for lack of an error annotation."""
    only_exit = DRAFT_GOOD.replace(f"          {DRAFT_ERROR}\n", "")
    done = check(tree, only_exit)
    assert done.returncode == 1, done.stdout
    assert "the draft report step of job `result` prints no `::error` annotation" in done.stderr


def test_draft_report_step_without_error_annotation_fails(tree):
    """A draft report step whose echo prints no error annotation fails."""
    plain_echo = DRAFT_GOOD.replace(DRAFT_ERROR, 'echo "The pull request is a draft."')
    done = check(tree, plain_echo)
    assert done.returncode == 1, done.stdout
    assert "the draft report step of job `result` prints no `::error` annotation" in done.stderr


def test_caller_that_gates_no_pull_request_needs_no_result_job(tree):
    pushed = GOOD.replace(RESULT_JOB, "\n").replace("on:\n  pull_request:\n", "on:\n  push:\n")
    assert check(tree, pushed).returncode == 0
    for event in ("pull_request_target", "merge_group"):
        gated = pushed.replace("on:\n  push:\n", f"on:\n  {event}:\n")
        done = check(tree, gated)
        assert done.returncode == 1, done.stdout
        assert "no job `result` reports `Licence`" in done.stderr


DEPTH = """\
      depth:
        description: Depth of the search.
        type: number
        required: true
    secrets:"""
PLANTED_CALLED = [
    pytest.param(
        REUSABLE.replace("  workflow_call:\n", "  workflow_dispatch:\n"),
        "licence.yml is no reusable workflow of this repository",
        id="called-file-not-reusable",
    ),
    pytest.param(
        REUSABLE.replace(
            "        default: false\n    secrets:", f"        default: false\n{DEPTH}"
        ),
        "does not pass `depth`, which .github/workflows/licence.yml requires",
        id="required-input-not-passed",
    ),
    pytest.param(
        REUSABLE.replace("      path:\n", "      folder:\n"),
        "passes `path`, which .github/workflows/licence.yml does not declare",
        id="input-renamed-in-the-called-workflow",
    ),
    pytest.param(
        REUSABLE.replace("  contents: read\njobs:", "  contents: read\n  id-token: write\njobs:"),
        f"the job does not grant `id-token: write`, which {CALLED} asks for",
        id="called-workflow-asks-for-more",
    ),
    pytest.param(
        REUSABLE.replace(
            "    timeout-minutes: 5\n", "    timeout-minutes: 5\n    permissions: {}\n"
        ),
        f"the job grants `contents: read`, which {CALLED} does not ask for",
        id="called-job-asks-for-less-than-its-workflow",
    ),
    pytest.param(
        REUSABLE.replace(
            "        required: false\n    outputs:", "        required: true\n    outputs:"
        ),
        f"the job does not pass the secret `token`, which {CALLED} requires",
        id="required-secret-not-passed",
    ),
    pytest.param(
        REUSABLE.replace("permissions:\n  contents: read\njobs:", "jobs:"),
        f"a job of {CALLED} names no scopes, so the grant cannot be compared",
        id="called-workflow-without-scopes",
    ),
]


PASSES_TOKEN = GOOD.replace(
    "    with:\n", "    secrets:\n      token: ${{ secrets.LICENCE_TOKEN }}\n    with:\n"
)


def test_secret_the_called_workflow_declares_is_passed_by_name(tree):
    done = check(tree, PASSES_TOKEN)
    assert done.returncode == 0, done.stderr


def test_secret_renamed_in_the_called_workflow_fails(tree):
    called = REUSABLE.replace("    secrets:\n      token:\n", "    secrets:\n      key:\n")
    assert called != REUSABLE
    done = check(tree, PASSES_TOKEN, called=called)
    assert done.returncode == 1, done.stdout
    assert f"the job passes the secret `token`, which {CALLED} does not declare" in done.stderr


def test_secret_written_out_is_not_printed(tree):
    # Built at run time so the secret scan of the gate does not take the test
    # for a leak; the shape is that of a forge token.
    planted = "ghp_" + "Zq7" * 12
    text = GOOD.replace("    with:\n", f"    secrets:\n      token: {planted}\n    with:\n")
    done = check(tree, text)
    assert done.returncode == 1, done.stdout
    assert planted not in done.stdout + done.stderr
    assert "the job passes the secret `token` as something other than one secret" in done.stderr


@pytest.mark.parametrize(("called", "message"), PLANTED_CALLED)
def test_template_fails_on_a_changed_called_workflow(tree, called, message):
    done = check(tree, called=called)
    assert done.returncode == 1, done.stdout
    assert message in done.stderr


def other_job(name, level):
    head = f"  {name}:\n    name: {name}\n    runs-on: ubuntu-24.04\n    permissions:\n"
    return head + f"      contents: read\n      checks: {level}\n    steps:\n      - run: exit 0\n"


def test_grant_is_the_highest_level_over_the_called_jobs(tree):
    called = REUSABLE + other_job("report", "write") + other_job("last", "read")
    done = check(tree, called=called)
    assert done.returncode == 1, done.stdout
    assert f"the job does not grant `checks: write`, which {CALLED} asks for" in done.stderr
    lower = GOOD.replace("      contents: read\n", "      contents: read\n      checks: read\n")
    assert check(tree, lower, called=called).returncode == 1
    template = GOOD.replace("      contents: read\n", "      contents: read\n      checks: write\n")
    assert check(tree, template, called=called).returncode == 0


MARKED = f"""\
forge = ["github.com"]

[actions]
"actions/checkout" = []

[files."{CALLED}"."rekor.sigstore.dev"]
reason = "public transparency log"
input = "publish"
public_only = true
"""
PASSED = "      path: docs\n"
REFUSED = "it switches on a host for public repositories only and is passed as"
PLANTED_PUBLIC = [
    pytest.param(GOOD.replace(PASSED, PASSED + "      publish: true\n"), "true", id="true"),
    pytest.param(GOOD.replace(PASSED, PASSED + '      publish: "true"\n'), "true", id="text"),
    pytest.param(
        GOOD.replace(PASSED, PASSED + "      publish: ${{ true }}\n"),
        "${{ true }}",
        id="expression-that-is-always-true",
    ),
    pytest.param(
        GOOD.replace(PASSED, PASSED + "      publish: ${{ !github.event.repository.private }}\n"),
        "${{ !github.event.repository.private }}",
        id="expression-that-is-on-where-the-event-names-no-repository",
    ),
    pytest.param(
        GOOD.replace(PASSED, PASSED + f"      publish: {render.PUBLIC.replace('==', '!=')}\n"),
        "${{ github.event.repository.visibility != 'public' }}",
        id="expression-turned-round",
    ),
]


@pytest.mark.parametrize(("template", "written"), PLANTED_PUBLIC)
def test_switch_for_public_repositories_is_not_passed_as_anything_else(tree, template, written):
    done = check(tree, template, hosts=MARKED)
    assert done.returncode == 1, done.stdout
    assert f"the job passes `publish` as `{written}`; {REFUSED}" in done.stderr


@pytest.mark.parametrize(
    "line",
    ["", "      publish: false\n", f"      publish: {render.PUBLIC}\n"],
    ids=["not-passed", "false", "visibility"],
)
def test_switch_for_public_repositories_is_passed_off_or_by_visibility(tree, line):
    done = check(tree, GOOD.replace(PASSED, PASSED + line), hosts=MARKED)
    assert done.returncode == 0, done.stderr


def test_switch_without_the_public_mark_takes_a_plain_true(tree):
    template = GOOD.replace(PASSED, PASSED + "      publish: true\n")
    done = check(tree, template, hosts=MARKED.replace("public_only = true\n", ""))
    assert done.returncode == 0, done.stderr
    assert check(tree, template).returncode == 0


def test_real_scorecard_caller_in_a_private_repository_cannot_pass_true(tree):
    """The ruled plant: a caller switches the outside hosts on without asking the visibility."""
    called = ".github/workflows/scorecard.yml"
    source = (ROOT / REAL_SCORECARD).read_text(encoding="utf-8")
    assert f"outside_hosts: {render.PUBLIC}\n" in source
    files = {name: (ROOT / name).read_text(encoding="utf-8") for name in (called, "hosts.toml")}
    tree.write({**files, "exceptions.yaml": EXCEPTIONS, "templates/callers/s.yml.tmpl": source})
    done = tree.tool("render.py", "check")
    assert done.returncode == 0, done.stderr
    planted = source.replace(f"outside_hosts: {render.PUBLIC}\n", "outside_hosts: true\n")
    tree.write({"templates/callers/s.yml.tmpl": planted})
    done = tree.tool("render.py", "check")
    assert done.returncode == 1, done.stdout
    assert f"the job passes `outside_hosts` as `true`; {REFUSED}" in done.stderr


def test_note_need_not_name_an_issue_that_is_not_open(tree):
    bare = GOOD.replace(f" ({ISSUE})", "")
    assert check(tree, bare, exceptions="").returncode == 0
    other = EXCEPTIONS.replace("required-check-is-reported", "another-rule")
    assert check(tree, bare, exceptions=other).returncode == 0


def test_every_template_is_checked(tree):
    tree.write(
        {"templates/callers/second.yml.tmpl": GOOD.replace("contents: read", "contents: write")}
    )
    done = check(tree)
    assert done.returncode == 1
    assert "FAIL: templates/callers/second.yml.tmpl: " in done.stderr
    assert "licence.yml.tmpl" not in done.stderr


def test_no_template_is_an_error(tree):
    done = tree.write({CALLED: REUSABLE}).tool("render.py", "check")
    assert done.returncode == 3
    assert "no template under templates/callers" in done.stderr


def test_unreadable_called_workflow_is_a_failure(tree):
    done = check(tree, called="---\non: [\n")
    assert done.returncode == 1
    assert f"FAIL: {tree.root / CALLED}" in done.stderr


def test_refused_template_is_reported_with_its_line(tree):
    done = check(tree, GOOD.replace("on:\n  pull_request:\n", "on: <% hostedGateOn %>\n"))
    assert done.returncode == 1
    assert done.stderr.startswith(f"FAIL: {TEMPLATE}:8: `<% hostedGateOn %>`")


CONTEXT_FILE = f"""\
RunnerTag = "ubuntu-26.04"

[Shared]
Repository = "owner/shared"
Commit = "{COMMIT}"
Version = "v1.2.3"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"

[RequiredChecks]
Required = '''["Licence", "Secret scan", "Sign-off", "Workflow check", "Developer's certificate"]'''
NotOwed = "[]"
Apps = "{{}}"
"""


def run_render(tree, context, template=REAL):
    tree.write({"context.toml": context})
    arguments = ["--template", str(ROOT / template), "--context", str(tree.root / "context.toml")]
    return tree.tool("render.py", "render", *arguments)


def test_render_command_prints_the_caller(tree):
    done = run_render(tree, CONTEXT_FILE)
    assert done.returncode == 0, done.stderr
    assert done.stdout == RENDERED


@pytest.mark.parametrize("codepoint", [0x80, 0x85, 0x2028, 0x1F600])
def test_render_command_preserves_unicode_branch_in_workflow(tree, codepoint):
    context = f'DefaultBranch = "release\\U{codepoint:08X}+stable"\n' + CONTEXT_FILE
    done = run_render(tree, context)
    assert done.returncode == 0, done.stderr
    doc = ciwf.loads(done.stdout, REAL)
    assert ciwf.triggers(doc)["push"]["branches"] == [f"release{chr(codepoint)}" + r"\+stable"]
    name = CALLER_TEMPLATES[REAL]
    tree.write({name: done.stdout})
    lint = actionlint(tree, name, *ACTIONLINT_CONFIG)
    assert lint.returncode == 0, lint.stdout + lint.stderr


def test_render_command_fails_on_a_context_without_a_field(tree):
    done = run_render(tree, CONTEXT_FILE.replace('Version = "v1.2.3"\n', ""))
    assert done.returncode == 3
    assert "holds no field .Shared.Version" in done.stderr
    assert done.stdout == ""


def test_render_command_fails_on_an_unreadable_context(tree):
    done = run_render(tree, "RunnerTag = \n")
    assert done.returncode == 3
    assert done.stdout == ""


def test_render_command_needs_template_and_context(tree):
    done = tree.tool("render.py", "render")
    assert done.returncode == 3
    assert "needs --template and --context" in done.stderr
