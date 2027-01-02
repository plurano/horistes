<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Workflow behaviour and permissions

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

## Overview

Inputs, secrets, check names and hosts of each workflow are in the
[workflow tables of the README](../README.md#workflows).

| Workflow | What it does |
| :--- | :--- |
| `licence.yml` | checks that every file carries its licence information ([details](#licence-checks)) |
| `secret-scan.yml` | scans the full Git history with Gitleaks; exceptions name one finding and expire ([ADR-0055](adr/0055-a-shared-secret-scan-keeps-dated-exceptions.md)) |
| `osv-scan.yml` | scans pinned Python requirements for known vulnerabilities ([details](#python-dependency-scans)) |
| `sign-off.yml` | checks the sign-off and the tool credit of each pull-request commit ([ADR-0095](adr/0095-pull-requests-check-the-full-sign-off-ident.md)) |
| `workflow-check.yml` | lints workflows with actionlint and checks action pins with zizmor ([ADR-0057](adr/0057-a-shared-workflow-check.md)) |
| `scorecard.yml` | runs the OpenSSF Scorecard checks ([details](#scorecard)) |
| `draft-release.yml` | creates a draft release for a pushed tag ([details](#draft-releases)) |
| `release-please.yml` | proposes release pull requests and creates releases from Conventional Commits ([ADR-0056](adr/0056-release-please-and-the-commit-hook-are-shared.md)) |
| `hook-copy.yml` | checks a repository's copy of the shared commit-msg hook ([ADR-0056](adr/0056-release-please-and-the-commit-hook-are-shared.md)) |
| `merge-train.yml` | lands clean pull requests one at a time and updates the next one ([details](#merge-train)) |
| `merge-train-release.yml` | starts the releases that follow a merge train run ([ADR-0098](adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)) |

## Licence checks

The licence job reads the contents and takes no secret; the caller grants
`contents: read` and nothing else. On a draft pull request the job stops with
an error instead of running. `root` must be a plain relative path (letters,
digits, dot, underscore, hyphen, slash; no `..`); anything else stops the job
before the tool runs. A run with another `root` than `.` checks that folder
only: its check carries the folder in its name, so it never satisfies a
required `REUSE lint`, and its summary says that files outside it were not
checked ([ADR-0027](adr/0027-a-narrowed-licence-run-is-named-for-its-folder.md)).

## Python dependency scans

**OSV scans Python requirements only. Other lock formats in the repository
are not scanned.** Issue 315 tracks support for additional formats.

Render `templates/callers/osv-scan.yml.tmpl` and set `outside_hosts` to true.
In `lockfiles`, list every tracked `*requirements*.txt` and every tracked
`.txt` below a `requirements/` directory, including vendored files. The job
names missing paths. Use `requirements.txt:custom.txt` for other requirements
filenames. This override cannot repurpose a known lock filename.

Use UTF-8 without a byte order mark, LF line endings and distinct exact
public pins such as `demo[extra]==1.2`. Simple platform markers and continued
hashes are accepted. A backslash after an inline comment fails, because pip
joins the next line into the comment.
Local versions, coding declarations on the first two lines, includes,
options, URLs, paths and version ranges fail.

The job verifies the PyPI archive and prepares a temporary database for
the pinned names. It normalizes distribution names, adds equivalent
[PEP 440 spellings](https://packaging.python.org/en/latest/specifications/version-specifiers/#normalization)
and removes Git ranges where they can hide package ranges. The cache stays
unchanged. Planted certifi scans of one synthetic advisory check detection
and exception handling without reading the downloaded database. A package
range with a `limit` event fails, because the pinned matcher ignores it.

Before the real scan, each pin must match two test advisories in its own
file, one by listed version and one by range. Both scans check the full
inventory. This cannot prove upstream advisory completeness or the scanner’s
version comparisons inside a range.

For temporary exceptions, add one `[[IgnoredVulns]]` table per advisory in
`osv-scanner.toml`. Supply an `id`, a `reason` such as `category B: awaiting fix`
and an unquoted TOML date in `ignoreUntil`. This first inactive day must be
after today and within the MEL category limit. An exception can cover an
alias group. The job rejects `..` components in listed paths and rejects
exceptions if the text after the category prefix lacks a letter from A to Z
or contains a comma.
See [ADR-0118](adr/0118-a-shared-osv-scan-reads-lock-files-offline-with-dated-exceptions.md).

## Scorecard

The scorecard job passes whatever it finds and takes no secret. The caller
grants `contents: read`, `security-events: write` and `id-token: write`. Two
of its hosts are asked with the repository's name, so a caller switches the
job on by the repository's visibility and never with a plain `true`, and the
caller is kept in a public repository only. A run that analyses nothing
fails: with `outside_hosts` false, `<calling job> / Analysis` is a failed job
with the reason in its text, because a skipped analysis would read as a pass
([ADR-0026](adr/0026-a-call-that-analyses-nothing-fails.md)). A caller that passes `true` for
either input in a repository that is not public gets a failed check,
`<calling job> / Public repository`, with the reason in its text, and the
analysis does not start
([ADR-0015](adr/0015-refusal-outside-a-public-repository-is-a-failed-job.md)).
The runner is no input: the Scorecard
service takes a published result only from a job whose label is written out,
and `make check-scorecard` holds the file to that and the service's other
rules.

## Draft releases

The draft release workflow creates a draft release on a pushed tag from an
artifact holding the release files. The caller grants `contents: write` and
calls the workflow on tag push. `artifact` defaults to `release-files` and must
be a plain name; anything with slashes, spaces, leading hyphens or shell
metacharacters stops the job before files are fetched. When the tag contains a
hyphen, the release is created with `--prerelease`
([ADR-0052](adr/0052-the-draft-release-job-is-shared.md)):

```yaml
  draft:
    name: Draft release
    needs: [build, verify]
    permissions:
      contents: write
    uses: plurano/horistes/.github/workflows/draft-release.yml@<commit> # <release tag>
    with:
      artifact: release-files
```

Pin the full commit of a release and write its tag as the comment, with nothing
else after it, so the update bot moves the pin. `pins.py check` in the shared
workflow check refuses a pin without such a comment (ADR-0075). It also accepts
`# main` for a commit on main's history.

## Merge train

The merge train runs from one caller in the fleet's operations repository
and sweeps every repository the merge-train app is installed on; the
repositories it serves keep no caller and no secret. The app's key is the
secret `MERGE_TRAIN_APP_KEY` of the environment `merge-train` there, which
only the branch main may use. The key must be RSA with at least 2048 bits,
and the train refuses a shorter one before any call. `check_app_key` in
tools/merge_train.py enforces this and refuses a non-RSA key too, verified by
the key tests in tests/test_merge_train.py. For each repository the
job mints a token limited to that repository, with `contents: write`,
`pull_requests: write`, `workflows: write`, `actions: write` where granted
(else `actions: read`) and `checks: read`, and revokes
it when the repository is done; only when an issue is to be closed, a
second token for that repository carries `issues: write` alone.
When a hold releases drafts, `ready_batch` (default 1, whole number 1–100)
caps the `READY` writes in a repository per sweep to `ready_batch` minus the
repository's queued workflow runs. A first-attempt run of a `workflow_dispatch`,
`push` or `dynamic` event that is idle for more than six hours stops counting
only when the jobs API confirms zero jobs and a fresh read of the run still
shows a queued first attempt, idle for more than six hours. When one of these
reads fails or gives no usable answer, or the run list shows an unusable ID,
attempt or time, the run still counts and the sweep goes on. The train checks
one run at a time, and only while a release has no free slot and the runs left
to check could still open one. In the last five minutes of the sweep budget no
such read starts, to leave time for the run cancels on held drafts. When a
repository has such drafts, or open pull requests past the list, and the
installation may cancel runs, its review reads end at that point at the
latest, or when half of the time left is used if that is later. A read that
started before is given up at that point, in whatever part of the answer it
is. Only the start of a request, before the answer, can take longer: the name
lookup has no limit here, and connecting to each address of the host, the TLS
handshake and sending each get the time that was left at the start. So the time
for the run cancels is not guaranteed. The summary names each run that left the
count or could not be verified, also when the repository is refused later in
the sweep. This accounting step never cancels a run. The separate
cancellation rule still applies to not-started runs
on held drafts
([ADR-0106](adr/0106-the-train-cancels-queued-runs-on-a-held-draft.md),
[ADR-0137](adr/0137-queued-runs-without-jobs-leave-the-release-count.md),
[ADR-0138](adr/0138-a-review-section-without-a-thread-holds-the-train.md)).
GITHUB_TOKEN gets `actions: write` only, to dispatch the release caller from the
train job that already holds the app key. A run lands at most one pull request per
repository: the oldest the forge reports CLEAN, through the merge call with
the head commit it read, so a red or blocked pull request is refused by the
forge itself and the app has no bypass. With none CLEAN and no armed one in
flight, it arms auto-merge on the oldest BEHIND pull request whose checks are
not red and merges the default branch into it; an armed pull request that is
BEHIND is updated first. Without `required_status` it updates no pull request
it has not armed. With it, the train arms none: it updates a BEHIND pull request
whose status is SUCCESS without arming it, disarming an armed one first, and
lands it itself once it is CLEAN (decision record 0076). Where the repository
allows no auto-merge, the train leaves an unarmed BEHIND pull request as it is,
even when its status is SUCCESS. It updates none where a ruleset on the default
branch demands linear history (decision record 0044). A red pull request whose red
runs failed only at the draft step gets a fresh event instead, a label added
and removed (a re-run would replay the draft payload). It then closes the open
issues that its recent merges name as closed, which the forge leaves open when
the app merges. It skips landing for drafts, forks, other bases, hold labels,
release branches (`release-please--`, a release is a person's act), dependency
updates younger than the minimum age and archived repositories. After the
sweep, the train job starts the separate [release caller](../templates/callers/merge-train-release.yml.tmpl)
by `workflow_dispatch` with its run id only for a nonempty release list; an empty list
uploads and dispatches nothing. The plan checks that train run before starting
release-please in its own workflow run with release creation and release pull request updates
split into separate steps: a repository that writes its own release skips
release creation and has its labels moved once the tag is on the merge commit,
while a pre-existing release is verified
([ADR-0031](adr/0031-the-merge-train-app-runs-release-please.md),
[ADR-0040](adr/0040-the-merge-train-leaves-a-release-to-its-writer.md)).
Its `runner` input can select a separate runner set. Queued release legs cannot hold
the train; each repository releases one leg at a time across runs
([ADR-0098](adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)).
Add both callers when migrating; remove `release_runner` and `release_max_parallel`
from the train call and configure the release call instead. The release caller
uses `workflow_dispatch` with a required string `train_run_id` input and grants
`actions: read` to read the train run and artifact; a person with write access may
dispatch it by hand with a train run id, and its release legs use the app token
limited to each repository.
Set `release_age_repositories` to a space-separated list of repositories to
measure dependency age from the proposed releases. The train reads the root
`Cargo.lock` at the merge base and proposed head and verifies the name, version,
checksum and publication time of each changed crate against crates.io. A mixed
or unsupported change, yanked crate, unavailable record or fresh release holds
the update. The train checks the exact head again after it changes. Other
repositories keep their current age policy.

### Regenerate files during review

Set `hold_labels` to the comma-separated labels that block landing. Include
the review labels you use, for example
`hold,do-not-merge,planted,ai-review-open,ai-review-pending`.
The optional `review_labels` input defaults to `ai-review-open,ai-review-pending`.
A name outside `hold_labels` has no effect. Each list takes one line of up to
4096 characters.

The train can commit regenerated files to a dependency update while it waits
for review. It must have read all labels, and `review_labels` must name every
hold label on the update. Security and session holds block regeneration even
when `review_labels` names them. Set `review_labels`
to an empty string to make every hold block regeneration
([ADR-0158](adr/0158-a-review-label-does-not-stop-regeneration.md)).

### Hold whole repositories

Set `held_repositories` to skip all writes and releases in a repository,
for example `held_repositories: example-org/parked`. The sweep mints no
token for that repository. It leaves even armed pull requests alone.
The summary lists current names on one `Held by the caller:` line.
These repositories do not count toward the account totals.

Supply up to 50 whitespace-separated `owner/name` entries. Repeats count.
The default is empty. If a caller reads the list from another source, pass
`none` alone for a successful empty read. If the read fails, pass an invalid
word such as `unread` to stop the whole run. An invalid entry, `none` mixed
with names, or a 51st entry fails the run before the first token request.

Names match without regard to case and follow moves as for `release_off`.
A 404 holds nothing in that installation. An entry with no match across
readable installations gets one warning. Any other lookup failure holds the
whole affected installation for this run. The summary names the entry and
reason. Holds and warnings do not fail the run
([ADR-0154](adr/0154-a-caller-holds-whole-repositories.md)).

### Release exclusions

The `release_off` input accepts at most 50 space-separated `owner/name` entries.
Opt-outs follow repository transfers and renames through forge metadata; the
summary names each opted-out repository by its current full name. Once another
repository takes a moved repository's former name, the forge drops the redirect
and an entry under that name matches the new repository, so callers rename the
entry to the current full name before the former name is reused. A 404 for an
entry is not a resolution failure: the entry matches nothing, release runs
continue and no warning is written. If resolution fails for any other reason,
including a spent sweep budget before a lookup, that installation receives no
release runs for this sweep and the summary warns with the entry and reason
([ADR-0100](adr/0100-release-off-follows-a-moved-repository.md)).
A push trigger counts only when its branch and tag filters admit the default
branch ([ADR-0088](adr/0088-a-push-trigger-counts-only-for-the-default-branch.md)).
The app is one public app installed on every account
of the fleet; its rights are in `apps/merge-train.json`, and a test holds them
equal to what the train asks the forge for.

### Text that stays on the release pull request

release-please writes the whole body of its pull request. When the body on the
forge differs from the text it generates, it pushes the branch again and
replaces the body. Text added by hand is lost, and the push starts every check
again. Text that must stay belongs in `release-please-config.json`:

```json
{
  "pull-request-footer": "Relates to #1\n\nThis pull request was generated by release-please."
}
```

A repository whose checks ask for an issue reference on each pull request names
its tracking issue there. Use a word that closes nothing: a closing word would
close the issue when the release lands. `extra-label` sets labels, but only when
the pull request is opened. release-please has no setting for a milestone.

A check that lets the release pull request pass without this metadata compares
its author with the login of the release app and its branch with
`release-please--branches--`. Keep the login in one organisation variable, so a
change of the app is one edit, and let an unset variable exempt nothing.

### Dead addresses in release notes

The description of the merged release pull request becomes the release. Before
that, `release-please.yml` and `merge-train-release.yml` run
`tools/release_links.py check`. The job fails, and no release is created, when
the notes hold one of these:

- a compare range with one end missing, or whose base is no tag, branch or commit
  of the repository
- an address of a repository that is gone or has a new name
- an address of a file or folder in a repository that names neither there, or an
  image address in a repository that shows no file
- an address of the forge with a relative step such as `../`, or a repository
  address with more path behind `.git`

It also fails when an answer of the forge cannot be read, or when the look-ups of
one run reach their limit in number or time. To repair a finding, edit the description of
the merged pull request and run the job again. On an open release pull request
the same finding is only a warning. The check reads the description as the forge
renders it, so only what a reader can follow or see counts. Before it calls an
address dead, it opens the page without a token, and an address that opens is
not dead; an image has to open as a file. Three findings stay although the page
may open: an old repository name, a relative step and a path behind `.git`.
Signer identities, addresses on other hosts and links without a leading slash
are left alone, and so are pages of the forge that belong to no repository. A
private repository the release app cannot read counts as gone, and so does an
old branch name in a private repository. A file at the tag of the new release is
looked up on the default branch when the notes hold the compare address of that
release.

Of a badge, a file of a release, a commit, an issue or a pull request the check
judges the repository only: a wrong repository stops the release, a wrong number
or file name does not. The same holds for attachments and wiki images under the
address of a repository. Notes that release-please moved into a file, because
the description was too long, are not judged. The check finds the pull requests
by the label `autorelease: pending`, so a repository that sets its own `label`
for release-please is not covered. A link to the forge in a form the check
does not know, such as a compare address without a range or with a base in
another repository, is printed as `not checked` and does not stop the release
([ADR-0159](adr/0159-release-notes-are-judged-before-they-are-published.md)).

### Review bots and dependency updates

When `review_bots` lists comma-separated reviewer logins, an eligible pull request
needs a completed review on its current head from at least one listed reviewer.
Logins are case-insensitive and may end in `[bot]`. Head evidence may be a completed
formal review naming the full head commit, a summary carrying a reviewed range
ending at that full head, or a completed pause summary from a listed reviewer
carrying only pause notices whose block names the full head commit as last
reviewed. Empty is the default and turns off only the zero-review hold; the sweep
summary names that state. Repositories without a review bot can keep it empty.
Incomplete-review notices and unanswered findings still hold independently
([ADR-0092](adr/0092-the-train-requires-a-completed-review-on-the-head.md)).

The dependency review exemption requires a bot PR author and a complete read of
every commit author as a bot, up to 50 commits. A person commit or an unreadable
author history applies the full review rules. A paused review holds across later
pushes until the same reviewer covers the head with a completed formal review of
the head, a reviewed range ending at the head, or a later pause summary naming
the full head as last reviewed commit
([ADR-0093](adr/0093-a-person-commit-ends-the-dependency-exemption.md)).

Review settling holds a pull request while a `COMMENTED` or `CHANGES_REQUESTED`
head review that is not a response is at or after the last push or response
([ADR-0067](adr/0067-the-train-settles-reviews-before-landing.md)).
On a person's pull request, reviews by the author are responses and reviews by
anyone else can hold. On an app pull request, only a person's approval, or a
person's `COMMENTED` review with an empty body whose comments are all fetched
thread replies, is a response; any other review can hold
([ADR-0081](adr/0081-a-person-review-answers-an-app-pull-request.md)).
Every such review counts, including a bot follow-up that only replies inside a
thread the author already resolved and raises nothing new. The review settling rule
reads no thread state, and the forge's GraphQL API gives no time at which a
thread was resolved, so the train cannot tell such a follow-up from a new
finding. The sweep summary then shows `review settle: review at <time> on head,
last response at <time>`. To clear it, on a person's pull request the author
posts one closing reply in that thread on the same head, with no new claim,
question or mention, so the bot has nothing to answer; on an app pull request a
person posts that reply with the same constraints, and it must arrive as a
`COMMENTED` review with an empty body whose comments are all thread replies the
train query fetched in full (`_thread_replies_only` in `tools/review_state.py`).
The reply moves the last response past the follow-up; a
further bot review on the head holds again.
`test_planted_review_settle_holds_unaddressed_review` and
`test_planted_review_settle_allows_after_reply` in `tests/test_merge_train.py`
cover both sides.

Review settling and the dependency exemption live in `tools/review_state.py`;
the generated rules import them to keep the workflow step below its script cap.
The rules that tell a hold of the train from a hold of a person live in
`tools/train_holds.py` for the same reason
([ADR-0148](adr/0148-the-train-lifts-only-holds-it-set.md)).
Every workflow run step has a conservative 4000-field guard
([ADR-0094](adr/0094-the-review-settle-rule-leaves-the-rules-step.md)).

The train hand-off and release-plan validation live in `tools/release_plan.py`
([ADR-0098](adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)).
Release settings and label handling live in `tools/release_labels.py`, checked
out from the workflow's own commit to keep the release step below the same cap
([ADR-0096](adr/0096-the-release-labels-module-leaves-the-release-step.md)).

### Review holds in the merge queue

The train never lands, arms or queues a pull request with an incomplete
review and turns off its auto-merge. Bot dependency updates stay outside this
rule ([ADR-0090](adr/0090-the-train-holds-on-an-incomplete-review.md)).
If someone already queued the pull request, the train
leaves it there when only review limits, allowances or quotas remain.
The head must still pass the landing checks and any required reviewer
check. All review bodies and threads must be readable, with no unanswered
bot finding, standing change request by a person or open thread. A thread
read that only the time limit ends leaves the entry for the next pass. A merge
state the forge still computes is read again and, while undecided, leaves the
entry too ([ADR-0162](adr/0162-an-undecided-merge-state-keeps-a-queue-entry.md)).
A pause
or a review in progress prevents this exception. The summary names the notice beside `left in the queue`.

On a pull request of a person without write access, another person with write
access can answer a bot's review for them
([ADR-0160](adr/0160-maintainer-replies-count-on-contributor-pull-requests.md)).
One comment names the review, as in `pullrequestreview-123`, and the full
40-digit head commit. The reply counts only for a commit it names.
The train does not judge the meaning of the words, so name only the commit you
checked. A person's change request still holds.

On every pull request whose reviews the train reads, a person's change request
holds until that person approves or the request is dismissed. A push does not
lift it.

Write both at the top of the comment, in plain words and without indentation.
Put quotations, footnotes, code, links, tables and HTML in paragraphs below,
because the train does not read everything after such marks. `_own_words` and `_mark_start`
in `tools/merge_train.py` hold the exact rule.

The form `review ID 123` from the train's own comment counts as well, also in a
reply of the author, when the same reply names the full head commit.

After the forge confirms a removal, the train tries to explain why on the
pull request, once per head and reason. With Actions write and time left it
cancels queued and running workflows among the first 100 of that merge group.
The report names a failed comment and the first refused cancel. See [ADR-0157](adr/0157-a-limit-notice-leaves-a-queue-entry-alone.md).

### Session activity

The train skips the session hold and releases the labels it set when the default
branch accepts heads that are behind. It needs a complete rules page with
every required status checks rule set to non-strict, no `BEHIND` pull request
seen against that base, and a branch read that rules out classic protection.
This applies even when more pull requests remain unread. The security hold
and `ready_batch` still apply. A failed branch read appears in the summary
([ADR-0155](adr/0155-the-session-hold-asks-whether-the-base-demands-freshness.md)).

On a strict or unknown base, the following rules apply.

When `session_authors` lists comma-separated logins, non-security dependency
updates become drafts labelled `merge-train: session hold` while a matching
session pull request is ready to land, BEHIND, or BLOCKED while a workflow run
on its head is pending. A session that still needs a review, or is superseded
the way the train's verdict reads it, does not wait; neither does one in an
accepted merge state whose configured `required_status` is missing or failing,
while a BEHIND or pending session still waits. The session rule does not read thread
state, so a session blocked by an unresolved conversation still waits while a
run is pending, within the bound below. The hold is off by default. It releases when
no session waits or the update's first hold reaches `session_hold_hours`
(default 4, whole hours 1–48); an update that reaches the bound is never
session-held again. A managed hold label keeps an update from landing even when
a person marks it ready. If the train set the label, the next run drafts the
update again while the reason for the hold lasts. The train lifts
`merge-train: security hold` and `merge-train: session hold`, and redrafts a
readied update, only when the train itself set that label on a dependency
branch of the repository. It marks a held draft ready only when the train itself
converted it to a draft. The account that opened the update does not count,
because an update bot can run with a personal token. A hold set by a person or
another bot stays until a person lifts it, and the summary says why the hold was
kept on the pull requests it plans holds for. The train looks back over the
newest 500 label and draft events of a held update, for at most 20 updates of a
repository in one run; a hold set before those stays too ([ADR-0148](adr/0148-the-train-lifts-only-holds-it-set.md)). Full query pages
fail closed: 30 check suites count as pending if the train cannot read the rest
([ADR-0161](adr/0161-the-train-reads-every-check-suite-of-a-head.md)), more than
100 open pull requests keep the hold within the bound, and 20 label events
without the session event release the update. The train job runs one at a time per app client. Security
updates keep landing, and a draft stays a draft until both managed holds are
gone
([ADR-0079](adr/0079-dependency-updates-wait-while-a-session-pull-request-lands.md)).
To turn the hold off, clear `session_authors` and keep the train enabled until
a run has removed every `merge-train: session hold` label it set itself; a train
without the hold, such as an older pin, does not release those drafts. Where the
summary says `hold kept`, a person removes the label and marks the draft ready.

### Forge failures

The train outlasts short forge faults (decision record 0080). A read (GET, and
every GraphQL read) is tried up to three times when the forge answers 502, 503
or 504, drops the connection or cuts the body short; a write runs once and a
500 stays a refusal. The read of open pull requests first asks for smaller
pages, then makes its three attempts at the smallest size. If retries run out
before the forge has answered any page of an account's repository list or of a
repository's open pull requests, the train marks that entry **not read** and
warns. An outage after the first answer stays a refusal, also when the train
reads the first page again to settle a merge state. The sweep exits 0 unless
there is a refusal or the train lands nothing and more than half of the
attempted entries go unread.
Failure to list installations or look up the app's identity remains a refusal because
every account depends on those reads. A read failure that stops pull processing
or issue closure also counts as a refusal because a merge may already have
landed. Any refusal makes the sweep exit 1
([ADR-0126](adr/0126-an-unread-repository-leaves-the-sweep-green.md)). When a
refusal ends the run of a repository after its pull requests were listed, the
summary still shows the table of that repository. A note there names a write only
when the forge confirmed it
([ADR-0138](adr/0138-a-review-section-without-a-thread-holds-the-train.md)).
An answer in a shape the train does not expect is a refusal of that repository
too; it does not end the sweep.
A failed token revocation is a warning, since the token
expires within the hour. A merge or enqueue refused as not mergeable after
another merge moved the pull request is a note, and the next run serves its
new state. A failed
release pull request step gets one second attempt after 30 seconds.

### Required commit status

When `required_status` names a commit status context, the train requires that
context in state SUCCESS before it lands a pull request. Only then does the
query select `status { context(name: $status) { state } }` and the token carry
Commit statuses read; unset, both stay as before. While it is set the train
arms no pull request for auto-merge, disarms an armed one the status holds and
takes a held one out of the merge queue. A held dependency pull request still
gets its generated files. Opting in needs `statuses: read` in
`apps/merge-train.json` accepted by each installation, and a hard gate also
needs the context required, with the writer's app as its expected source, by a
ruleset or branch protection, and the writer reporting the context only as a
commit status on the head commit and, with a merge queue, on each merge-group
commit: the train's merge guards only the head commit, so
neither a status that changes after the train reads it nor auto-merge armed by
hand waits for the train. With a merge queue the forge judges the merge-group
commit, so a head status that changes after that commit passes may not stop
the landing, and the queue holds each pull request on its own only with its
"Only merge non-failing pull requests" setting on
([ADR-0076](adr/0076-train-holds-on-a-required-status.md)).
