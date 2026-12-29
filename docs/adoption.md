<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Adopting shared workflows

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

## Caller templates

A consumer's caller is rendered from `templates/callers/<name>.yml.tmpl`:

```sh
make tools
.venv/bin/python tools/render.py render \
  --template templates/callers/licence.yml.tmpl \
  --context context.toml > licence-check.yml
```

Run this from a Horistes checkout after preparing the context below. Copy
the resulting file into the consuming repository under `.github/workflows/`.
On drafts the caller skips the licence and `required-checks` jobs and reports
the draft.

`context.toml` holds the values of the template's fields:

```toml
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "<full id of the commit of this repository the caller names>"
Version = "<the version that commit carries, written as a comment>"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"

[RequiredChecks]
Required = '["Licence"]'
NotOwed = "[]"
Apps = "{}"
```

Check out the commit of the [release](https://github.com/plurano/horistes/releases)
before installing tools or rendering a caller. Use that checkout's full commit ID
for the commit placeholder and its tag for the version placeholder.
[Upgrading a pinned caller](#upgrading-a-pinned-caller) shows how to read the
commit. If no release is listed, use the output of `git rev-parse HEAD` from a
reviewed checkout of `main`, and `main` as the version. Set the copyright and
licence fields to match the consumer.

The licence caller uses `DefaultBranch` as its literal push branch. Existing contexts that omit it continue to use `main`.
The other callers that run on a push name `main` in the template. If your
default branch has another name, edit `branches:` in those callers after
rendering.

The OSV caller lists two requirements files as an example. Replace them with
your own files, as [Python dependency scans](workflows.md#python-dependency-scans)
describes.

The workflow check reads every workflow in your repository with actionlint,
and actionlint 1.7.12 does not know the runner label `ubuntu-26.04`. If you use
that label, add `.github/actionlint.yaml` to your repository, or the check fails
([issue 365](https://github.com/plurano/horistes/issues/365)):

```yaml
self-hosted-runner:
  labels:
    - ubuntu-26.04
```

Every rendered caller starts with the consumer's own licence header, written
from `.Licence`, so the consumer's licence check accepts the file
([#3](https://github.com/plurano/horistes/issues/3)). The empty note inside each
field line (`# SPDX-<%/* */%>...`) renders as nothing and keeps this
repository's licence check from reading the line as a tag, while REUSE ignore
markers stay refused by `tools/exceptions.py`. `.Licence.CopyrightText` and
`.Licence.Identifier` are working names, like the `.Shared` fields, until the
engine renders caller templates. The consumer's `LICENSES/` must hold the named
licence; `reuse lint` otherwise fails and names the missing licence.

The templates are written for the engine (Go `text/template` with the
delimiters `<%` and `%>`). The engine does not render them yet
(tekmora/praetor issue 1211), so `tools/render.py` reads the part a caller
needs: a field, a maintainer note and the trim markers. It refuses anything
else, and a field the context does not hold; exit code 3.

`make check-templates`, part of the gate, renders every template with sample
values and fails unless the result calls a workflow file of this repository by
commit, with inputs that workflow declares. A secret is passed only when that
workflow declares it, by name, as `${{ secrets.NAME }}`; `secrets: inherit`
and a secret written out are refused. The job must grant
exactly the scopes the called workflow's jobs ask for, and an input that
switches on a host for public repositories only is passed as
`${{ github.event.repository.visibility == 'public' }}` or as false
([ADR-0013](adr/0013-scorecard-behind-a-switch.md)). The scorecard
template is rendered in public repositories only: elsewhere, and with false,
its `Analysis` check fails ([ADR-0026](adr/0026-a-call-that-analyses-nothing-fails.md)). It takes no
`RunnerTag`.

A caller that runs on pull requests or in a merge queue also holds the job
`result`. It carries the calling job's own name, which the engine declares as
the required check, and fails unless the call passed; the forge reports the
calling job itself only as "<name> / <called job>"
([ADR-0030](adr/0030-a-result-job-reports-the-calling-jobs-name.md)).

The `licence`, `secret-scan`, `sign-off` and `workflow-check` callers add a
`required-checks` tail job after `result`, and `required-checks.yml.tmpl`
renders the scheduled sweep caller
([ADR-0108](adr/0108-a-reusable-workflow-judges-the-required-checks.md)).
[What the status says](#the-required-checks-status) is below.
All five templates read `[RequiredChecks]`, whose four fields hold JSON text:
`Required` is a non-empty JSON list of required check-run and commit-status
names; `PullRequestOnly` is an optional JSON list of names from `Required`
owed only on `pull_request`, `pull_request_target` and `merge_group` events
(when omitted, `tools/render.py` defaults it to `'["Sign-off"]'` if `Required`
includes `"Sign-off"`, else `"[]"`); `NotOwed` is a JSON list of names from
`Required` that the event does not owe; and `Apps` is a JSON object mapping
names from `Required` to expected GitHub App slugs (check runs default to
`github-actions` when a name is not in `Apps`).

### The required-checks status

The tail job reads the checks once, right after `result`, and does not wait.
The sweep caller reads them again on a schedule, twice an hour, for the default
branch and the open pull requests on the first page of the forge's list, at most
100. With many of them it takes several runs. Both use the first rule that fits:

- A check in `Required` ended without success: `failure`. Only a check the event
  does not owe may be skipped.
- Every check the event owes succeeded: `success`.
- An owed check is missing or still runs, and the four-hour limit has not
  passed: no new status, or `pending` in place of an earlier result.
- The same after the limit: `failure`, until a later reading finds the checks
  done.

The limit counts from the first workflow run on that commit, without the runs of
the workflow file that calls the judge. For a pull request, only `pull_request`
and `pull_request_target` runs count, from any branch. For a branch, runs of
another event or another branch do not count. If no run is left, the limit
counts from the commit date, so a missing check on an old commit fails at the
first reading.

Add the sweep caller when a check in `Required` can end after the tail, and
for pull requests from forks, where the tail is skipped.

Do not require `required-checks` on a branch with a merge queue. The sweep does
not read the commits of a merge queue, so an entry could wait until the queue
gives up. Require each check directly there
([ADR-0108](adr/0108-a-reusable-workflow-judges-the-required-checks.md)).

## Switching a consumer

A repository replaces its own job by a shared workflow only after both ran
side by side and decided the same
([ADR-0004](adr/0004-same-verdict-before-a-switch.md)):

```sh
.venv/bin/python tools/verdict.py --map trial.toml --root ../your-repository --called-root . \
  --live --record runs.json --markdown verdict.md
```

Run it in your Horistes checkout, after `make tools`. `--root` is a checkout of the repository
that switches, on a commit that holds the old and the new workflow file.
`--called-root` is the Horistes checkout, on the commit your new caller names. In this repository itself, where
both are the same folder, leave the two out. `--live` reads the forge
through the GitHub CLI `gh`, so install it and log in with an account that can
read the repository.

`trial.toml` names the repository, the trial's branches, each pair of old and
new check with their workflow files, and the planted commits:

```toml
repository = "owner/name"
branches = ["trial/licence"]

[[pair]]
family = "licence check"
class = "R"
old = "REUSE lint"
new = "Licence / REUSE lint"
old_workflow = ".github/workflows/reuse.yml"
new_workflow = ".github/workflows/licence-check.yml"
called_workflow = ".github/workflows/licence.yml"
draft_stop = "Stop on a draft pull request"

[[planted]]
family = "licence check"
commit = "<full id of a commit both jobs must fail>"
expect = "FAIL"
marker = "reuse lint"

[[planted]]
family = "licence check"
commit = "<full id of a commit both jobs must pass>"
expect = "PASS"
```

`branches` may name the branch the switch is made on from its start. A push
whose commit does not yet hold the caller's workflow file lies outside the
trial and counts for nothing; a job that is absent although the commit holds
its workflow file ends the check with exit code 3
([ADR-0012](adr/0012-row-outside-the-trial.md)).

A planted case can also be a fixture: a folder of the repository both forms
of the job are run on, in jobs of their own that exist only on the trial's
branch. Such a pair must reach the named verdict on every subject and counts as
a planted case of its family
([ADR-0006](adr/0006-planted-case-as-a-fixture.md)):

```toml
[[fixture]]
family = "licence check"
class = "R"
old = "Old form, unlicensed fixture"
new = "New form, unlicensed fixture / REUSE lint (tests/fixtures/unlicensed)"
old_workflow = ".github/workflows/trial-old.yml"
new_workflow = ".github/workflows/trial-new.yml"
called_workflow = ".github/workflows/licence.yml"
draft_stop = "Stop on a draft pull request"
expect = "FAIL"
marker = "reuse lint"
```

A job that passes whatever it finds, such as a scorecard run, is a pair of
class U. Where both jobs pass, the checks and findings of the SARIF result
each uploaded are compared, and the planted commits name a finding that must
show in both results and a commit where it must show in neither
([ADR-0011](adr/0011-uploaded-result-of-a-job-that-always-passes.md)):

```toml
[[pair]]
family = "scorecard"
class = "U"
old = "Scorecard analysis"
new = "Scorecard / Analysis"
old_workflow = ".github/workflows/scorecard-old.yml"
new_workflow = ".github/workflows/scorecard-check.yml"
called_workflow = ".github/workflows/scorecard.yml"
old_artifact = "scorecard-old"
new_artifact = "scorecard-result"

[[planted]]
family = "scorecard"
commit = "<full id of a commit with the planted finding>"
expect = "FINDING"
marker = '^PinnedDependenciesID \| \.github/workflows/planted\.yml:7 '

[[planted]]
family = "scorecard"
commit = "<full id of a commit without it>"
expect = "CLEAN"
marker = '^PinnedDependenciesID \| \.github/workflows/planted\.yml:7 '
```

A finding is one line: its rule, its places, the first line of its message
and a digest of the other lines. `--record` keeps the results in the recorded
file, so `--runs` judges them again after the artifacts expired.

`--runs FILE` judges a recorded file instead of the forge. Exit code 0 allows the switch; 1, 2 and 3 do not.

## Upgrading a pinned caller

A caller names one full commit, with the version as a comment behind it.
The code you call changes only with a commit in your repository that moves
that pin. There is no moving tag such as `v0` to follow. With the
[Renovate preset](renovate.md) the bot opens that change for you; it skips a
pin that has no version comment. By hand:

1. Pick a version on the [releases page](https://github.com/plurano/horistes/releases)
   and read its notes, breaking changes first.
2. Read the commit of its tag. For `v0.1.0`:

   ```sh
   git ls-remote --tags https://github.com/plurano/horistes.git 'v0.1.0' 'v0.1.0^{}'
   ```

   The commit is the first column. If a second line ends in `^{}`, use the
   commit on that line. No output means that the tag does not exist.
3. Set `Commit` and `Version` in `context.toml` to the new values. In your
   Horistes checkout run `git fetch`, check out that commit, run `make tools`
   and render the callers again, as [Caller templates](#caller-templates)
   describes. A new
   render does not know the edits you made by hand, such as another branch name
   or your own list of requirements files. Compare each new file with the old
   one and carry those edits over. For a
   caller you maintain by hand, replace the commit and the comment in every
   `uses:` line that names Horistes. Keep all callers on the same commit.
4. Open a pull request with the change. Check that the required checks
   report under the names your branch rules expect, then merge.

To go back, revert the whole change that moved the commit, and merge the revert
the same way. That also takes back the inputs, permissions and caller files the
upgrade added or moved, which an older commit does not know. If your branch
rules name a check that the upgrade renamed, change that name back as well.
Rights you gave the merge train App can stay.

### What can break

A break is a removed file, input, secret, output or job, a changed input type
or check name, an input or secret that becomes required, or a new write scope
([ADR-0002](adr/0002-versioning-and-pinning.md)). Below version 1.0 the release
tool raises the minor version for a break (`bump-minor-pre-major` in
`release-please-config.json`), so read the notes before moving from 0.1 to 0.2.
The sign-off change below was marked as a break as well, because it can fail a
pull request that passed before.

If your caller is pinned to a commit from before 0.1.0, check these changes:

- **Licence check with a `root` other than `.`.** The check is now named
  `REUSE lint (<root>)`. Update your required checks if they name it
  ([ADR-0027](adr/0027-a-narrowed-licence-run-is-named-for-its-folder.md)).
- **Scorecard with `outside_hosts` left out or set to false.** The run now
  fails instead of passing without an analysis. Keep this caller in public repositories only
  ([ADR-0026](adr/0026-a-call-that-analyses-nothing-fails.md)).
- **Workflow check.** The check now refuses a commit pin of an outside action
  or workflow unless the comment behind it is exactly one tag or branch name.
  A pin with no comment, or with more than one name, fails
  ([ADR-0075](adr/0075-caller-pins-name-one-ref.md)).
- **Sign-off.** A pull request now fails if a commit message has a trailer
  other than `Signed-off-by` or `Migration`, or a line that starts with
  `Co-authored-by:` or `Generated with`
  ([ADR-0129](adr/0129-the-pull-request-range-judges-credit.md)).
- **Merge train releases.** Releases run in a separate workflow. Add the
  [release caller](../templates/callers/merge-train-release.yml.tmpl) as
  `.github/workflows/merge-train-release.yml`, or name your file in the input
  `release_workflow` of the train. If your train file is not called
  `merge-train.yml`, name it in the input `train_workflow` of the release call.
  Grant `actions: write` to the train caller.
  Move `release_runner` and `release_max_parallel` from the train call to the
  release call, where the first one is called `runner`
  ([ADR-0098](adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)).
- **Rights of the merge train App.** The train asks for more rights than its
  first commits did: Actions, Issues and Commit statuses came later. Compare
  your App with [apps/merge-train.json](../apps/merge-train.json), change its
  settings, and accept the request on every installation. An account that has
  not accepted a right the run needs is skipped, and the run fails
  ([ADR-0059](adr/0059-the-merge-train-skips-an-installation-without-its-rights.md)).
- **Merge train and generated files.** The train accepts generated files only
  from the workflows named in `regenerate_workflows`. Set this input,
  with full paths, if yours is not `.github/workflows/regenerate.yml` or
  `.github/workflows/generated-files.yml`
  ([ADR-0130](adr/0130-the-train-checks-the-artifact-producer.md)).
- **Required-checks tail on gating callers.** Rendering `licence.yml.tmpl`,
  `secret-scan.yml.tmpl`, `sign-off.yml.tmpl` and `workflow-check.yml.tmpl`
  now requires `[RequiredChecks]` in `context.toml`. Each rendered caller adds
  a `required-checks` job that grants `contents: read`, `checks: read`,
  `actions: read` and `statuses: write`
  ([ADR-0108](adr/0108-a-reusable-workflow-judges-the-required-checks.md)).

## Reading a release back

A published release is verified the way a stranger does it: with no login,
no token and an empty home folder
([ADR-0014](adr/0014-release-read-back-without-credentials.md)):

```sh
python3 tools/readback.py verify --params release.toml --tag v1.2.3
```

Before a release exists on the forge, a release workflow can read its own
build files back from a local folder before creating the draft release
([ADR-0033](adr/0033-read-back-of-local-files-before-the-draft.md)):

```sh
python3 tools/readback.py verify --params release.toml --tag v1.2.3 --local dist/
```

The tool needs Python 3.12, `git` and `cosign` (read with v2.6.3) and
nothing else from this repository than `tools/readback.py` and
`tools/stranger.py`. A repository writes one parameter file and no script:

```toml
repository = "owner/name"
signer = ".github/workflows/release.yml"      # the workflow that signs
other_workflows = [".github/workflows/ci.yml"]  # must not pass in its place
unverified = ["notes-{version}.txt"]           # assets nothing here verifies
images = ["ghcr.io/owner/name:{version}"]

[blobs]
checksums = "checksums.txt"
signature = "checksums.txt.sigstore.json"
```

A file names `blobs`, `images` or both; `{tag}` is the tag and `{version}`
the tag without a leading `v`. `python3 tools/readback.py check --params
release.toml` reads the file and makes no request.

- **Blobs.** The release holds exactly the checksums, their signature, the
  listed files and the files declared `unverified`. A file that is declared
  `unverified` and listed in the checksums fails: the declaration is out of
  date and has to go. Each listed file matches
  its digest, the signature verifies the checksums, and for each listed file
  the forge serves a provenance attestation that verifies it.
- **Images.** The signature verifies the reference, and the provenance
  attestation verifies the image by the digest the signature named.
- **Identity.** Every signature and attestation must come from the `signer`
  workflow of the repository, run on the tag, at the commit `git ls-remote`
  gives for the tag.
- **Controls.** Each accepted check is asked again with one expectation
  changed (another tag, the branch `main`, another repository, another
  commit, another issuer, another workflow, an altered file), and each of
  those calls must be refused. A control that gets no answer fails.

The lines read `PASS accept`, `PASS refuse`, `FAIL ...` and `NOTE ...`. Exit
code 0 means every line passed, 1 that a check failed or a control was
accepted, 3 that the parameters, the tag or an answer of the forge could not
be read. The forge's API answers 60 requests an hour per address without
credentials; a release costs one request and one more for each attestation
the listed files need. The parameter files of the releases the tool was
accepted on are kept in `tests/fixtures/readback/`.
