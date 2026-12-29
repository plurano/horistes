<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Using composite actions

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

## Overview

Inputs, outputs and hosts of each action are in the
[action table of the README](../README.md#actions).

| Action | What it does |
| :--- | :--- |
| `verified-download` | downloads a release file over HTTPS and checks its digest ([ADR-0058](adr/0058-shared-installer-actions.md)) |
| `install-gitleaks` | installs the pinned Gitleaks binary on Linux x86_64 ([ADR-0058](adr/0058-shared-installer-actions.md)) |
| `rust-mutation` | runs the installed `cargo-mutants` on changed Rust lines |
| `docker-hub-mirror` | adds a pull-through mirror for Docker Hub to the Docker daemon of the runner |
| `release-pr-ci` | approves waiting runs on release pull requests ([details](#release-pull-requests)) |
| `regenerate` | runs generators and hands their changes to the merge train ([details](#regenerating-files)) |
| `hub-pins` | checks new Go pins and the Renovate preset for a shared module ([details](#hub-pins)) |

## Release pull requests

Pin each action to a full commit. Until the first release, pin a commit of
`main` and leave the version comment out
([ADR-0024](adr/0024-public-before-the-first-release.md)); afterwards pin
the release commit and record the tag in the comment.
After the `release-please` job, run this step in a dependent job with
`actions: write`, `pull-requests: read` and the GitHub CLI available.

```yaml
- uses: plurano/horistes/actions/release-pr-ci@<sha> # vX.Y.Z
  with:
    expected: ${{ needs.release-please.outputs.prs_created == 'true' }}
```

With `expected: true`, any eligible PR satisfies the wait. To wait for specific
PRs, pass up to 30 whitespace-separated `release-please--` branch names in
`expected-branches`. If any names are still missing after `tries`, the action
processes the listed PRs first, then fails and lists the missing names even
when `expected` is false.

The [reusable workflow](../.github/workflows/release-please.yml) exposes only
`prs_created`. If your job calls release-please directly with step ID `release`,
forward `steps.release.outputs.prs` as the job output `prs` and add this input
under `with` (an absent output means no PRs).

```yaml
expected-branches: ${{ join(fromJSON(needs.release-please.outputs.prs || '[]').*.headBranchName, ' ') }}
```

For a single PR, a job that forwards `steps.release.outputs.pr` as `pr` can
use `${{ fromJSON(needs.release-please.outputs.pr || '{}').headBranchName }}`
instead.

On Bash 3.2 and newer, the action matches the commit and branch exactly
and ignores case only in the repository owner and name.
It polls each PR and approves only matching runs that need approval.
If a run lookup exhausts its retries or an approval fails, the action reports
the branch and commit, finishes the remaining runs and PRs, and exits with status 1.
If a later PR listing fails, the action stops waiting, processes the last
successful list, reports any missing branches and exits with status 1.
A missing run produces a notice after the last attempt. The action warns once
when the list reaches 30 labeled PRs and once per head that reaches 100 runs.

## Regenerating files

For regeneration, check out the dependency branch at the push SHA with
`persist-credentials: false` in a separate `contents: read` job. The action
stops before running generators if `HEAD` differs from `GITHUB_SHA` or Git
ignore rules exclude a declared output. The `check` command also checks ignore
rules, and `write` checks them again after generation. Install the consumer
toolchain and Python 3.12 or newer, then run this step.

```yaml
- uses: plurano/horistes/actions/regenerate@<sha> # vX.Y.Z
```

List one repository-relative output path per line in `.github/generated-files`
on the default branch and in the checkout. A `#` starts a comment. Configure
the commands in `.github/regenerate.json`. This example runs Go module tidying.

```json
{
  "schema": "horistes.regenerate.v1",
  "passes": 3,
  "commands": [{"argv": ["go", "mod", "tidy"], "timeout": 300}]
}
```

The action runs 1–64 commands in order from the repository root without a
shell. Each timeout is 1–3600 seconds. On POSIX the action stops the generator's
process group on exit or timeout, while platforms without process groups can
stop only the direct child on timeout.
A single pass is the default. With 2–8 passes, the whole list repeats until
a pass leaves the files unchanged.
Failure to settle, a deletion or an undeclared change fails the step.
Because the train commits only file contents, existing outputs must keep
their executable status from `HEAD` and new outputs must be non-executable.
On filesystems that cannot represent executable bits, the action fails closed
and rejects changes to outputs tracked as executable (`100755`).
The manifest and files must fit the 16 MiB download limit
with room for ZIP headers, names and compression overhead.
An unchanged checkout produces no artifact. Set `upload: 'false'` to keep
the manifest and files on the runner only.

## Hub pins

Run this step on pull requests with Git, Python 3.12 or newer and the
consumer's Go toolchain on `PATH`. Pin the action to a full commit.
For a nested module, set `go-mod` to its path from the checkout root,
such as `cmd/server/go.mod` (`test_composite_step` in
[`tests/test_hub_pins.py`](../tests/test_hub_pins.py)).

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
  with:
    fetch-depth: 0
    persist-credentials: false
- uses: plurano/horistes/actions/hub-pins@<sha> # vX.Y.Z
  with:
    base: ${{ github.event.pull_request.base.sha }}
```

Extend the [hub preset](renovate.md#the-preset-for-a-repository-on-a-shared-go-module)
for each direct shared module. Use the untagged name. If both root and core are
direct, extend only the root preset (`test_wrong_or_missing_preset`,
`test_root_includes_core`, `test_no_direct_shared_module`).

Renovate has one configuration for the whole repository. The action therefore
derives the presets from every tracked `go.mod`, while it judges pins only in
the selected one. It skips links and the folders Go ignores: `testdata`,
`vendor` and names that start with `_` or `.`. A hub preset in `ignorePresets`
is a finding because it switches the preset off
(`test_modules_with_different_shared_modules`,
`test_module_beside_one_with_a_preset`, `test_folders_go_ignores`,
`test_tracked_link_and_deleted_module`, `test_ignored_preset`).

The action checks only names in the hub lists that the `go.mod` of a shared
release in use requires. It does not look up the newest version. When two shared
releases carry a package, the higher version decides (`test_scope`,
`test_highest_carried_version_decides`). An `exclude` of the carried version
does not lift the check; remove it before you run the suggested command
(`test_an_exclude_does_not_hide_the_carried_version`).

A changed pin passes if another requirement of the `go.mod` asks for that exact
version, itself or through its own dependencies. A direct requirement always
counts, even if the pin raised its version, because your code uses that module.
A requirement marked `// indirect` does not count if a changed pin brings in
that version of it. Changed pins do not excuse each other: two raised packages
that the shared releases carry both fail if they only require each other. So does a pin that only a local module of the same repository
asks for, if that module gained the requirement in the same change. A pin
marked `// indirect` is judged in the same way. A `replace` of a carried package counts as a pin
(`test_another_module_needs_the_version`,
`test_an_indirect_update_needs_the_version`, `test_pins_that_only_need_each_other`,
`test_own_local_module`, `test_indirect_pin`, `test_package_replacement`).
If two lines require one module, the higher version counts, as in Go
(`test_two_lines_for_a_package`, `test_two_lines_for_a_shared_module`).

Do not run the action in the repository that publishes a shared module. That
repository [keeps updating those packages](renovate.md#the-preset-for-a-repository-on-a-shared-go-module)
and must not extend the preset.

Without a direct shared module in the selected `go.mod`, the action checks no
pin, only the presets (`test_no_direct_shared_module`,
`test_module_beside_one_with_a_preset`).

An unchanged pin is reported and passes. An empty `base` or a new module
makes every pin count as new. An OSV advisory on the shared version allows
a new pin and prints the advisory ids. The exact versions an allowed pin asks
for pass with it (`test_an_allowed_pin_brings_what_it_needs`). Otherwise, run
the suggested `go get` command or raise the package in the shared module first
(`test_standing_pin`, `test_new_module_in_subdirectory`, `test_osv_pages`,
`test_planted_new_pin_with_committed_hub`).

Exit 1 means a finding. Exit 3 means the check could not finish, for
example because the base commit is missing, a shared module is replaced, Go
cannot verify a shared release, the Renovate configuration cannot be read, or
OSV returned an unreadable answer (`test_bad_base`, `test_shared_replacement`, `test_a_release_go_cannot_verify`,
`test_unreadable_config_is_not_a_finding`, `test_bad_osv_response`).
See [ADR-0150](adr/0150-a-new-pin-above-the-shared-release-is-refused.md).

## Lock cutoff

A `pip-compile` lock refresh (`lockFileMaintenance`) carries no release date,
so the three-day release age of `default.json` keeps it pending forever. A
repository whose `uv pip compile` command leaves out releases younger than
three days (`--exclude-newer=P3D` or longer) can waive Renovate's wait on that
refresh by extending [`lock-cutoff.json`](../lock-cutoff.json) and running this
step in its required gate after checkout, on a runner with Git and Python 3.12
or newer ([ADR-0146](adr/0146-the-lock-refresh-waiver-is-a-preset-of-its-own.md)).

```yaml
- uses: plurano/horistes/actions/lock-cutoff@<sha> # vX.Y.Z
```

Extend the preset with one entry in the top-level `extends` of `renovate.json`:

```json
{
  "extends": [
    "github>plurano/horistes",
    "github>plurano/horistes:lock-cutoff"
  ]
}
```

The repository needs exactly one Renovate configuration, a tracked
`renovate.json`, `.github/renovate.json`, `.renovaterc` or `.renovaterc.json`.
When that file does not extend `lock-cutoff.json`, the step prints
`lock-cutoff.json is not extended; nothing to check` and exits 0. When it
extends the preset, the step reads the lock files named by
`pip-compile.managerFilePatterns` and fails unless:

- each pattern has one of the forms below and matches at least one tracked
  file with a plain name, and nothing else in the configuration adds lock
  files: no other key in `pip-compile` than `description`, `enabled` and
  `managerFilePatterns`, no nested `pip-compile`, and at the top level only
  options of a list in the script (`CONFIG_KEYS`). `baseBranchPatterns` is not
  on it, because Renovate then also refreshes lock files of branches that this
  checkout does not hold;
- each lock header starts with `uv pip compile`, records
  `--exclude-newer=P<days>D` once with 3 days or more and sets no
  `--exclude-newer-package`. The command is plain words with one space between
  them, without quotes, escapes or the end mark `--`, and holds only options of
  two lists in the script (`PLAIN_OPTIONS`, `VALUED_OPTIONS`). A value stands
  behind `=`. `--config-file` is on neither list, because the file it names can
  lift the cutoff for one package;
- no tracked `uv.toml` or `pyproject.toml` sets an `exclude-newer*` key, and
  every such file parses as valid TOML;
- no `env` block in the Renovate configuration sets a `UV_*` variable, since uv
  reads its cutoffs and a second configuration file from there as well.

| Pattern form | Example |
| :--- | :--- |
| plain path, compared without regard to case | `requirements/tools.txt` |
| regular expression for the whole path | `/^requirements/[^/]+\.txt$/` |
| regular expression for a path in any folder | `/(^\|/)requirements-dev\.txt$/` |

A regular expression holds letters, digits, `_`, `-`, `\.` and at most one
`[^/]+` or `[^/]*` between two slashes. JSON needs every backslash twice.
The step refuses every other form, because Renovate could read it differently,
and takes at most 32 patterns.

The step does not read other presets. Lock files or variables that another
preset adds stay unseen, whether that preset stands in this repository or
outside it.

uv applies the cutoff only to packages it reads from a package index. A Git
or URL dependency and a package from a `--find-links` folder have none, and the
step does not look for them. A refresh takes the newest commit of a Git branch,
even one made a minute ago, so name a full commit there.

If a lock file has no cutoff yet, add `--exclude-newer=P3D` to its
`uv pip compile` command and compile the lock file again so the header records
the cutoff.
