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
The step first reads every `extends` in that file. It fails on a value that is
not a list of strings, on an entry with a `{{` template and on an entry that
names `lock-cutoff` in any form or place other than the one above. When the
preset is not extended and nothing of that kind is found, the step prints
`lock-cutoff.json is not extended; nothing to check` and exits 0. When the file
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
and every entry that ends in `.in`. It takes at most 32 patterns.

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
