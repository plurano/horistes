<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0151: An update waits for its release age once

- **Status**: Accepted (amends
  [ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md)
  and [ADR-0076](0076-train-holds-on-a-required-status.md))
- **Date**: 2026-12-24, third proof 2026-12-26
- **Authors**: Lusoris

## Context

Renovate holds an update until its release is three days old
([`default.json`](../../default.json), `minimumReleaseAge`) and reports that on
the head it proposes, as the commit status `renovate/stability-days`. The merge
train then waits `min_age_days` from the opening of the pull request
([ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md)).
An update proposed after its release was three days old therefore waited twice.
On 2026-12-24 the fleet's landing helper, which copies the train's rule, refused
12 updates with green checks for this second wait alone.

The preset also exempts own projects from the wait
([ADR-0054](0054-own-releases-skip-the-waiting-time.md),
[ADR-0132](0132-the-engine-pin-skips-the-waiting-time.md)). The train still held
them for three days.

## Decision

The opening time still decides, unless the forge proves that no release age is
left. The train then treats the update like an old one. Two proofs count, each
by itself ([`tools/update_age.py`](../../tools/update_age.py)):

- **Renovate let the head through.** Its status on the exact head is a success,
  under settings that ask for the full age everywhere.
- **The change moves own projects and nothing else**, line by line.

A missing, pending or unread status proves nothing, for any package. Neither
does a name in a title, a message or a configuration.

Both proofs count only for a head that Renovate's app pushed itself: the newest
row of the branch in the forge's log of pushes (`GET
/repos/{owner}/{repo}/activity`) names that app and leaves the branch at this
head. A job that may write contents can push a commit with Renovate's author
address, and Renovate then writes its success on that head. The forge also signs
a squash merge as `web-flow` for whatever author the merged commits carry.

### What a success says

The newest `renovate/stability-days` status of the head is a success, and
Renovate's app wrote it. A job of the pull request can run code of the new
package and may write statuses, so a status of any other account proves nothing.
The forge lists 100 statuses at once. A list that is full without this one says
nothing either.

Renovate writes the success once every part of the update has passed the wait
that its configuration asks for. So it proves only that wait. It proves nothing
to the train where `renovate.json` or the shared preset holds one of these, at
any depth:

- an `extends` entry other than the shared preset and ten built-in presets of
  Renovate, by their full names. Each of the ten was read in Renovate 45.51.4
  with all it extends;
  [`tests/update_age_table.json`](../../tests/update_age_table.json) names its
  line. One of them, `:timezone`, is taken with its argument too, a plain zone
  name such as `:timezone(Europe/Berlin)`: it fills the field `timezone`, which
  moves schedules and no age. Another name for the same preset, any other entry
  with an argument and `config:best-practices` are not on the list. The last one
  gives some updates of npm no age;
- a `minimumReleaseAge` shorter than `min_age_days`, zero included, or in a form
  the reader does not know;
- a `minimumReleaseAgeBehaviour` other than `timestamp-required`: Renovate then
  passes a release without a date at once;
- `stabilityDays`, `unpublishSafe`, `ignorePresets`, `statusCheckNames` or
  `statusCheckWhen`.

Nor does it where `renovate.json` leaves a package without a wait. A part
without one passes at once, so in a group it gets the success of the others:

- it sets `minimumReleaseAge` to `null`, in any block such as `major` or `npm`.
  Three rules may do so. The first names only projects the shared preset
  exempts for **every** listed datasource. Without an explicit datasource,
  a GitHub name can also name an outside image on Docker Hub. The second
  covers the engine pin alone. The third covers only lock file maintenance
  while nothing in the file sets `groupName`, `branchName` or `branchTopic`.
  Beside that they hold only settings that cannot bring in another package.
  `vulnerabilityAlerts` may too, since the train asks no age of a security
  update;
- it neither extends the shared preset nor sets an age at its top level.

One such setting is enough for the whole repository, because the forge does not
tell which rule let a release through. The preset itself waits three days, so a
caller with a longer `min_age_days` always counts from the opening.

A success covers the packages an update names. It says nothing of these:

- **Transitive packages.** When an update refreshes a lock file, packages below
  the updated one can come in at a version of any age. Renovate judges the
  direct upgrade alone. The train did not judge them before either; the second
  wait only gave them three more days.
- **Digests of container images.** The shared preset gives a new digest no age,
  since a re-pushed tag restarts it. An outside image digest therefore
  invalidates the status for the whole group. An own image digest can pass
  with a qualifying status.

### A head the fleet repaired

An update whose branch the fleet repaired is no longer pushed by Renovate, so
neither proof above applies, although its outside packages can be the same as
before. A third proof counts for such a head
(`taken_over_gap` in [`tools/taken_over_age.py`](../../tools/taken_over_age.py)). The
landing helper of the operations repository asks it. The train does not: it
holds no copy of the fleet's signing key, so such a head keeps waiting there.

Every commit of the pull request is proven by itself, in any order:

- the forge signed it for Renovate, and Renovate's app itself pushed it to the
  branch; or
- the fleet's signing key signed it. The caller checks the signature against the
  key git signs with; the module binds it to the commit. The name of an account
  proves nothing.

The newest push still leaves the branch at the judged head, and the forge lists
every commit (at most 100) and every changed file (under 300).

No free text is judged: a word list cannot tell every line that fetches a
package or names a version. Every file that differs from the base is of one of
these kinds, each proven by its structure. The proof normally accepts only modified
files. The exceptions are archive parts and the first configuration below.
Any other file keeps the wait. The report names the first one.

| File | What has to hold |
| :--- | :--- |
| `.github/workflows/*.yml` | only pin lines of own projects differ, in the forms of the table above |
| `CLAUDE.md`, `.codex/rules.md`, `.cursor/rules/hiss-invariants.mdc`, `.gemini/GEMINI.md`, `.github/copilot-instructions.md`, `.windsurfrules` | nothing beyond a change the forge shows whole: the engine compiles them from `AGENTS.md` and nothing runs them |
| `renovate.json` | the shared preset alone on first setup, or new or expanded rules that switch updates off |
| `.github/rulesets/*.json` | strict JSON with no doubled key; a ruleset declares no dependency |
| `.standards.yaml` | only its `exceptions` differ, read as YAML with no doubled key |
| the engine's devcontainer files | the engine's own, as below |

Tests, tools, documents, `go.mod`, requirements, lock files and vendored code are
not in the list, so a head that repairs one of them keeps the wait. That covers a
large part of the repairs; they wait their three days.

A new `renovate.json` can stand alone. It must be the only changed file.
The head content must match the added Git blob and contain exactly the
Renovate schema URL and an `extends` list with only `github>plurano/horistes`.
Duplicate fields, comments, other presets and overrides keep the wait.
This setup changes no package version.

A change of an existing `renovate.json` is compared value by value with the base. Every
setting outside `packageRules` is as it was, and so is every rule, in its order,
save two cases: a new rule that holds `enabled: false` with a description and
conditions on names, files, managers or datasources alone, and a rule with
`enabled: false` that is the same but for further entries in
`matchPackageNames`, none of which starts with `!`. An age that the same head
loosens therefore keeps the wait.

The devcontainer files are held to the engine at the one commit this pull request
pins it to, which is on the engine's default branch:

- `Dockerfile.praetor` equals the engine's own rendering at that commit, save the
  digest of the captured source, the copied parts and the archive's sum;
- the parts have that sum, and every file in the archive is the engine's file at
  that commit, byte for byte;
- the archive holds the whole source the engine captures: the module files, each
  Go file of every package that `cmd/standardsctl` reaches, and what those files
  embed;
- the digest line of the Dockerfile is the digest of exactly these files;
- `devcontainer.json` differs from its base only in the record of the bundle and
  in the engine's default options of the Go feature, read from its source.

The rule for the captured source repeats the engine's own
(`internal/devcontainer/bootstrap_closure.go`). A change of that rule in the
engine keeps the wait until the module follows. The engine's generator is not
run. The images and the linter in that Dockerfile are outside releases: they move
with the engine's release, which passed its own gates.

### Which settings count

The train reads `renovate.json` in the root of the repository at the tip of the
base branch as Renovate 45.51.4 does: JSON with comments and trailing commas, up
to 512 KB. Renovate stops at a file with single quotes, bare keys or a key that
stands twice in one object. A file that is missing or refused, or one with a
judged setting of another type, takes the proof.

Renovate wrote its status under the file of that time. If that one was looser, a
stricter one would let its successes land. So the newest commit of the base
branch that touches `renovate.json` has to be part of the head: Renovate builds
each head on the tip of the base branch. The train compares the commits and not
their dates, since a merged commit keeps its old date.

Three limits stay:

- Git leaves a merge out of a file's history when the result equals one side. A
  merge edited by hand to bring back the older file of a side branch is then not
  the newest change. A success from the time between could land. That takes the
  right to merge into the base branch, and a repository that only squashes has
  no such history.
- Renovate does not publish the effective preset revision in a status. The
  train checks the newest change of `default.json` on the preset repository's
  default branch. The forge must have committed it at least one hour before
  the push. Its contents at that exact commit must match the checkout used
  by the train. Missing evidence keeps the wait. This assumes a Renovate run
  does not keep an older preset for more than an hour.
- It does not see settings that Renovate's host or an organisation adds to every
  repository.

### What the content says

The pull request holds a single commit, its head, by Renovate's app and signed
by the forge itself (committer `web-flow`). Each file it changes is a known one,
the forge shows the whole change, and each old line stands against a new one of
the same form:

| Line | File | What may differ |
| :--- | :--- | :--- |
| `uses: OWNER/REPOSITORY[/path]@commit` | `.github/workflows/*.yml` | the 40 characters of the commit and the comment behind it |
| `PRAETOR_COMMIT` or `PRAETOR_REF` | `.github/workflows/*.yml` | the 40 characters; the new commit is on the default branch of the engine |
| `require` of a module | `go.mod` | the version; no `replace` in the file names the module |
| the sums of a module | `go.sum` | anything, for the modules moved in the `go.mod` beside it |

Which owners are own ones, and which of their repositories are forks that keep
the wait, stands in the rules of `default.json` alone. The train reads that file
at its own commit. The two keys of the engine pin are those its adoption gives
Renovate. For every moved workflow pin, including a `uses:` line, the train
requires the commit in the default branch history of the named repository.
Even an own project keeps the wait if that check fails.

Everything else waits: a package of npm, a container, a renamed, new, removed or
binary file, a file without a diff, a list of 300 files and any other line. A
`go.work` file with a `replace` is not looked at.

### Reading

The report names the cause of each proof that failed. An answer that cannot be
read is named as `release age not read` with the reason. Whatever a reader
raises keeps that one update waiting, and the sweep goes on to the next.

The train asks only for an update Renovate opened that the opening time holds.
It reads the newest push and the statuses, behind a success `renovate.json`, its
newest commit and one comparison, and where that proves nothing the first two
commits and the change. It also checks the latest preset change and its contents by commit. For own
projects it checks each new pin in the corresponding repository's history and
reads each changed `go.mod` once. The forge's REST description
asks for Contents, Pull requests and Commit statuses read, and for none of them
on a public repository. The token now carries Commit statuses read wherever the
installation has accepted it, also without `required_status`. Where it has not,
an outside update of a private repository keeps the old wait.

Repositories in `release_age_repositories` keep their own evidence
([`tools/cargo_release_age.py`](../../tools/cargo_release_age.py)).

### The train's own update of a head

A BEHIND update with a proven age is armed and then updated from the default
branch. That push is the train's, so the proof is gone in the next sweep, and
the report shows the update as held for its age again. The forge still lands it,
since it stays armed. An armed pull request whose checks run therefore holds the
train whatever its age says. Without that the train would arm and update a
second one beside it.

### Alternatives

- Judge the changed lines of tests, tools and `run` blocks for versions and names
  of package managers: rejected after a review. Of 52 planted outside changes, 33
  passed: a bare version number, a command written as a list, a program the word
  list lacks.
- Keep the wait for every update with devcontainer files: rejected. Each new pin
  of the engine that the fleet repairs carries them.
- Set `min_age_days` to 0: rejected. Updates of Dependabot, and updates Renovate
  opens before the release is old enough, would then wait for nothing.
- Let the name in the commit prove an own project: rejected after two reviews.
  An npm alias passed as an own project wherever no status stood against it.
- Take a missing status for Renovate's word that the package is exempt: rejected
  after a third review. A zero age, presets under other names and presets with
  arguments each made Renovate write none for an outside package, and there is
  no end to such ways.
- Take the package name from the table in the pull request body: rejected,
  because anyone who can edit the pull request can change it.
- Read the status in the pull request query: rejected. The query would fail for
  every installation that has not accepted `statuses: read`. None of the five
  read on 2026-12-24 had.

## Consequences

- An own project can land without a successful status when the content
  proof covers the change. Own container images and npm packages require a
  qualifying status or wait from the opening.
- An update the train has updated but not armed is held again, an own project's
  too, until Renovate rebases the branch or its opening is old enough.
- On 2026-12-25 eighteen of the fleet's 78 settings files take the proof from a
  success: eleven through a preset that is not on the list, five of these
  through one with an argument, four through `timestamp-optional` and three
  through packages without an age. Outside packages there keep the wait from the
  opening.
- After a change of `renovate.json` the open outside updates of that repository
  keep the wait until Renovate rebuilds their heads or their opening is old
  enough.
- Where Renovate runs with a person's account instead of the app, its pushes
  cannot be told from that person's. Every update there keeps the old wait.
- A group of many Go modules costs one read for each `go.mod`; one of
  golusoris/goenvoy with 43 took 47 reads. Each read and retry shares the same
  absolute sweep deadline. Once it expires the train keeps the wait.
- The landing helper uses the same Renovate policy as the train. Its separate
  signed-branch module runs only in the landing helper. Both test suites
  read the same table of expected results
  ([`tests/test_update_age.py`](../../tests/test_update_age.py)). What the train
  does with the answers stands in
  [`tests/test_merge_train.py`](../../tests/test_merge_train.py).
