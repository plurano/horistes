# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for GitHub release download fallbacks in workflows."""

from __future__ import annotations

import hashlib
import io
import itertools
import os
import re
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import ROOT, STUB_GH_TOKEN

VERIFIED_DOWNLOAD_SH = ROOT / "actions/verified-download/verified-download.sh"

PLANTED_ORIGIN_MAIN_STEP = """\
archive="$RUNNER_TEMP/actionlint.tar.gz"
curl --fail --silent --show-error --location --max-time 120 --retry 2 \\
  --output "$archive" \\
  "https://github.com/rhysd/actionlint/releases/download/${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION#v}_linux_amd64.tar.gz"
echo "${ACTIONLINT_SHA256}  ${archive}" | sha256sum --check --strict
tar -xzf "$archive" -C "$RUNNER_TEMP/bin" actionlint
"""

CURL_STUB_SCRIPT = """#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_path = os.environ.get("STUB_CURL_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(" ".join(args) + "\\n")

url = next((a for a in args if a.startswith("http")), "")
out_path = None
for i in range(min(len(args), 50)):
    if args[i] == "--output" and i + 1 < len(args):
        out_path = args[i + 1]
        break

mode = os.environ.get("STUB_MODE", "healthy")
fix_path = os.environ.get("STUB_FIXTURE")

if "releases/download/" in url:
    if mode in ("outage", "wrong_bytes", "missing_asset"):
        sys.stderr.write("curl: (22) The requested URL returned error: 504\\n")
        sys.exit(22)
    if out_path and fix_path:
        Path(out_path).write_bytes(Path(fix_path).read_bytes())
    sys.exit(0)

sys.stderr.write(f"curl stub: unexpected url {url}\\n")
sys.exit(1)
"""

GH_STUB_SCRIPT = """#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_path = os.environ.get("STUB_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(" ".join(args) + "\\n")

token = os.environ.get("GH_TOKEN")
if not token:
    sys.stderr.write("gh stub: GH_TOKEN unset or empty\\n")
    sys.exit(1)

if (
    len(args) != 9
    or args[0] != "release"
    or args[1] != "download"
    or args[2].startswith("-")
    or args[3] != "--repo"
    or not args[4].startswith("github.com/")
    or args[5] != "--pattern"
    or not args[6]
    or args[7] != "--output"
    or args[8] != "-"
):
    sys.stderr.write(f"gh stub: args differ from required shape: {args}\\n")
    sys.exit(1)

mode = os.environ.get("STUB_MODE", "healthy")
fix_path = os.environ.get("STUB_FIXTURE")

if mode in ("outage", "healthy"):
    if fix_path:
        sys.stdout.buffer.write(Path(fix_path).read_bytes())
    sys.exit(0)

if mode == "wrong_bytes":
    sys.stdout.buffer.write(b"corrupted bytes payload\\n")
    sys.exit(0)

if mode == "missing_asset":
    sys.stderr.write("no assets match the file pattern\\n")
    sys.exit(1)

sys.stderr.write(f"gh stub: unknown mode {mode}\\n")
sys.exit(1)
"""


def step_env(step: dict[str, Any]) -> dict[str, Any]:
    """Return the environment of a step; an empty `env:` key reads as none set."""
    return step.get("env") or {}


def resolve_env(value: Any, above: dict[str, Any]) -> Any:
    """Put the inherited values into the expressions of a step value; other text stays."""
    if not isinstance(value, str):
        return value

    def known(match: re.Match[str]) -> str:
        return str(above.get(match["name"], match[0]))

    # `env.NAME` or `env['NAME']`, with or without spaces in the brackets. A text in single
    # quotes is a literal and stays as it is.
    name = r"\benv(?:\.|\[\s*')(?P<name>\w+)(?:'\s*\])?"
    whole = re.sub(rf"\$\{{\{{\s*{name}\s*\}}\}}", known, value)
    inner = rf"{name}|'[^']*'"
    return re.sub(r"\$\{\{.*?\}\}", lambda m: re.sub(inner, known, m[0]), whole)


def with_inherited_env(
    step: dict[str, Any], wf_env: dict[str, Any], job_env: dict[str, Any]
) -> dict[str, Any]:
    """Return the step with the inherited values it names, and the token gh reads by itself.

    The nearest level wins, as on the runner. A value the step never names is left out, so one
    address at the top of a workflow does not turn every step below it into a download.
    """
    own = step_env(step)
    text = "\n".join(map(str, [step.get("run", ""), *own.values()]))
    named = {"GH_TOKEN", *re.findall(r"\w+", text)}
    above = {**wf_env, **job_env}
    inherited = {k: v for k, v in above.items() if k in named}
    return {**step, "env": {**inherited, **{k: resolve_env(v, above) for k, v in own.items()}}}


def find_all_workflow_steps() -> list[tuple[Path, str, dict[str, Any], dict[str, str]]]:
    """Find all workflow steps across .github/workflows/*.yml."""
    results = []
    workflows_dir = ROOT / ".github/workflows"
    workflow_files = sorted(workflows_dir.glob("*.yml"))
    for file_idx in range(min(len(workflow_files), 100)):
        path = workflow_files[file_idx]
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        wf_env = data.get("env") or {}
        jobs = data.get("jobs", {})
        for _, job in list(jobs.items())[:100]:
            if not isinstance(job, dict):
                continue
            for step in job.get("steps", [])[:100]:
                if isinstance(step, dict):
                    full = with_inherited_env(step, wf_env, job.get("env") or {})
                    results.append((path, step.get("name", "step"), full, wf_env))
    return results


def library_functions(source: str) -> list[str]:
    """Name every function the download library defines."""
    header = r"^[ \t]*(?:function[ \t]+([A-Za-z_][\w-]*)|([A-Za-z_][\w-]*)\s*\(\))"
    return [a or b for a, b in re.findall(header, source, re.MULTILINE)]


# A step can build the address from a variable, so the library and its functions count too.
DOWNLOAD_MARKS = (
    "verified-download.sh",
    *library_functions(VERIFIED_DOWNLOAD_SH.read_text(encoding="utf-8")),
)
# The value every download step hands to gh.
JOB_VALUE = "${{ github.token }}"
# A value that is not the job token.
OTHER_VALUE = "${{ secrets.OTHER }}"
# The command `gh` itself, or a variable that may hold it.
GH_COMMAND = re.compile(r"(?:\bgh|\$\w+|\$\{\{.*?\}\}|\$\{[^}\n]*\})[\"']?[ \t]+")
# One shell word: quoted text, expressions and plain characters that touch each other. A quote
# without a partner is left out; one after a backslash is a plain character.
SHELL_WORD = re.compile(
    r"""(?:"(?:[^"\\\n]|\\.)*"|'[^'\n]*'|\$\{\{.*?\}\}|\$\{[^}\n]*\}|\$\([^)\n]*\)|\\.|[^\s"'\\])+"""
)
# No real call has this many words before `download`; the limit keeps a long line cheap to read.
WORD_LIMIT = 400
# The tail of an address whose head comes from a variable, as in "${base}download/v1/a". A slash
# before `download/` does not count, because "$RUNNER_TEMP/download/" is a local folder.
VARIABLE_DOWNLOAD = re.compile(r"\$(?:\w+|\{[^}\n]*\}\}?)\"?download/")


def is_subcommand(word: str, name: str) -> bool:
    """Tell whether a shell word is the subcommand; quotes around the whole of it do not matter."""
    return re.match(rf"([\"']?){name}\1(?![\w-])", word) is not None


def words_name_a_download(words: Iterable[str]) -> bool:
    """Tell whether the words after `gh` are `release download`, with options before either one.

    An option may take the next word as its value or stand alone, so both readings are followed.
    """
    wanted = ("release", "download")
    # Each reading: how many subcommands were found, and whether the next word can be a value.
    readings = {(0, False)}
    for word in itertools.islice(words, WORD_LIMIT):
        option = word.lstrip("\"'").startswith("-")
        takes_value = option and "=" not in word
        passed = {(found, takes_value) for found, value in readings if option or value}
        named = {found + 1 for found, _ in readings if is_subcommand(word, wanted[found])}
        if len(wanted) in named:
            return True
        readings = passed | {(found, False) for found in named}
        if not readings:
            return False
    return False


def calls_gh_download(run: str) -> bool:
    """Tell whether a line of the script calls `gh release download`."""
    return any(
        words_name_a_download(m[0] for m in SHELL_WORD.finditer(line, command.end()))
        for line in run.splitlines()
        for command in GH_COMMAND.finditer(line)
    )


def is_release_download(step: dict[str, Any]) -> bool:
    """Tell whether the run script of a step, or its environment, names a release download."""
    if "run" not in step:
        return False
    run = step["run"].replace("\\\n", " ")
    text = "\n".join([run, *map(str, step_env(step).values())])
    return (
        any(mark in text for mark in DOWNLOAD_MARKS)
        # The two halves of an address may stand apart, joined by a variable.
        or ("releases" in text and "download/" in text)
        or calls_gh_download(run)
        or VARIABLE_DOWNLOAD.search(text) is not None
    )


def find_release_download_steps() -> list[tuple[Path, str, dict[str, Any], dict[str, str]]]:
    """Find all workflow steps whose run script downloads a release asset."""
    return [s for s in find_all_workflow_steps() if is_release_download(s[2])]


def steps_without_job_token(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the release download steps that do not hand the job token to gh."""
    downloads = [step for step in steps if is_release_download(step)]
    return [s for s in downloads if step_env(s).get("GH_TOKEN") != JOB_VALUE]


def make_fixture(tool_name: str, dest: Path) -> str:
    """Write the tool's release asset fixture and return its SHA-256 digest."""
    data = b"fixture binary content\n"
    if tool_name != "osv-scanner":
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo(name=tool_name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        data = buf.getvalue()
    dest.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def step_tool_info(name: str, wf_env: dict[str, str]) -> tuple[str, str, str, str, str]:
    """Resolve (tool_name, asset_name, sha256_env_var, repo, tag) for a step."""
    if "actionlint" in name.lower():
        try:
            tag = str(wf_env["ACTIONLINT_VERSION"])
        except KeyError:
            pytest.fail("Workflow env missing ACTIONLINT_VERSION")
        ver = tag.lstrip("v")
        return (
            "actionlint",
            f"actionlint_{ver}_linux_amd64.tar.gz",
            "ACTIONLINT_SHA256",
            "rhysd/actionlint",
            tag,
        )
    if name == "Install the pinned OSV scanner":
        return (
            "osv-scanner",
            "osv-scanner_linux_amd64",
            "OSV_SCANNER_SHA256",
            "google/osv-scanner",
            str(wf_env["OSV_SCANNER_VERSION"]),
        )
    raise ValueError(f"Unknown tool in step: {name}")


def installed_tool_path(tmp_path: Path, tool_name: str) -> Path:
    """Locate the standalone scanner or an installer that extracts into bin."""
    install_dir = tmp_path if tool_name == "osv-scanner" else tmp_path / "bin"
    return install_dir / tool_name


def setup_tmp_dirs(tmp_path: Path, custom_vd_sh: bytes | None = None) -> Path:
    """Create stub bin, bin dir and populate actions directories with verified-download.sh."""
    stub_bin = tmp_path / "stub_bin"
    stub_bin.mkdir(parents=True, exist_ok=True)
    (stub_bin / "curl").write_text(CURL_STUB_SCRIPT, encoding="utf-8")
    (stub_bin / "curl").chmod(0o755)
    (stub_bin / "gh").write_text(GH_STUB_SCRIPT, encoding="utf-8")
    (stub_bin / "gh").chmod(0o755)
    (tmp_path / "bin").mkdir(parents=True, exist_ok=True)

    vd_bytes = custom_vd_sh if custom_vd_sh is not None else VERIFIED_DOWNLOAD_SH.read_bytes()
    for sub in ("actions", "workflow-check-source/actions", "osv-scan-source/actions"):
        target_dir = tmp_path / sub / "verified-download"
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "verified-download.sh").write_bytes(vd_bytes)
    return stub_bin


def run_step_script(
    run_script: str,
    tmp_path: Path,
    mode: str,
    tool_name: str,
    sha_var: str,
    wf_env: dict[str, str],
    custom_vd_sh: bytes | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """Execute run_script using bash with stubs configured for mode in a laid-out tmp dir."""
    if shutil.which("bash") is None:
        pytest.skip("bash executable not found")

    stub_bin = setup_tmp_dirs(tmp_path, custom_vd_sh)
    fix_path = tmp_path / "fixture"
    fix_sha = make_fixture(tool_name, fix_path)
    curl_log = tmp_path / "curl.log"
    gh_log = tmp_path / "gh.log"

    env = dict(os.environ)
    for k, v in wf_env.items():
        env[k] = str(v)
    env.update(
        {
            "PATH": f"{stub_bin}:{env.get('PATH', '')}",
            "RUNNER_TEMP": str(tmp_path),
            "GH_TOKEN": STUB_GH_TOKEN,
            "STUB_MODE": mode,
            "STUB_FIXTURE": str(fix_path),
            "STUB_LOG": str(gh_log),
            "STUB_CURL_LOG": str(curl_log),
            "LC_ALL": "C",
            sha_var: fix_sha,
        }
    )

    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run_script],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc, curl_log, gh_log


def test_static_release_download_steps_source_and_call_fetch_verified() -> None:
    """Every step with releases/download/ sources verified-download.sh and calls fetch_verified."""
    steps = find_release_download_steps()
    assert len(steps) == 3, f"Expected exactly 3 release download run steps, found {len(steps)}"
    step_keys = {(s[0].name, s[1]) for s in steps}
    assert ("ci.yml", "Install the pinned actionlint") in step_keys
    assert ("workflow-check.yml", "Install the pinned actionlint") in step_keys
    assert ("osv-scan.yml", "Install the pinned OSV scanner") in step_keys

    for path, name, step, _ in steps:
        run = step.get("run", "")
        assert "verified-download.sh" in run, (
            f"{path.name}: {name} does not reference verified-download.sh"
        )
        assert ". " in run, f"{path.name}: {name} does not source script with '. '"
        assert "fetch_verified" in run, f"{path.name}: {name} does not call fetch_verified"


def test_static_release_download_steps_pass_the_job_token_to_gh() -> None:
    """The gh fallback reads GH_TOKEN; a runner without a gh login cannot fall back otherwise."""
    assert steps_without_job_token([entry[2] for entry in find_all_workflow_steps()]) == []


@pytest.mark.parametrize(
    "run",
    [
        pytest.param('fetch_verified "$URL" "$SHA" 1 2 out', id="address from a variable"),
        pytest.param(". actions/verified-download/verified-download.sh", id="library only"),
        pytest.param("curl https://github.com/o/r/releases/download/v1/a", id="literal address"),
        pytest.param("curl https://github.com/o/r/releases/latest/download/a", id="latest address"),
        pytest.param("gh release download v1 --repo o/r", id="gh itself"),
        pytest.param('fetch_release_fallback "$URL" "$SHA" out', id="fallback called directly"),
        pytest.param("gh release \\\n  download v1", id="gh over two lines"),
        pytest.param("gh release  download v1", id="gh with two spaces"),
        pytest.param("gh release --repo o/r download v1", id="gh with an option between"),
        pytest.param("gh -R o/r release download v1", id="gh with an option first"),
        pytest.param('"$GH" release download v1', id="gh from a variable"),
        pytest.param("${GH:-gh} release download v1", id="gh from a variable with a default"),
        pytest.param(
            'gh -R "${{ github.repository }}" release download v1', id="quoted option value first"
        ),
        pytest.param(
            "gh release -R ${{ github.repository }} download v1", id="expression as option value"
        ),
        pytest.param("gh -R download-org/x release download v1", id="option value named download"),
        pytest.param(
            "gh --repo=${{ github.repository }} release download v1", id="expression after equals"
        ),
        pytest.param('gh --repo="${{ x }}" release download v1', id="quoted value after equals"),
        pytest.param(
            "gh --repo=o/r release --limit=-1 download v1", id="plain values after equals"
        ),
        pytest.param(
            'gh release --repo="$OWNER"/"$REPO" download v1', id="value of two quoted parts"
        ),
        pytest.param('gh release --repo="$OWNER/$REPO" download v1', id="value in one quote"),
        pytest.param(
            "gh release --repo=o/${{ env.REPO }} download v1", id="text before an expression"
        ),
        pytest.param(
            "gh -R ${{ env.OWNER }}/${{ env.REPO }} release download v1", id="two expressions"
        ),
        pytest.param("gh -R 'o r'/x release download v1", id="single quotes inside a value"),
        pytest.param('gh -R "a \\" b" release download v1', id="escaped quote in a value"),
        pytest.param(
            'bash -c "gh -R \\"$REPO\\" release download v1"', id="escaped quotes in a command text"
        ),
        pytest.param("gh -R o\\ r release download v1", id="escaped space in a value"),
        pytest.param("gh auth status; gh release download v1", id="second gh on the line"),
        pytest.param("gh -R $(cat repo) release download v1", id="command output as value"),
        pytest.param("gh release -R ${REPO:-o r} download v1", id="default with a space"),
        pytest.param(
            "gh release --repo=${{ format('{0}/r', github.actor) }} download v1",
            id="braces inside an expression",
        ),
        pytest.param('gh "--repo" o/r release download v1', id="quoted option"),
        pytest.param("gh -R release release download v1", id="option value named release"),
        pytest.param("gh --verbose release download v1", id="option without a value"),
        pytest.param("${{ env.GH }} release download v1", id="gh from an expression"),
        pytest.param('out="$(gh release download v1)"', id="gh inside quotes"),
        pytest.param('bash -c "gh release download"', id="closing quote after download"),
        pytest.param("echo it's; gh release download v1", id="quote without a partner"),
        pytest.param('gh release "download" v1', id="quoted download"),
        pytest.param("gh 'release' download v1", id="quoted release"),
        pytest.param("'gh' -R o/r \"release\" 'download' v1", id="every word quoted"),
        pytest.param("curl ${{ env.BASE }}download/v1/a", id="head from an expression"),
        pytest.param('curl "${base}download/v1/a"', id="head of the address from elsewhere"),
        pytest.param(
            'base="https://github.com/o/r/releases"\ncurl "$base/download/v1/a"',
            id="address in two halves",
        ),
    ],
)
def test_a_download_step_needs_the_job_token(run: str) -> None:
    """A download step in any of these forms passes only with the job token."""
    bare = {"run": run}
    other, good = (
        {"run": run, "env": {"GH_TOKEN": f"${{{{ {name} }}}}"}}
        for name in ("secrets.OTHER", "github.token")
    )
    assert steps_without_job_token([bare, other, good]) == [bare, other]


def test_an_address_in_the_step_environment_counts() -> None:
    """The address can sit in env while the script names only the variable."""
    env = {"URL": "https://github.com/o/r/releases/download/v1/a", "TRIES": 3}
    bare = {"run": 'curl -o a "$URL"', "env": env}
    good = {"run": 'curl -o a "$URL"', "env": env | {"GH_TOKEN": JOB_VALUE}}
    assert steps_without_job_token([bare, good]) == [bare]


@pytest.mark.parametrize("level", ["workflow", "job"])
def test_an_inherited_address_counts_for_the_step_that_names_it(level: str) -> None:
    """An address set above the step counts where it is named, there only."""
    address = {"URL": "https://github.com/o/r/releases/download/v1/a"}
    levels = (address, {}) if level == "workflow" else ({}, address)
    direct = {"run": 'curl -o a "$URL"'}
    renamed = {"run": 'curl -o a "$FROM"', "env": {"FROM": "${{ env.URL }}"}}
    other = {"run": "make test"}
    judged = [with_inherited_env(step, *levels) for step in (direct, renamed, other)]
    assert [step["run"] for step in steps_without_job_token(judged)] == [
        direct["run"],
        renamed["run"],
    ]


@pytest.mark.parametrize(
    ("value", "counts"),
    [
        ("${{ env.URL }}", True),
        ("${{env.URL}}", True),
        ("${{ env.URL || 'none' }}", True),
        ("${{ env.OTHER }}", False),
        ("build/local", False),
        ("${{ env['URL'] }}", True),
        ("${{ env['URL'] || 'none' }}", True),
        ("${{ env[ 'URL' ] }}", True),
        ("${{ 'env.URL' }}", False),
        ("${{ env.OTHER || 'env.URL' }}", False),
        ("${{ 'none' && env.URL }}", True),
    ],
)
def test_a_step_value_is_resolved_before_it_replaces_the_inherited_one(
    value: str, counts: bool
) -> None:
    """A step that hands an address on under the same name still downloads; a new value does not."""
    address = {"URL": "https://github.com/o/r/releases/download/v1/a"}
    step = {"run": 'curl -o a "$URL"', "env": {"URL": value, "TRIES": 3}}
    assert is_release_download(with_inherited_env(step, address, {})) is counts


@pytest.mark.parametrize(
    ("value", "above", "accepted"),
    [
        ("${{ env.TOKEN }}", JOB_VALUE, True),
        ("${{env.TOKEN}}", JOB_VALUE, True),
        ("${{ env['TOKEN'] }}", JOB_VALUE, True),
        ("${{ env[ 'TOKEN' ] }}", JOB_VALUE, True),
        ("${{ env['TOKEN'] }}", OTHER_VALUE, False),
        ("${{ env.TOKEN }}", OTHER_VALUE, False),
        ("${{ env.UNSET }}", JOB_VALUE, False),
        ("env.TOKEN", JOB_VALUE, False),
    ],
)
def test_a_token_handed_on_by_the_step_counts(value: str, above: str, accepted: bool) -> None:
    """The step may name the job token through a value from above, in an expression only."""
    step = {"run": "gh release download v1", "env": {"GH_TOKEN": value}}
    judged = with_inherited_env(step, {"TOKEN": above}, {})
    assert (steps_without_job_token([judged]) == []) is accepted


def test_the_nearest_environment_level_wins() -> None:
    """The token may come from above, but a nearer value replaces it, as on the runner."""
    good, bad = {"GH_TOKEN": JOB_VALUE}, {"GH_TOKEN": OTHER_VALUE}
    step = {"run": "gh release download v1"}
    assert steps_without_job_token([with_inherited_env(step, good, {})]) == []
    assert steps_without_job_token([with_inherited_env(step, bad, good)]) == []
    assert len(steps_without_job_token([with_inherited_env(step, good, bad)])) == 1
    assert len(steps_without_job_token([with_inherited_env(step | {"env": bad}, {}, good)])) == 1


def test_the_workflow_reader_hands_inherited_values_to_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader itself merges the levels, so the token check sees an inherited address."""
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    address = "{URL: https://github.com/o/r/releases/download/v1/a}"
    step = "{name: get, run: 'curl \"$URL\"'}"
    (folder / "a.yml").write_text(f"env: {address}\njobs: {{j: {{steps: [{step}]}}}}\n")
    (folder / "b.yml").write_text(f"env:\njobs: {{j: {{env: {address}, steps: [{step}]}}}}\n")
    (folder / "c.yml").write_text("jobs: {j: {env: , steps: [{run: make test}]}}\n")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert [entry[0].name for entry in find_release_download_steps()] == ["a.yml", "b.yml"]


def test_an_empty_step_environment_is_read_as_none_set() -> None:
    """A step whose `env:` key has no value is judged, not a crash."""
    download = {"run": "gh release download v1", "env": None}
    assert steps_without_job_token([download, {"run": "make test", "env": None}]) == [download]


def test_a_step_without_a_download_needs_no_token() -> None:
    """A step that downloads nothing, or runs an action, is left alone."""
    others = [
        {"run": "make test"},
        {"uses": "actions/checkout@v7"},
        {"run": "gh release create v1 out/*"},
        {"run": "gh release view v1\nmake download"},
        {"run": 'gh release create v1 --notes "download the binaries"'},
        {"run": "gh release view v1 > release-download.txt"},
        {"run": "gh release download-count v1"},
        {"run": 'gh release "download-count" v1'},
        {"run": 'gh "release" create v1 "download"'},
        {"run": 'gh release "download docs"'},
        {"run": "gh 'release notes' download"},
        {"run": "gh release --notes=a create download"},
        {"run": "gh release --notes a create download"},
        {"run": "gh release\ndownload v1"},
    ]
    assert steps_without_job_token(others) == []


@pytest.mark.timeout(10, method="signal")
@pytest.mark.parametrize("value", ["${{x}}", "${{ x }}", "${{x}}.zip", '"b c"', "b"])
def test_many_options_keep_the_search_fast(value: str) -> None:
    """A reader that tries every split of the options would not end on sixty of them."""
    options = f"-a {value} --b={value} " * 30
    assert is_release_download({"run": f"gh {options}release {options}download v1"})
    assert not is_release_download({"run": f"gh {options}release {options}view v1"})


def test_the_word_limit_is_the_last_word_read() -> None:
    """`download` counts as word 400 after gh and no longer as word 401."""
    for options, found in ((0, True), (WORD_LIMIT - 2, True), (WORD_LIMIT - 1, False)):
        assert is_release_download({"run": f"gh {'-a ' * options}release download v1"}) is found
        assert is_release_download({"run": f"gh release {'-a ' * options}download v1"}) is found


def test_the_marks_follow_the_functions_of_the_download_library() -> None:
    """A function the library gains is a mark at once; a call or a comment is none."""
    planted = "one() {\n  two\n}\n# three() is gone\nfour_4 () {\n  :\n}\n"
    assert library_functions(planted) == ["one", "four_4"]
    assert library_functions("function my-fn {\n") == ["my-fn"]
    keyword = "function five {\n  :\n}\n  function six() {\n  :\n}\n\tseven()\n{\n  :\n}\n"
    assert library_functions(keyword) == ["five", "six", "seven"]
    assert library_functions("") == []
    assert {"fetch_verified", "fetch_release_fallback"} <= set(DOWNLOAD_MARKS)


def test_static_no_run_holds_curl_and_releases_download() -> None:
    """No workflow step run script holds curl and releases/download/ together."""
    all_steps = find_all_workflow_steps()
    for path, name, step, _ in all_steps:
        run = step.get("run", "")
        assert not ("curl" in run and "releases/download/" in run), (
            f"{path.name}: {name} holds curl and releases/download/ together"
        )


def test_static_installer_action_counts() -> None:
    """Exact count of steps using install-gitleaks, verified-download, or download run script."""
    all_steps = find_all_workflow_steps()
    run_steps = find_release_download_steps()
    gitleaks_uses = [
        s
        for s in all_steps
        if s[2].get("uses", "").split("#", 1)[0].rstrip().endswith("actions/install-gitleaks")
    ]
    verified_download_uses = [
        s
        for s in all_steps
        if s[2].get("uses", "").split("#", 1)[0].rstrip().endswith("actions/verified-download")
    ]

    assert len(run_steps) == 3
    assert {s[0].name for s in run_steps} == {"ci.yml", "osv-scan.yml", "workflow-check.yml"}

    assert len(gitleaks_uses) == 2
    assert {s[0].name for s in gitleaks_uses} == {"ci.yml", "secret-scan.yml"}

    assert len(verified_download_uses) == 0


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
@pytest.mark.parametrize(
    "step_entry", find_release_download_steps(), ids=lambda s: f"{s[0].name}:{s[1]}"
)
def test_behaviour_outage_fallback(tmp_path: Path, step_entry: tuple) -> None:
    """When browser download returns 504 outage, gh fallback succeeds and warning is emitted."""
    _, name, step, wf_env = step_entry
    tool, asset, sha_var, repo, tag = step_tool_info(name, wf_env)
    proc, _, gh_log = run_step_script(step["run"], tmp_path, "outage", tool, sha_var, wf_env)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert installed_tool_path(tmp_path, tool).is_file(), f"{tool} binary was not installed"
    assert "::warning title=Release download fallback::" in proc.stdout
    assert "fetching it with gh release download" in proc.stdout

    assert gh_log.is_file(), "gh log file was not created"
    gh_calls = gh_log.read_text(encoding="utf-8").splitlines()
    assert len(gh_calls) == 1, f"Expected 1 gh call, found {len(gh_calls)}"
    expected_args = [
        "release",
        "download",
        tag,
        "--repo",
        f"github.com/{repo}",
        "--pattern",
        asset,
        "--output",
        "-",
    ]
    assert gh_calls[0].split() == expected_args


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
@pytest.mark.parametrize(
    "step_entry", find_release_download_steps(), ids=lambda s: f"{s[0].name}:{s[1]}"
)
def test_behaviour_healthy_browser_download(tmp_path: Path, step_entry: tuple) -> None:
    """When browser download succeeds, tool installs without warning and without gh call."""
    _, name, step, wf_env = step_entry
    tool, _, sha_var, _, _ = step_tool_info(name, wf_env)
    proc, curl_log, gh_log = run_step_script(
        step["run"], tmp_path, "healthy", tool, sha_var, wf_env
    )
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert installed_tool_path(tmp_path, tool).is_file(), f"{tool} binary was not installed"
    assert "::warning title=Release download fallback::" not in proc.stdout
    assert not gh_log.exists() or len(gh_log.read_text(encoding="utf-8").splitlines()) == 0
    assert curl_log.is_file(), "curl log file was not created"
    curl_calls = curl_log.read_text(encoding="utf-8").splitlines()
    assert len(curl_calls) == 1
    assert "releases/download/" in curl_calls[0]


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
@pytest.mark.parametrize(
    "step_entry", find_release_download_steps(), ids=lambda s: f"{s[0].name}:{s[1]}"
)
def test_behaviour_wrong_bytes(tmp_path: Path, step_entry: tuple) -> None:
    """When fallback delivers corrupt bytes, digest mismatch fails the step."""
    _, name, step, wf_env = step_entry
    tool, _, sha_var, _, _ = step_tool_info(name, wf_env)
    proc, _, _ = run_step_script(step["run"], tmp_path, "wrong_bytes", tool, sha_var, wf_env)
    assert proc.returncode != 0
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert "archive digest mismatch" in combined or "digest mismatch" in combined


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
def test_planted_origin_main_step_fails_on_outage(tmp_path: Path) -> None:
    """Origin/main step without fallback fails when the browser download suffers an outage."""
    wf_env = {"ACTIONLINT_VERSION": "v1.7.7"}
    tool, _, sha_var, _, _ = step_tool_info("Install the pinned actionlint", wf_env)
    proc, _, _ = run_step_script(
        PLANTED_ORIGIN_MAIN_STEP, tmp_path, "outage", tool, sha_var, wf_env
    )
    assert proc.returncode != 0
    assert "The requested URL returned error: 504" in proc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Bash steps run on Linux/macOS only")
def test_planted_verified_download_without_fallback_fails_on_outage(tmp_path: Path) -> None:
    """verified-download.sh with fetch_release_fallback call removed fails on outage."""
    vd_text = VERIFIED_DOWNLOAD_SH.read_text(encoding="utf-8")
    fallback_call = 'fetch_release_fallback "$url" "$max_bytes" "$timeout_seconds" "$output" || '
    assert fallback_call in vd_text, "fetch_release_fallback call pattern not found in script"
    planted_vd = vd_text.replace(fallback_call, "")

    steps = find_release_download_steps()
    assert steps, "No release download steps found"
    _, name, step, wf_env = steps[0]
    tool, _, sha_var, _, _ = step_tool_info(name, wf_env)

    proc, _, _ = run_step_script(
        step["run"],
        tmp_path,
        "outage",
        tool,
        sha_var,
        wf_env,
        custom_vd_sh=planted_vd.encode("utf-8"),
    )
    assert proc.returncode != 0
    assert "The requested URL returned error: 504" in proc.stderr or "504" in proc.stderr
