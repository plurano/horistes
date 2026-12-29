# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Caller templates: render one, and check that each renders into a caller of a workflow kept here.

    render.py render --template FILE --context FILE [--root DIR]
    render.py check [--root DIR]

A template under templates/callers is written for the engine: Go text/template
with the delimiters `<%` and `%>`. Until the engine renders templates kept
outside it, this tool reads the part of that syntax a thin caller needs:

    <% .Shared.Commit %>      a field of the context, by its dotted name
    <%/* text */%>            a maintainer note, which renders as nothing
    <%- ... -%>               the trim markers, which remove the white space
                              before or after the action

Anything else between the delimiters (a function, a pipeline, a condition) is
refused, and so is a field the context does not hold. The context of `render`
is a TOML file; `check` renders every template with the sample context below.
The four `.RequiredChecks` values are JSON text inserted into single-quoted
YAML, so the render context doubles apostrophes on output. If `PullRequestOnly`
is omitted, it includes `Sign-off` when `Required` names that check.

`check` then reads the result as a workflow: its one calling job must call a
workflow file of this repository by a full commit id, pass only inputs that
workflow declares, and grant the scopes that workflow's jobs ask for, no more
and no fewer. An input that switches on a host hosts.toml marks `public_only` is
passed as the repository's visibility (PUBLIC below) or as false. A caller that
runs on pull requests also holds the job `result`, in exactly the shape that
reports the calling job's own name and fails unless the call passed; the forge
reports a called workflow's checks only as "<calling job> / <called job>". Such a
caller may add one job `required-checks` after `result` that calls
`.github/workflows/required-checks.yml` with the tail grant and inputs from
`.RequiredChecks`. While exceptions.yaml holds an entry on the required check's
name, the note of every template must name that entry's issue.

Exit codes: 0 pass, 1 a template fails the check, 3 input error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ciwf
import exceptions
import hosts
import required_checks

TEMPLATES = "templates/callers"
SUFFIX = ".tmpl"
LEFT, RIGHT = "<%", "%>"
SPACE = " \t\r\n"
ENGINE_ISSUE = "tekmora/praetor#1211"
REQUIRED_CHECK = "required-check-is-reported"
FIELD = re.compile(r"\.[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
CALL = re.compile(
    r"(?P<repository>[\w.-]+/[\w.-]+)/(?P<path>\.github/workflows/[\w.-]+)@(?P<ref>.+)"
)
LEVELS = {"none": 0, "read": 1, "write": 2}
# True in a public repository and false in any other, and false too where the
# event names no repository: the switch fails towards off.
PUBLIC = "${{ github.event.repository.visibility == 'public' }}"
CREDENTIAL_REF = re.compile(r"\$\{\{ secrets\.[A-Z][A-Z0-9_]* \}\}")
# The one job beside the call, read by an allow-list: the forge never reports a
# called workflow's checks under the calling job's own name, so this job does.
RESULT = "result"
TAIL = "required-checks"
RESULT_KEYS = ("if", "name", "needs", "permissions", "runs-on", "steps", "timeout-minutes")
TAIL_KEYS = ("concurrency", "if", "name", "needs", "permissions", "uses", "with")
TAIL_NAME = "Required checks"
TAIL_IF = (
    "always() && (github.event_name != 'pull_request' || "
    "(github.event.pull_request.draft == false && "
    "github.event.pull_request.head.repo.full_name == github.repository))"
)
TAIL_GROUP = (
    "required-checks-${{ github.workflow }}-${{ github.event.pull_request.head.sha || github.sha }}"
)
TAIL_WORKFLOW = ".github/workflows/required-checks.yml"
TAIL_WITH = (
    "runner",
    "required",
    "pull-request-only",
    "not-owed",
    "apps",
)
REQUIRED_CHECK_FIELDS = frozenset(
    {
        ".RequiredChecks.Required",
        ".RequiredChecks.PullRequestOnly",
        ".RequiredChecks.NotOwed",
        ".RequiredChecks.Apps",
    }
)
WS_FOLD = re.compile(r"\s+")
STEP_KEYS = ("if", "name", "run", "shell")
ECHO = re.compile(r'echo "[^"$`\\]*"')
DRAFT_ECHO = re.compile(r'echo "::error title=[^"$`\\]+?::[^"$`\\]+"')
GATING = {"pull_request", "pull_request_target", "merge_group"}
LONGEST_MINUTES = 10
DRAFT_IF = "github.event_name != 'pull_request' || github.event.pull_request.draft == false"
DEFAULT_BRANCH = "main"
SAMPLE = {
    "DefaultBranch": DEFAULT_BRANCH,
    "RunnerTag": "ubuntu-26.04",
    "Shared": {
        "Repository": "owner/shared",
        "Commit": "0123456789abcdef0123456789abcdef01234567",
        "Version": "v1.2.3",
    },
    "Licence": {
        "CopyrightText": "2026 Owner <owner@example.org>",
        "Identifier": "EUPL-1.2",
    },
    "RequiredChecks": {
        "Required": json.dumps(
            ["Licence", "Secret scan", "Sign-off", "Workflow check", "Developer's certificate"]
        ),
        "NotOwed": "[]",
        "Apps": "{}",
    },
}
HEADER = (
    f"# SPDX-FileCopyrightText: {SAMPLE['Licence']['CopyrightText']}\n"
    "# SPDX-"
    f"License-Identifier: {SAMPLE['Licence']['Identifier']}\n"
)


def _default_pull_request_only(fields: dict, where: str) -> str:
    """Default Sign-off to proposals because its caller has no push trigger."""
    required = fields.get("Required")
    if not isinstance(required, str):
        raise ciwf.ReadError(f"{where}: .RequiredChecks.Required must be a JSON list")
    try:
        names = required_checks._load_json(".RequiredChecks.Required", required)
    except required_checks.InputError as err:
        raise ciwf.ReadError(f"{where}: {err}") from err
    if not isinstance(names, list):
        raise ciwf.ReadError(f"{where}: .RequiredChecks.Required must be a JSON list")
    return '["Sign-off"]' if "Sign-off" in names else "[]"


def _default_branch_pattern(context: dict, where: str) -> str:
    """Encode the consumer's literal Git branch as one Actions filter in a YAML flow list."""
    branch = context.get("DefaultBranch", DEFAULT_BRANCH)
    if not isinstance(branch, str) or not branch or "\x00" in branch or branch.startswith("-"):
        raise ciwf.ReadError(f"{where}: DefaultBranch must be a Git branch name")
    try:
        checked = subprocess.run(
            ["git", "check-ref-format", f"refs/heads/{branch}"],
            capture_output=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ciwf.ReadError(f"{where}: cannot validate DefaultBranch with git: {err}") from err
    if checked.returncode:
        raise ciwf.ReadError(f"{where}: DefaultBranch is not a valid Git branch name")
    # Git forbids the other Actions filter metacharacters in a ref.
    pattern = branch.replace("!", r"\!").replace("+", r"\+")
    return yaml.safe_dump(pattern, default_style='"', allow_unicode=False).rstrip("\n")


def _value(name: str, context: dict, where: str) -> str:
    """The text of one field of the context, as the engine prints it."""
    if name == ".DefaultBranchPattern":
        return _default_branch_pattern(context, where)
    node: object = context
    for part in name[1:].split("."):
        if not isinstance(node, dict):
            raise ciwf.ReadError(f"{where}: the context holds no field {name}")
        if part not in node:
            if part == "PullRequestOnly" and name == ".RequiredChecks.PullRequestOnly":
                return _default_pull_request_only(node, where)
            raise ciwf.ReadError(f"{where}: the context holds no field {name}")
        node = node[part]
    if isinstance(node, bool):
        return "true" if node else "false"
    if isinstance(node, (str, int)):
        return str(node)
    raise ciwf.ReadError(f"{where}: field {name} is no text, number or truth value")


def _note(text: str, inner: int, where: str) -> tuple[int, bool]:
    """End of the note that opens at `inner`, and whether it trims what follows."""
    close = text.find("*/", inner)
    if close < 0:
        raise ciwf.ReadError(f"{where}: a note is opened and not closed")
    after = close + 2
    trim = text[after : after + 1] in tuple(SPACE) and text.startswith("-" + RIGHT, after + 1)
    after += 2 if trim else 0
    if not text.startswith(RIGHT, after):
        raise ciwf.ReadError(f"{where}: a note does not end at the closing delimiter")
    return after + len(RIGHT), trim


def _action(text: str, start: int, context: dict, where: str) -> tuple[str, int, bool, bool]:
    """What the action at `start` renders as, where it ends, and its two trim markers."""
    inner = start + len(LEFT)
    trim_before = text[inner : inner + 1] == "-" and text[inner + 1 : inner + 2] in tuple(SPACE)
    inner += 2 if trim_before else 0
    if text.startswith("/*", inner):
        end, trim_after = _note(text, inner, where)
        return "", end, trim_before, trim_after
    end = text.find(RIGHT, inner)
    if end < 0:
        raise ciwf.ReadError(f"{where}: an action is opened and not closed")
    body = text[inner:end]
    trim_after = body.endswith("-") and body[-2:-1] in tuple(SPACE)
    body = (body[:-1] if trim_after else body).strip(SPACE)
    if not FIELD.fullmatch(body):
        raise ciwf.ReadError(
            f"{where}: `{LEFT} {body} {RIGHT}` is neither a field nor a note; this tool renders "
            f"nothing else, the engine will ({ENGINE_ISSUE})"
        )
    value = _value(body, context, where)
    if body in REQUIRED_CHECK_FIELDS:
        value = value.replace("'", "''")
    return value, end + len(RIGHT), trim_before, trim_after


def render(text: str, context: dict, name: str) -> str:
    """The template's text with every action replaced; a ReadError names what stops it."""
    if not text:
        raise ciwf.ReadError(f"{name}: the template is empty")
    parts: list[str] = []
    position, strip = 0, False
    for _ in range(text.count(LEFT) + 1):
        start = text.find(LEFT, position)
        literal = text[position:] if start < 0 else text[position:start]
        where = f"{name}:{text.count(chr(10), 0, position) + 1}"
        if RIGHT in literal:
            raise ciwf.ReadError(f"{where}: a closing delimiter is left without its opening one")
        literal = literal.lstrip(SPACE) if strip else literal
        if start < 0:
            parts.append(literal)
            break
        where = f"{name}:{text.count(chr(10), 0, start) + 1}"
        value, position, trim_before, strip = _action(text, start, context, where)
        parts.append(literal.rstrip(SPACE) if trim_before else literal)
        parts.append(value)
    return "".join(parts)


def _called(root: Path, path: str) -> dict | None:
    """The called workflow; None when it is no reusable workflow kept here."""
    if not (root / path).is_file():
        return None
    doc = ciwf.load(root / path)
    return doc if "workflow_call" in ciwf.triggers(doc) else None


def _public_inputs(root: Path, path: str) -> set[str]:
    """Inputs of the called workflow that switch on a host for public repositories only."""
    if not (root / hosts.DECLARATION).is_file():
        return set()
    return hosts.public_inputs(hosts.declaration(root), path)


def _with_problems(job: dict, called: dict, path: str, public: set[str]) -> list[str]:
    """What is wrong with the inputs a caller's job passes."""
    inputs = ciwf.triggers(called)["workflow_call"].get("inputs") or {}
    passed = job.get("with") or {}
    problems = [
        f"the job passes `{key}`, which {path} does not declare"
        for key in sorted(set(passed) - set(inputs), key=str)
    ]
    for key, spec in sorted(inputs.items()):
        if (spec or {}).get("required") and key not in passed:
            problems.append(f"the job does not pass `{key}`, which {path} requires")
    for key in sorted(public & set(passed)):
        if passed[key] is not False and passed[key] != PUBLIC:
            written = "true" if passed[key] is True else passed[key]
            problems.append(
                f"the job passes `{key}` as `{written}`; it switches on a host for public "
                f"repositories only and is passed as `{PUBLIC}` or as false"
            )
    return problems


def _asked(doc: dict) -> dict[str, str] | None:
    """Each scope with the highest level a job of the workflow asks for; None without scopes."""
    asked: dict[str, str] = {}
    for job in (doc.get("jobs") or {}).values():
        block = job.get("permissions", doc.get("permissions")) if isinstance(job, dict) else None
        if not isinstance(block, dict):
            return None
        for scope, level in block.items():
            if LEVELS.get(str(level), 0) > LEVELS.get(asked.get(str(scope), "none"), 0):
                asked[str(scope)] = str(level)
    return asked


def _grant_problems(job: dict, doc: dict, called: dict, path: str) -> list[str]:
    """Where the scopes a caller's job grants differ from what the called workflow asks for.

    A scope that is asked for and not granted stops the run before it starts;
    a scope that is granted and not asked for is access nothing needs.
    """
    granted = job.get("permissions", doc.get("permissions"))
    if not isinstance(granted, dict):
        return [
            f"the job's permissions name no scopes: {'<unset>' if granted is None else granted}"
        ]
    asked = _asked(called)
    if asked is None:
        return [f"a job of {path} names no scopes, so the grant cannot be compared"]
    problems = []
    for scope in sorted({*map(str, granted), *asked}):
        have, want = str(granted.get(scope, "none")), asked.get(scope, "none")
        if LEVELS.get(have, 0) > LEVELS.get(want, 0):
            problems.append(f"the job grants `{scope}: {have}`, which {path} does not ask for")
        if LEVELS.get(have, 0) < LEVELS.get(want, 0):
            problems.append(f"the job does not grant `{scope}: {want}`, which {path} asks for")
    return problems


def _credential_name_problems(job: dict, called: dict, path: str) -> list[str]:
    """What is wrong with the secrets a caller's job passes.

    A caller passes by name exactly the secrets the called workflow declares,
    each as one secret of the calling repository. `inherit` would hand over
    every secret the caller holds, so it is refused.
    """
    passed = job.get(ciwf.CREDENTIAL_NAMES_KEY, {})
    if not isinstance(passed, dict):
        return [f"the job passes secrets as `{passed}`; it names each one {path} declares"]
    declared = ciwf.triggers(called)["workflow_call"].get(ciwf.CREDENTIAL_NAMES_KEY) or {}
    problems = [
        f"the job passes the secret `{key}`, which {path} does not declare"
        for key in sorted(set(passed) - set(declared))
    ]
    for key, spec in sorted(declared.items()):
        if (spec or {}).get("required") and key not in passed:
            problems.append(f"the job does not pass the secret `{key}`, which {path} requires")
    # The value is never printed: a value written out in the file may be the
    # secret itself, and this line lands in a public run log.
    problems += [
        f"the job passes the secret `{key}` as something other than one secret "
        "of the repository (value not printed)"
        for key, value in sorted(passed.items())
        if not CREDENTIAL_REF.fullmatch(str(value))
    ]
    return problems


def _is_draft_handling(job: dict, doc: dict) -> bool:
    """Whether the caller handles drafts: call job has `if` or job `result` has two steps."""
    result = doc.get("jobs", {}).get(RESULT) if isinstance(doc, dict) else None
    steps = result.get("steps") if isinstance(result, dict) else None
    return "if" in job or (isinstance(steps, list) and len(steps) == 2)


def _trigger_problems(doc: dict) -> list[str]:
    """What is missing from the triggers of a draft-handling caller."""
    triggers = ciwf.triggers(doc)
    if "pull_request" not in triggers:
        return []
    settings = triggers["pull_request"]
    types = settings.get("types") if isinstance(settings, dict) else None
    types_list = types if isinstance(types, list) else []
    problems = []
    if "ready_for_review" not in types_list:
        problems.append("on.pull_request.types does not contain `ready_for_review`")
    if "converted_to_draft" not in types_list:
        problems.append("on.pull_request.types does not contain `converted_to_draft`")
    return problems


def _job_problems(job: dict, doc: dict, root: Path) -> list[str]:
    """What is wrong with the one job of a rendered caller."""
    call = CALL.fullmatch(str(job.get("uses", "")))
    if call is None:
        return ["the job does not call a workflow of a repository by path and reference"]
    problems = []
    if call["repository"] != SAMPLE["Shared"]["Repository"]:
        problems.append(f"the job calls {call['repository']}, not the shared repository's field")
    if call["ref"] != SAMPLE["Shared"]["Commit"]:
        problems.append("the called workflow is not named by the commit field alone")
    if _is_draft_handling(job, doc):
        if "if" not in job:
            problems.append(f"the call job has no `if: {DRAFT_IF}`")
        elif job["if"] != DRAFT_IF:
            problems.append(f"the call job has `if: {job['if']}`, not `{DRAFT_IF}`")
    path = call["path"]
    called = _called(root, path)
    if called is None:
        return [*problems, f"{path} is no reusable workflow of this repository"]
    problems += _with_problems(job, called, path, _public_inputs(root, path))
    problems += _grant_problems(job, doc, called, path)
    problems += _credential_name_problems(job, called, path)
    return problems


def _draft_step_problems(step: object, key: str) -> list[str]:
    """What keeps the draft report step of job `result` from reporting a skipped draft."""
    if not isinstance(step, dict) or sorted(step) != sorted(STEP_KEYS):
        return [
            f"the draft report step of job `{RESULT}` has keys other than {', '.join(STEP_KEYS)}"
        ]
    problems = []
    if step["if"] != f"needs.{key}.result == 'skipped'":
        problems.append(
            f"the draft report step of job `{RESULT}` does not run on "
            f"`needs.{key}.result == 'skipped'`"
        )
    if step["shell"] != "bash":
        problems.append(f"the draft report step of job `{RESULT}` does not run in bash")
    lines = str(step["run"]).strip().split("\n")
    run_lines = lines[:-1]
    if not run_lines or not DRAFT_ECHO.fullmatch(run_lines[0]):
        problems.append(f"the draft report step of job `{RESULT}` prints no `::error` annotation")
    if lines[-1] != "exit 1" or not all(ECHO.fullmatch(line) for line in run_lines):
        problems.append(
            f"the draft report step of job `{RESULT}` does more than print a line and `exit 1`"
        )
    return problems


def _step_problems(step: object, key: str) -> list[str]:
    """What keeps the one step of job `result` from failing exactly when the call did not pass."""
    if not isinstance(step, dict) or sorted(step) != sorted(STEP_KEYS):
        return [f"the step of job `{RESULT}` has keys other than {', '.join(STEP_KEYS)}"]
    problems = []
    if step["if"] != f"needs.{key}.result != 'success'":
        problems.append(
            f"the step of job `{RESULT}` does not run on `needs.{key}.result != 'success'`"
        )
    if step["shell"] != "bash":
        problems.append(f"the step of job `{RESULT}` does not run in bash")
    lines = str(step["run"]).strip().split("\n")
    if lines[-1] != "exit 1" or not all(ECHO.fullmatch(line) for line in lines[:-1]):
        problems.append(f"the step of job `{RESULT}` does more than print a line and `exit 1`")
    return problems


def _result_problems(jobs: dict, key: str, doc: dict) -> list[str]:
    """What is wrong with the job that reports the calling job's own name."""
    name = jobs[key].get("name", key)
    result = jobs.get(RESULT)
    if result is None:
        if not GATING & set(ciwf.triggers(doc)):
            return []
        return [
            (
                f"the caller runs on pull requests and no job `{RESULT}` reports `{name}`; the "
                f"forge reports the calling job only as `{name} / <called job>`"
            )
        ]
    if not isinstance(result, dict) or sorted(result) != sorted(RESULT_KEYS):
        return [f"job `{RESULT}` has keys other than {', '.join(RESULT_KEYS)}"]
    wanted = {"name": name, "needs": key, "if": "always()", "permissions": {}}
    problems = [
        f"job `{RESULT}` has `{field}: {result[field]}`, not `{value}`"
        for field, value in wanted.items()
        if result[field] != value
    ]
    minutes = result["timeout-minutes"]
    if type(minutes) is not int or not 1 <= minutes <= LONGEST_MINUTES:
        problems.append(f"job `{RESULT}` has no timeout of 1 to {LONGEST_MINUTES} minutes")
    steps = result["steps"]
    if not isinstance(steps, list) or len(steps) not in (1, 2):
        count = len(steps) if isinstance(steps, list) else "not a list of"
        return [
            *problems,
            (
                f"job `{RESULT}` has {count} steps; "
                "a caller holds one step, or two when the first reports a draft"
            ),
        ]
    draft_handling = _is_draft_handling(jobs[key], doc)
    if draft_handling:
        problems += _trigger_problems(doc)
    if len(steps) == 2:
        return problems + _draft_step_problems(steps[0], key) + _step_problems(steps[1], key)
    if draft_handling:
        problems.append(f"job `{RESULT}` has no draft report step")
    return problems + _step_problems(steps[0], key)


def _fold_ws(text: str) -> str:
    """Collapse YAML folded condition text for comparison."""
    return WS_FOLD.sub(" ", str(text).strip())


def _tail_concurrency_problems(concurrency: object) -> list[str]:
    """Check that the tail queues by caller and head without cancelling a run."""
    if not isinstance(concurrency, dict):
        return [f"job `{TAIL}` has no concurrency block"]
    problems: list[str] = []
    if concurrency.get("group") != TAIL_GROUP:
        problems.append(f"job `{TAIL}` concurrency group must key caller and head commit")
    if concurrency.get("cancel-in-progress") is not False:
        problems.append(f"job `{TAIL}` must set `cancel-in-progress: false`")
    return problems


def _tail_workflow_problems(tail: dict, doc: dict, root: Path, *, check_inputs: bool) -> list[str]:
    """Check the tail's reusable workflow reference, grants and input values."""
    problems: list[str] = []
    call = CALL.fullmatch(str(tail.get("uses", "")))
    if call is None:
        problems.append(f"job `{TAIL}` does not call a workflow by path and reference")
    elif call["path"] != TAIL_WORKFLOW:
        problems.append(f"job `{TAIL}` must call {TAIL_WORKFLOW}")
    elif call["repository"] != SAMPLE["Shared"]["Repository"]:
        problems.append(f"job `{TAIL}` calls {call['repository']}, not the shared repository")
    elif call["ref"] != SAMPLE["Shared"]["Commit"]:
        problems.append("job `required-checks` is not named by the commit field alone")
    called = _called(root, TAIL_WORKFLOW) if call else None
    if called is None:
        problems.append(f"{TAIL_WORKFLOW} is no reusable workflow of this repository")
    else:
        problems += _grant_problems(tail, doc, called, TAIL_WORKFLOW)
        if check_inputs:
            problems += _with_problems(
                tail, called, TAIL_WORKFLOW, _public_inputs(root, TAIL_WORKFLOW)
            )
    return problems


def _tail_non_string_message(key: str) -> str:
    kind = "value" if key == "runner" else "policy value"
    return f"job {TAIL} passes `{key}` as a non-string {kind}"


def _tail_policy_problems(passed: dict) -> list[str]:
    policy_fields = TAIL_WITH[1:]
    problems = [
        _tail_non_string_message(key)
        for key in TAIL_WITH
        if key in passed and not isinstance(passed[key], str)
    ]
    runner = passed.get("runner")
    if isinstance(runner, str) and not runner.strip():
        problems.append(f"job {TAIL} passes an empty `runner` value")
    if any(key not in passed or not isinstance(passed[key], str) for key in policy_fields):
        return problems
    try:
        required_checks.parse_policy(
            required_json=passed["required"],
            pull_request_only_json=passed["pull-request-only"],
            not_owed_json=passed["not-owed"],
            apps_json=passed["apps"],
        )
    except required_checks.InputError as err:
        problems.append(f"job {TAIL} passes a policy the judge refuses: {err}")
    return problems


def _tail_input_problems(passed: dict) -> list[str]:
    problems = [f"job `{TAIL}` does not pass `{key}`" for key in TAIL_WITH if key not in passed]
    extra = sorted(set(passed) - set(TAIL_WITH), key=str)
    problems += [f"job `{TAIL}` passes `{key}`, which the tail does not declare" for key in extra]
    problems += _tail_policy_problems(passed)
    return problems


def _tail_problems(tail: dict, doc: dict, root: Path) -> list[str]:
    """What keeps the required-checks tail job from matching the contract."""
    if set(tail) != set(TAIL_KEYS):
        return [f"job `{TAIL}` has keys other than {', '.join(TAIL_KEYS)}"]
    problems: list[str] = []
    if tail.get("name") != TAIL_NAME:
        problems.append(f"job `{TAIL}` has `name: {tail.get('name')}`, not `{TAIL_NAME}`")
    if tail.get("needs") != RESULT:
        problems.append(f"job `{TAIL}` has `needs: {tail.get('needs')}`, not `{RESULT}`")
    folded = _fold_ws(str(tail.get("if", "")))
    if folded != _fold_ws(TAIL_IF):
        problems.append(f"job `{TAIL}` has an `if` that does not match the tail contract")
    problems += _tail_concurrency_problems(tail.get("concurrency"))
    passed = tail.get("with")
    mapping = isinstance(passed, dict)
    problems += _tail_workflow_problems(tail, doc, root, check_inputs=mapping)
    if not mapping:
        problems.append(f"job {TAIL} passes a with that is not a mapping")
    else:
        problems += _tail_input_problems(passed)
    return problems


def _caller_tail_problems(tail: dict | None, jobs: dict, doc: dict, root: Path) -> list[str]:
    """Problems of the required-checks tail job, when the caller holds one."""
    if tail is None:
        return []
    triggers = ciwf.triggers(doc)
    if "pull_request" not in triggers and "pull_request_target" not in triggers:
        return ["a required-checks tail on a caller without pull_request"]
    if RESULT not in jobs:
        return [f"job `{TAIL}` needs `{RESULT}`, which is missing"]
    return _tail_problems(tail, doc, root)


def _classify_caller_jobs(jobs: dict) -> tuple[str, dict | None] | str:
    """Find the gate key and optional tail, or return the first job shape problem."""
    for key, job in jobs.items():
        if key != RESULT and isinstance(job, dict) and "steps" in job and "uses" not in job:
            return f"job `{key}` has steps of its own; a caller only calls"
    raw_tail = jobs.get(TAIL)
    tail = (
        raw_tail
        if isinstance(raw_tail, dict) and raw_tail.get("needs") == RESULT and "uses" in raw_tail
        else None
    )
    extra_tails = [
        key
        for key, job in jobs.items()
        if key != TAIL and isinstance(job, dict) and job.get("needs") == RESULT and "uses" in job
    ]
    gate_keys = [
        key
        for key, job in jobs.items()
        if isinstance(job, dict)
        and "uses" in job
        and "steps" not in job
        and not (key == TAIL and tail is not None)
    ]
    if len(gate_keys) != 1:
        return f"the result is no workflow with exactly one job besides `{RESULT}`"
    if extra_tails:
        return "the caller holds more than one required-checks tail"
    if isinstance(raw_tail, dict) and raw_tail.get("needs") == RESULT and tail is None:
        return f"job `{TAIL}` is not a reusable workflow call"
    return gate_keys[0], tail


def caller_problems(text: str, root: Path) -> list[str]:
    """What keeps a rendered text from being a thin caller of a workflow kept in `root`."""
    try:
        doc = yaml.load(text, Loader=ciwf.StrictLoader)
    except yaml.YAMLError as err:
        return [f"the result is no YAML: {err}"]
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return ["the result names no jobs"]
    classification = _classify_caller_jobs(jobs)
    if isinstance(classification, str):
        return [classification]
    gate_key, tail = classification
    classified = {gate_key, RESULT} if tail is None else {gate_key, RESULT, TAIL}
    problems = [f"job `{key}` is not classified" for key in jobs if key not in classified]
    problems += _job_problems(jobs[gate_key], doc, root)
    problems += _caller_tail_problems(tail, jobs, doc, root)
    problems += _result_problems(jobs, gate_key, doc)
    if not text.startswith(HEADER):
        problems.append("the rendered caller does not start with the two SPDX header lines")
    if f"@{SAMPLE['Shared']['Commit']} # {SAMPLE['Shared']['Version']}\n" not in text:
        problems.append("the version field is not written as a comment behind the commit")
    return problems


def _unnamed(source: str, root: Path) -> list[str]:
    """Open issues on the required check's name that a template's note does not name."""
    return [
        f"the note does not name {issue}, the open exception on the required check's name"
        for issue in exceptions.issues(root, REQUIRED_CHECK)
        if issue not in source
    ]


def check(root: Path) -> int:
    """Check that each caller template renders into a valid caller of a workflow kept here."""
    folder = root / TEMPLATES
    names = sorted(path for path in folder.glob(f"*{SUFFIX}")) if folder.is_dir() else []
    if not names:
        ciwf.complain(f"ERROR: no template under {TEMPLATES}")
        return 3
    failed = False
    for path in names:
        name = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            problems = _unnamed(source, root)
            problems += caller_problems(render(source, SAMPLE, name), root)
            lines = [f"{name}: {problem}" for problem in problems]
        except (OSError, UnicodeDecodeError) as err:
            ciwf.complain(f"ERROR: {name}: {err}")
            return 3
        except ciwf.ReadError as err:
            lines = [str(err)]
        for line in lines:
            ciwf.complain(f"FAIL: {line}")
        failed = failed or bool(lines)
    if failed:
        return 1
    ciwf.say(
        f"PASS: {len(names)} caller template(s), each renders into a caller of a workflow here"
    )
    return 0


def _render(template: Path, context: Path) -> int:
    """Render a caller template using values from a context file."""
    try:
        values = tomllib.loads(context.read_text(encoding="utf-8"))
        text = render(template.read_text(encoding="utf-8"), values, str(template))
    except (OSError, ValueError, ciwf.ReadError) as err:
        ciwf.complain(f"ERROR: {err}")
        return 3
    sys.stdout.write(text)
    return 0


def main() -> int:
    """Parse arguments and execute render or check commands."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("render", "check"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--template", type=Path)
    parser.add_argument("--context", type=Path)
    args = parser.parse_args()
    if args.command == "check":
        return check(args.root)
    if args.template is None or args.context is None:
        ciwf.complain("ERROR: render needs --template and --context")
        return 3
    return _render(args.template, args.context)


if __name__ == "__main__":
    sys.exit(main())
