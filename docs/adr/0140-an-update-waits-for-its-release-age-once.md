<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0140: An update waits for its release age once

- **Status**: Accepted (amends
  [ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md)
  and [ADR-0076](0076-train-holds-on-a-required-status.md))
- **Date**: 2026-12-24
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

- an `extends` entry other than the shared preset and nine built-in presets of
  Renovate, by their full names. Each of the nine was read in Renovate 45.51.4
  with all it extends;
  [`tests/update_age_table.json`](../../tests/update_age_table.json) names its
  line. Another name for the same preset, an entry with an argument and
  `config:best-practices` are not on the list. The last one gives some updates
  of npm no age;
- a `minimumReleaseAge` shorter than `min_age_days`, zero included, or in a form
  the reader does not know;
- a `minimumReleaseAgeBehaviour` other than `timestamp-required`: Renovate then
  passes a release without a date at once;
- `stabilityDays`, `unpublishSafe`, `ignorePresets`, `statusCheckNames` or
  `statusCheckWhen`.

Nor does it where `renovate.json` leaves a package without a wait. A part
without one passes at once, so in a group it gets the success of the others:

- it sets `minimumReleaseAge` to `null`, in any block such as `major` or `npm`.
  Three rules may: one whose `matchPackageNames` are own projects by the shared
  preset, one for the engine pin alone, and one for lock file maintenance alone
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
  since a re-pushed tag restarts it. It passes with its group.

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
- The train does not look for a change of the shared preset.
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
Renovate. The commit of a `uses:` line is not looked up: Renovate resolved it in
the repository the line names.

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
commits and the change. Behind own lines it reads the engine's history once for
each new commit and each changed `go.mod` once. The forge's REST description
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

- An own project with a pending or missing status lands. An own container image
  or npm package waits from the opening.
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
  golusoris/goenvoy with 43 took 47 reads. The train looks at the sweep's time
  budget once, before the first of them.
- The landing helper of the operations repository judges by the same module, and
  both tests read the same table of 186 settings, 68 changes and 45 rows of
  pushes, statuses and commits
  ([`tests/test_update_age.py`](../../tests/test_update_age.py)). What the train
  does with the answers stands in
  [`tests/test_merge_train.py`](../../tests/test_merge_train.py).
