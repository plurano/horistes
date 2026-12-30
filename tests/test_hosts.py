# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Host scan: an undeclared host, an action outside the list and a stale declaration all fail."""

from __future__ import annotations

from time import perf_counter

import ciwf
import hosts
import pytest
from conftest import ACTION, CHECKOUT, HOSTS, REUSABLE, Tree

WORKFLOW = ".github/workflows/licence.yml"
RUN = '          test -d "$TARGET"\n'
DECLARED = (
    HOSTS
    + f'\n[files."{WORKFLOW}"."rekor.sigstore.dev"]\n'
    + 'reason = "public transparency log"\ninput = "publish"\n'
)


def scan(tree, workflow=REUSABLE, hosts=HOSTS, *args, action=ACTION):
    tree.write({WORKFLOW: workflow, "actions/draft-stop/action.yml": action, "hosts.toml": hosts})
    return tree.tool("hosts.py", "check", *args)


def planted(line):
    assert RUN in REUSABLE
    return REUSABLE.replace(RUN, RUN + f"          {line}\n")


def test_forge_only_tree_passes(tree):
    done = scan(tree)
    assert done.returncode == 0, done.stderr
    assert "2 files, 1 outside actions" in done.stdout


UNDECLARED = [
    (
        "curl -fsSL https://sdk.example.com/tool.tgz -o tool.tgz",
        "host sdk.example.com (URL) is not declared",
    ),
    (
        "curl -fsSL https://user:pw@sdk.example.com:8443/tool.tgz",
        "host sdk.example.com (URL) is not declared",
    ),
    ('curl -fsSL "https://$MIRROR/tool.tgz"', "host <dynamic> (URL) is not declared"),
    ("curl -fsSL https://${{ inputs.path }}/tool.tgz", "host <dynamic> (URL) is not declared"),
    (
        "docker pull registry.example.com/base/image:1",
        "host registry.example.com (registry path) is not declared",
    ),
    ("pip install reuse", "host pypi.org (command `pip install`) is not declared"),
    (
        "go install example.org/x/tool@v1",
        "host proxy.golang.org (command `go install`) is not declared",
    ),
    ("npm ci", "host registry.npmjs.org (command `npm ci`) is not declared"),
    (
        "go -C tools/actionlint build example.org/x/tool",
        "host proxy.golang.org (command `go -C tools/actionlint build`) is not declared",
    ),
    (
        "go -C=tools/actionlint mod verify",
        "host sum.golang.org (command `go -C=tools/actionlint mod verify`) is not declared",
    ),
    (
        "go -C ${{ github.workspace }} build ./...",
        "host proxy.golang.org (command `go -C ${{ github.workspace }} build`) is not declared",
    ),
    (
        "go -C=${{ github.workspace }}/sub test ./...",
        "host sum.golang.org (command `go -C=${{ github.workspace }}/sub test`) is not declared",
    ),
    ("sudo apt-get install -y jq", "host <os-package-archive>"),
]


@pytest.mark.parametrize(
    ("line", "message"),
    UNDECLARED,
    ids=[u[0].split()[0] + str(i) for i, u in enumerate(UNDECLARED)],
)
def test_undeclared_host_fails(tree, line, message):
    done = scan(tree, planted(line))
    assert done.returncode == 1, done.stdout
    assert message in done.stderr


@pytest.mark.parametrize(
    "directory",
    [
        "${{ github.workspace }}",
        "src/${{ matrix.os }}-${{ matrix.arch }}/sub",
        "${{ inputs.base }}${{ inputs.subdir }}",
        '"${{ github.workspace }}/with spaces"',
    ],
)
@pytest.mark.parametrize("separator", [" ", "="])
def test_go_directory_expressions(directory, separator):
    """The directory can mix literal text and workflow expressions."""
    command = f"go -C{separator}{directory} build ./..."
    found, _ = hosts.found_hosts({"run": command}, {})
    assert set(found) == {"proxy.golang.org", "sum.golang.org"}


@pytest.mark.parametrize(
    "line",
    [
        "go -C ${{ github.workspace }} extra build ./...",
        "go -C ${{ github.workspace }} build --offline",
        "${{ inputs.command || 'go -C src build' }}",
    ],
)
def test_go_directory_requires_a_visible_online_command(line):
    """A stray argument, offline flag or command inside an expression implies no hosts."""
    assert hosts.found_hosts({"run": line}, {}) == ({}, [])


def test_long_go_directory_without_a_subcommand():
    """A long directory with no matching command takes less than a second to scan."""
    line = "go -C ${{ github.workspace }}/".ljust(100_000, "a")
    start = perf_counter()
    assert hosts.found_hosts({"run": line}, {}) == ({}, [])
    assert perf_counter() - start < 1


@pytest.mark.parametrize(
    "command",
    [
        "bash tools/install-actionlint.sh",
        'bash -e "./tools/install-actionlint.sh"',
        "bash -- 'workflow-check-source/tools/install-actionlint.sh'",
        ">install.log bash ./tools/install-actionlint.sh",
    ],
)
def test_installer_endpoints_must_be_declared(tree, command):
    line = f"{command} out https://proxy.golang.org https://sum.golang.org"
    done = scan(tree, planted(line))
    assert done.returncode == 1, done.stdout
    for host in ("proxy.golang.org", "sum.golang.org"):
        assert f"host {host} (URL) is not declared" in done.stderr


@pytest.mark.parametrize(
    "command",
    [
        "bash tools/install-actionlint.sh",
        'bash -e "./tools/install-actionlint.sh"',
        "bash -- 'workflow-check-source/tools/install-actionlint.sh'",
        'bash "${INSTALLER:-tools/install-actionlint.sh}"',
        'bash "tools/${INSTALLER:-install-actionlint.sh}"',
        'bash "tools/${INSTALLER-install-actionlint.sh}"',
        'bash "tools/${INSTALLER:=install-actionlint.sh}"',
        'bash "tools/${INSTALLER=install-actionlint.sh}"',
        'bash "tools/${INSTALLER:+install-actionlint.sh}"',
        'bash "tools/${INSTALLER+install-actionlint.sh}"',
        'bash "tools/${1:-install-actionlint.sh}"',
        'bash "tools/${@:-install-actionlint.sh}"',
        'bash "tools/${PATHS[0]:-install-actionlint.sh}"',
        'bash "tools/${!ref-install-actionlint.sh}"',
        'bash "tools/${!ref:-install-actionlint.sh}"',
        'bash "tools/${PATHS[INDEX[0]]-install-actionlint.sh}"',
        'bash "tools/${INSTALLER/#/install-actionlint.sh}"',
        "bash tools/my-install-actionlint.sh",
        "bash `echo tools/install-actionlint.sh`",
        "bash tools/install-actionlint.sh#",
        "bash {tools/install-actionlint.sh,}",
        "bash ${{ inputs.installer || 'tools/install-actionlint.sh' }}",
        "other --offline && bash ./tools/install-actionlint.sh",
        "bash tools/install-\\\nactionlint.sh",
    ],
)
def test_installer_reference_declares_hosts_even_with_variable_inputs(tree, command):
    line = command.replace("\n", "\n          ") + ' out "$PROXY" "$SUMDB_URL"'
    done = scan(tree, planted(line))
    assert done.returncode == 1, done.stdout
    for host in ("proxy.golang.org", "sum.golang.org"):
        assert f"host {host} (installer reference) is not declared" in done.stderr


@pytest.mark.parametrize(
    "name",
    [
        "install-actionlint.sh.bak",
        "install-actionlint.sh~",
        "install-actionlint.sh.orig",
        "install-actionlint.sh+",
        "install-actionlint.sh-old",
        "install-actionlint.shx",
    ],
)
def test_longer_installer_name_has_no_implied_go_hosts(tree, name):
    """A filename that continues after the installer name implies no Go hosts."""
    line = f"bash ./tools/{name} out"
    assert scan(tree, planted(line)).returncode == 0


def test_offline_command_implies_no_registry(tree):
    assert scan(tree, planted("cargo test --locked --offline")).returncode == 0


def test_forge_url_needs_no_declaration(tree):
    assert scan(tree, planted("curl -fsSL https://api.github.com/meta")).returncode == 0


def test_container_image_host_is_found(tree):
    workflow = REUSABLE.replace(
        "    runs-on: ubuntu-24.04\n",
        "    runs-on: ubuntu-24.04\n    container: registry.internal:5000/fixture/image:1\n",
    )
    done = scan(tree, workflow)
    assert done.returncode == 1
    # No URL and no known top-level domain: only the image reading can find this host.
    assert "host registry.internal (container image) is not declared" in done.stderr


def test_image_without_registry_is_the_default_registry(tree):
    workflow = REUSABLE.replace(
        "    runs-on: ubuntu-24.04\n",
        "    runs-on: ubuntu-24.04\n    services:\n      db:\n        image: postgres:17\n",
    )
    done = scan(tree, workflow)
    assert done.returncode == 1
    assert "host docker.io (container image) is not declared" in done.stderr


def test_action_outside_the_allowed_list_fails(tree):
    step = "      - name: Run\n"
    pin = "0123456789abcdef0123456789abcdef01234567"
    extra = f"      - name: Set up\n        uses: fixture-org/setup-tool@{pin} # v1\n"
    done = scan(tree, REUSABLE.replace(step, extra + step))
    assert done.returncode == 1
    assert "action fixture-org/setup-tool is not in the allowed list" in done.stderr


def test_hosts_of_an_allowed_action_count_for_the_file(tree):
    hosts = HOSTS.replace(
        '"actions/checkout" = []', '"actions/checkout" = ["downloads.example.net"]'
    )
    done = scan(tree, hosts=hosts)
    assert done.returncode == 1
    assert "host downloads.example.net (action actions/checkout) is not declared" in done.stderr


def test_declared_host_behind_an_off_switch_passes(tree):
    done = scan(tree, planted("curl -fsSL https://rekor.sigstore.dev/api/v1/log"), DECLARED)
    assert done.returncode == 0, done.stderr


def test_stale_declaration_fails(tree):
    done = scan(tree, hosts=DECLARED)
    assert done.returncode == 1
    assert "declared host rekor.sigstore.dev is not found in the file any more" in done.stderr


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('input = "publish"', 'input = "path"'),
        ('input = "publish"', 'input = "absent"'),
        ('input = "publish"\n', ""),
    ],
    ids=["input-not-boolean", "input-absent", "no-input"],
)
def test_reusable_workflow_needs_an_off_switch(tree, old, new):
    assert old in DECLARED
    done = scan(
        tree,
        planted("curl -fsSL https://rekor.sigstore.dev/api/v1/log"),
        DECLARED.replace(old, new),
    )
    assert done.returncode == 1
    assert "needs `input` naming a boolean input that defaults to false" in done.stderr


def test_switch_that_defaults_to_on_fails(tree):
    workflow = planted("curl -fsSL https://rekor.sigstore.dev/api/v1/log").replace(
        "        required: false\n        default: false\n",
        "        required: false\n        default: true\n",
    )
    done = scan(tree, workflow, DECLARED)
    assert done.returncode == 1
    assert "needs `input` naming a boolean input that defaults to false" in done.stderr


def test_declaration_without_reason_fails(tree):
    done = scan(
        tree,
        planted("curl -fsSL https://rekor.sigstore.dev/api/v1/log"),
        DECLARED.replace('reason = "public transparency log"', 'reason = ""'),
    )
    assert done.returncode == 1
    assert "declared without a reason" in done.stderr


def test_unused_allowed_action_and_unknown_file_fail(tree):
    hosts = (
        HOSTS
        + '"fixture-org/unused" = []\n\n'
        + '[files.".github/workflows/gone.yml"."example.com"]\nreason = "left over"\n'
    )
    done = scan(tree, hosts=hosts)
    assert done.returncode == 1
    assert "allows fixture-org/unused, which no file uses" in done.stderr
    assert "names .github/workflows/gone.yml, which does not exist" in done.stderr


def test_missing_declaration_is_an_error(tree):
    tree.write({WORKFLOW: REUSABLE})
    assert tree.tool("hosts.py", "check").returncode == 3


MAKE_STEP = REUSABLE.replace('test -d "$TARGET"', "make verify")
MAKEFILE = "verify:\n\tpython3 -m pip install --require-hashes -r requirements.txt\n"


def test_makefile_of_a_file_that_runs_make_is_read(tree):
    done = scan(tree.write({"Makefile": MAKEFILE}), MAKE_STEP)
    assert done.returncode == 1
    why = "host pypi.org (Makefile, command `python3 -m pip install`) is not declared"
    assert why in done.stderr


def test_makefile_is_not_read_for_a_file_that_runs_no_make(tree):
    assert scan(tree.write({"Makefile": MAKEFILE})).returncode == 0


def test_action_used_twice_is_reported_once(tree):
    step = "      - name: Run\n"
    again = f"      - name: Again\n        uses: {CHECKOUT}\n{step}"
    assert step in REUSABLE
    done = scan(tree, REUSABLE.replace(step, again), HOSTS.replace('"actions/checkout" = []\n', ""))
    assert done.returncode == 1
    assert done.stderr.count("action actions/checkout is not in the allowed list") == 1


LOG = "curl -fsSL https://rekor.sigstore.dev/api/v1/log"
EXPIRES = 'expires = 2026-12-31\ncategory = "D"\n'
DATED = DECLARED.replace('input = "publish"\n', EXPIRES)


def test_dated_exception_passes_up_to_its_day(tree):
    assert EXPIRES in DATED
    done = scan(tree, planted(LOG), DATED, "--today", "2026-12-31")
    assert done.returncode == 0, done.stderr
    assert "1 dated exception(s)" in done.stdout


def test_expired_exception_fails(tree):
    done = scan(tree, planted(LOG), DATED, "--today", "2027-01-01")
    assert done.returncode == 1, done.stdout
    assert "host rekor.sigstore.dev is an exception that expired on 2026-12-31" in done.stderr


def test_exception_that_ends_on_the_last_allowed_day_passes(tree):
    done = scan(tree, planted(LOG), DATED, "--today", "2026-09-02")
    assert done.returncode == 0, done.stderr


def test_exception_that_ends_later_than_the_longest_time_fails(tree):
    done = scan(tree, planted(LOG), DATED, "--today", "2026-09-01")
    assert done.returncode == 1, done.stdout
    assert (
        "host rekor.sigstore.dev is an exception that ends on 2026-12-31, more than 120 days ahead"
        in done.stderr
    )


def test_host_exception_with_comma_reason_refused(tree):
    bad = DATED.replace('reason = "public transparency log"', 'reason = "bad, reason with comma"')
    done = scan(tree, planted(LOG), bad, "--today", "2026-10-11")
    assert done.returncode == 1
    assert "reason contains a comma" in done.stderr


def test_host_exception_with_empty_reason_refused(tree):
    bad = DATED.replace('reason = "public transparency log"', 'reason = ""')
    done = scan(tree, planted(LOG), bad, "--today", "2026-10-11")
    assert done.returncode == 1
    assert "host rekor.sigstore.dev is declared without a reason" in done.stderr


def test_host_exception_with_missing_reason_refused(tree):
    bad = DATED.replace('reason = "public transparency log"\n', "")
    done = scan(tree, planted(LOG), bad, "--today", "2026-10-11")
    assert done.returncode == 1
    assert "host rekor.sigstore.dev is declared without a reason" in done.stderr


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('expires = "2026-12-31"\ncategory = "D"\n', "has an `expires` that is no date"),
        ('expires = 2026-12-31T00:00:00\ncategory = "D"\n', "has an `expires` that is no date"),
        ('expires = true\ncategory = "D"\n', "has an `expires` that is no date"),
        (EXPIRES + 'input = "publish"\n', "names both `input` and `expires`"),
        ("expires = 2026-12-31\n", "is an exception without `category` (one of A, B, C, D)"),
        (
            'expires = 2026-12-31\ncategory = "X"\n',
            "is an exception with category `X`, not one of A, B, C, D",
        ),
    ],
    ids=[
        "text",
        "date-with-time",
        "boolean",
        "switch-and-exception",
        "missing-category",
        "unknown-category",
    ],
)
def test_malformed_exception_fails(tree, entry, message):
    done = scan(tree, planted(LOG), DATED.replace(EXPIRES, entry), "--today", "2026-10-11")
    assert done.returncode == 1, done.stdout
    assert message in done.stderr


def test_exception_with_a_day_that_does_not_exist_is_an_error(tree):
    hosts = DATED.replace(EXPIRES, "expires = 2026-02-30\n")
    assert scan(tree, planted(LOG), hosts, "--today", "2026-10-11").returncode == 3


def test_stale_exception_fails(tree):
    done = scan(tree, REUSABLE, DATED, "--today", "2026-10-11")
    assert done.returncode == 1
    assert "declared host rekor.sigstore.dev is not found in the file any more" in done.stderr


STEP_FILE = "actions/draft-stop/action.yml"
STEP_HOST = f'\n[files."{STEP_FILE}"."rekor.sigstore.dev"]\nreason = "public transparency log"\n'


def with_download():
    line = '        echo "$MESSAGE"\n'
    assert line in ACTION
    return ACTION.replace(line, line + f"        {LOG}\n")


def test_host_of_a_file_that_is_no_reusable_workflow_needs_a_reason_only(tree):
    done = scan(tree, REUSABLE, HOSTS + STEP_HOST, action=with_download())
    assert done.returncode == 0, done.stderr


def test_exception_outside_a_reusable_workflow_fails(tree):
    done = scan(
        tree, REUSABLE, HOSTS + STEP_HOST + EXPIRES, "--today", "2026-10-11", action=with_download()
    )
    assert done.returncode == 1, done.stdout
    assert "has `expires`, which only a reusable workflow takes" in done.stderr


# A well-formed mark passes with the job that refuses another repository: test_guard.py.
PUBLIC_ONLY = "public_only = true\n"


@pytest.mark.parametrize(
    ("hosts", "message"),
    [
        (DECLARED + "public_only = false\n", "has a `public_only` that is not `true`"),
        (DECLARED + 'public_only = "true"\n', "has a `public_only` that is not `true`"),
        (DECLARED + "public_only = 1\n", "has a `public_only` that is not `true`"),
        (
            DATED + PUBLIC_ONLY,
            "is marked `public_only` without the `input` a caller sets by visibility",
        ),
    ],
    ids=["false", "text", "number", "dated-exception"],
)
def test_malformed_public_mark_fails(tree, hosts, message):
    done = scan(tree, planted(LOG), hosts, "--today", "2026-10-11")
    assert done.returncode == 1, done.stdout
    assert f"host rekor.sigstore.dev {message}" in done.stderr


def test_public_mark_outside_a_reusable_workflow_fails(tree):
    done = scan(tree, REUSABLE, HOSTS + STEP_HOST + PUBLIC_ONLY, action=with_download())
    assert done.returncode == 1, done.stdout
    assert "has `public_only`, which only a reusable workflow takes" in done.stderr


CALLER = """\
---
name: Licence check
on: pull_request
permissions: {}
jobs:
  licence:
    name: Licence
    permissions:
      contents: read
    uses: ./.github/workflows/licence.yml
"""


@pytest.mark.parametrize("form", ["./", "$/"])
def test_call_inside_the_repository_is_no_outside_action(tree, form):
    caller = CALLER.replace("uses: ./", f"uses: {form}")
    assert f"uses: {form}.github" in caller
    done = scan(tree.write({".github/workflows/licence-check.yml": caller}))
    assert done.returncode == 0, done.stderr
    assert "3 files, 1 outside actions" in done.stdout


def test_list_subcommand_prints_host_rows_and_refuses_bad_input(tree):
    """The list subcommand prints outside hosts per file and exits 0; bad input fails."""
    tree.write(
        {WORKFLOW: planted(LOG), "actions/draft-stop/action.yml": ACTION, "hosts.toml": DECLARED}
    )
    done = tree.tool("hosts.py", "list")
    assert done.returncode == 0, done.stderr
    assert f"{WORKFLOW}: rekor.sigstore.dev (URL)\n" in done.stdout
    assert "actions/draft-stop/action.yml: forge only\n" in done.stdout
    # Bad input: a missing declaration file fails with exit 3 and an error message.
    bad_tree = Tree(tree.root / "bad")
    bad = bad_tree.write({WORKFLOW: REUSABLE}).tool("hosts.py", "list")
    assert bad.returncode == 3
    assert "ERROR: " in bad.stderr
    assert "hosts.toml" in bad.stderr


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("registry.example.com/org/repo:1.0", "registry.example.com"),
        ("ubuntu:24.04", "docker.io"),
        ("", "<dynamic>"),
        ("${{ matrix.image }}", "<dynamic>"),
        ("$MY_IMAGE", "<dynamic>"),
        ("prefix-$VAR", "<dynamic>"),
    ],
    ids=[
        "explicit-registry",
        "default-docker-io",
        "empty-image",
        "expression-only",
        "shell-variable-only",
        "variable-in-image",
    ],
)
def test_image_host_cases(image: str, expected: str) -> None:
    """_image_host extracts registry or resolves dynamic/empty expressions."""
    assert hosts._image_host(image) == expected


@pytest.mark.parametrize(
    "job_value",
    ["not-a-dict", 123, None, ["list", "step"]],
    ids=["string", "number", "none", "list"],
)
def test_found_hosts_skips_non_dict_job(job_value: object) -> None:
    """found_hosts skips workflow jobs whose value is not a mapping."""
    doc = {"jobs": {"bad_job": job_value, "good_job": {"steps": []}}}
    found, unknown = hosts.found_hosts(doc, {})
    assert found == {}
    assert unknown == []


@pytest.mark.parametrize(
    ("forge_content", "error_message"),
    [
        ("[files]\n", "`forge` must list the forge's hosts"),
        ("forge = []\n", "`forge` must list the forge's hosts"),
        ('forge = "github.com"\n', "`forge` must list the forge's hosts"),
        ("forge = 42\n", "`forge` must list the forge's hosts"),
    ],
    ids=["missing-forge", "empty-list", "string-not-list", "number-not-list"],
)
def test_declaration_invalid_forge_fails(
    tree: Tree, forge_content: str, error_message: str
) -> None:
    """declaration requires forge to be a non-empty list of hosts."""
    tree.write({"hosts.toml": forge_content})
    with pytest.raises(ciwf.ReadError) as err:
        hosts.declaration(tree.root)
    assert error_message in str(err.value)
    done = tree.write({WORKFLOW: REUSABLE, "hosts.toml": forge_content}).tool("hosts.py", "check")
    assert done.returncode == 3
    assert error_message in done.stderr
