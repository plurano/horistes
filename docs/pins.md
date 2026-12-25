<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Keeping actions and runners current

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

## Action pins

Every outside action and called workflow is named by a commit with its
release in a comment. One tool lists, writes and checks those lines for any
checkout
([ADR-0016](adr/0016-action-pins-checked-with-zizmor-behind-three-guards.md)):

```sh
make list-pins  PINS_ROOT=../other   # uses on a tag or a branch; asks no host
make check-pins PINS_ROOT=../other   # fails on any line below
make pin        PINS_ROOT=../other   # writes what can be fixed, then checks
```

`PINS_ROOT` defaults to this repository. The tool reads
`.github/workflows/*.yml` and `actions/*/action.yml` of the checkout and runs
with the tools of this repository (`.venv`), never with a zizmor of the
checkout.

| `FAIL` line | Meaning | `pin` |
| :--- | :--- | :--- |
| `action is not pinned to a hash` | the use is on a tag or a branch | writes the commit the name stands for today and its release as the comment |
| `is pointed to by tag vX` | the comment names another release than the commit | corrects the comment, keeps the commit |
| `missing version comment` | a commit without a comment | adds the release |
| `comment does not contain a version`, `points to unknown ref`, `branch points to commit ...` | the comment is no release of that repository, or holds more than the release | left for a person |
| ``input `x` is not declared at that ref`` | a `with:` key the action or the called workflow does not have; the runner would ignore it | left for a person |
| `no action.yml or action.yaml at that ref, or not readable` | the forge does not serve the metadata to this token | left for a person |

`pin` moves no pin to a newer release; updates come from Renovate. The
comment has to be the release alone (`# v4.2.2`). A commit that no release
names is not judged.

`check-pins` and `pin` need a token in `GH_TOKEN`, `GITHUB_TOKEN` or
`ZIZMOR_GITHUB_TOKEN`, or a logged-in `gh`. Exit code 0 means every line
passed, 1 a finding, 3 that the check could not be made: no token, a zizmor
that did not report the planted case of the run, a finding of an audit the
tool does not switch off, or an answer of the forge that cannot be read. The
last line of a pass names the zizmor version and the numbers of files, uses
and keys read. Neither target is part of `make verify-all`, which asks no
host.

For this repository the check runs by itself: `.github/workflows/pins.yml`
starts it on every pull request, for a merge queue, once a week, and by hand
([ADR-0017](adr/0017-pin-check-as-its-own-job-outside-the-gate.md),
[ADR-0047](adr/0047-the-pin-check-is-required-on-every-pull-request.md)).
It is a required check of `main`. The summary of each run names the forge requests the
check took. Other repositories run the three targets from a checkout of this
one until a reusable workflow exists.

### Runner labels

The same tool refuses a floating label of a hosted machine
([ADR-0018](adr/0018-floating-runner-labels-refused-by-the-pin-tool.md)):

```sh
make check-runners PINS_ROOT=../other   # asks no host, needs no token
```

```text
FAIL: .github/workflows/build.yml:46: `runs-on` of job `build`: `ubuntu-latest` is a floating runner label; name the release it stands for
```

The labels are `ubuntu-latest`, `windows-latest`, `macos-latest`,
`macos-latest-large` and `macos-latest-xlarge`, as a whole word and without
regard to case: `ubuntu-latest-xl` is a label of its own and passes.

| Read | Not read |
| :--- | :--- |
| `runs-on` of a job: a text, a list, `group` with `labels`, the text of an expression | a name, a description, a command, a variable, a comment |
| every value under `strategy` of a job | a repository variable (`vars`) or an output of an earlier job (`needs`) |
| every value a job hands to a called workflow under `with` | a label put together from parts (`ubuntu-${{ inputs.release }}`) |
| `default` and `options` of an input of `workflow_call` and `workflow_dispatch` | an action file |

The last line of a pass counts the jobs that take their label from an
expression. Exit code 0 is a pass, 1 a finding, 3 a workflow that cannot be
read. `check-pins` and `pin` run the check as well; `pin` rewrites no label.
The check is part of `make verify-all`. It has no exception list yet: a
finding is fixed.
