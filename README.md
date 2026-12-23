# Horistes

<!-- praetor:readme-governance:start -->
[![HISS Adopted][praetor-hiss-badge]][praetor-hiss-agents]

Praetor manages this repository's declared governance policy. This managed
block records adoption state; it is not a verification certificate.

**Verification**: `make verify-all` runs the repository's configured
verification cascade.

**HISS Audit**: `praetorctl audit` enforces policy, generated-surface
integrity, and the debt ratchet.

**Context Sync**: `praetorctl compile-context --verify` verifies every
generated agent context against `AGENTS.md`.

**Debt Baseline**: `.standards-baseline.json` anchors the debt ratchet at
0 recorded infractions; audit forbids growth.

[praetor-hiss-badge]: https://img.shields.io/badge/Standards-HISS%20Adopted-blue
[praetor-hiss-agents]: https://github.com/plurano/horistes/blob/HEAD/AGENTS.md
<!-- praetor:readme-governance:end -->

Reusable workflows and templates for the repositories of the Plurano framework
family: the jobs
every repository runs (build, test, lint, security scans, release, landing) are
kept once here and called from thin callers, instead of each repository keeping
its own copy.

**Community:** [Discord](https://discord.gg/xrNmh56vb7)

## Name

Greek *horistes*, the boundary commissioner who fixes limits. Pronounced
ho-RIS-tees.

The repository is `plurano/horistes`. The name is final with the change of
visibility ([ADR-0024](docs/adr/0024-public-before-the-first-release.md)):
callers and preset references carry it, and the forge does not redirect a
call after a rename ([ADR-0023](docs/adr/0023-the-name-is-horistes.md)).
Records written before 2026-10-12 keep the working name `shared-ci`.

## Status

Public; nothing is released yet. The repository has its own gate and the
checks every workflow added here must pass. The first reusable workflow is the
licence check; this repository is its first caller and no longer keeps a
licence job of its own. The second is the scorecard run; this repository is
its first caller (`.github/workflows/scorecard-check.yml`), and other public
repositories can call it. The caller a consumer keeps exists as a template for
both. The scorecard caller can be started by hand.

Consumers call this repository directly; no copy per owner is built. Its name
is chosen. It turned public once its history was shown to hold no private
content; the first release, 0.1.0, is proposed by release-please through the
merge train; a person merges that release pull request once
[milestone 0.1.0](https://github.com/plurano/horistes/milestone/1) closes,
and the train then creates the release. As the repository is public,
public repositories can call it before that release; until then a caller
pins a full commit of the default branch
([ADR-0022](docs/adr/0022-public-consumers-call-this-repository-directly.md),
[ADR-0024](docs/adr/0024-public-before-the-first-release.md),
[ADR-0069](docs/adr/0069-the-first-release-is-0-1-0-from-release-please.md)).

## Workflows

| File | Purpose | Inputs | Check | Hosts beyond the forge |
| :--- | :--- | :--- | :--- | :--- |
| `.github/workflows/licence.yml` | every file carries its licence information (`reuse lint`) | `runner` (Linux label, default `ubuntu-26.04`, the newest working image; the lint step is a container action and fails on a non-Linux runner); `root` (directory checked as the project root, default `.`) | `<calling job> / REUSE lint`; with another `root`, `<calling job> / REUSE lint (<root>)` ([ADR-0027](docs/adr/0027-a-narrowed-licence-run-is-named-for-its-folder.md)) | `docker.io` until 2026-12-31 ([ADR-0005](docs/adr/0005-host-exception-with-an-end.md)); the image is named by digest ([ADR-0008](docs/adr/0008-licence-tool-image-by-digest.md)) |
| `.github/workflows/secret-scan.yml` | scan of the caller's full history with Gitleaks on fingerprint-scoped exceptions that expire (`.gitleaksignore`), self-tested on planted keys first ([ADR-0055](docs/adr/0055-a-shared-secret-scan-keeps-dated-exceptions.md)) | `runner` (label, default `ubuntu-26.04`, the newest working image) | `<calling job> / Secret scan` | none |
| `.github/workflows/osv-scan.yml` | offline scan of pinned Python requirements only. Other lock formats are outside the scan ([ADR-0118](docs/adr/0118-a-shared-osv-scan-reads-lock-files-offline-with-dated-exceptions.md)) | `lockfiles` (required JSON array of paths, with `requirements.txt:` as the only parser prefix), `config` (default `osv-scanner.toml`), `outside_hosts` (boolean, default false, which fails the run), `runner` (Linux amd64 label, default `ubuntu-26.04`) | `<calling job> / OSV scan` | with `outside_hosts`, `osv-vulnerabilities.storage.googleapis.com` |
| `.github/workflows/sign-off.yml` | checks each pull-request commit for tool credit and matches sign-offs to the author's name and email. Bot and clean merge exemptions apply only to sign-offs ([ADR-0095](docs/adr/0095-pull-requests-check-the-full-sign-off-ident.md), [ADR-0129](docs/adr/0129-the-pull-request-range-judges-credit.md)) | `runner` (label, default `ubuntu-26.04`) | `<calling job> / Sign-off` | none |
| `.github/workflows/workflow-check.yml` | lint of the caller's workflows with actionlint and pin check of outside actions and called workflows with zizmor ([ADR-0057](docs/adr/0057-a-shared-workflow-check.md)) | `runner` (label, default `ubuntu-26.04`, the newest working image) | `<calling job> / Workflow check` | `pypi.org`, `files.pythonhosted.org` until 2027-01-20 ([ADR-0005](docs/adr/0005-host-exception-with-an-end.md), [ADR-0057](docs/adr/0057-a-shared-workflow-check.md)); the zizmor and PyYAML wheels are hash-pinned |
| `.github/workflows/scorecard.yml` | the supply-chain checks of the OpenSSF Scorecard action, reported to code scanning and kept as the artifact `scorecard-result` | `outside_hosts` (boolean, default false: the run fails, [ADR-0026](docs/adr/0026-a-call-that-analyses-nothing-fails.md)); `publish` (boolean, default false). The repository's own caller and the consumer template enable both inputs for public repositories, publishing the result under the caller's name ([ADR-0115](docs/adr/0115-scorecard-callers-publish-by-visibility.md)) | `<calling job> / Public repository`, `<calling job> / Analysis`; with `outside_hosts` false, `Analysis` is the failed refusal and the analysis job reports as `Analysis (not started)` | with `outside_hosts`: `www.bestpractices.dev`, `api.deps.dev`, `api.osv.dev`, `oss-fuzz-build-logs.storage.googleapis.com`; with `publish`: `api.scorecard.dev`, `fulcio.sigstore.dev`, `rekor.sigstore.dev`, `tuf-repo-cdn.sigstore.dev` ([ADR-0013](docs/adr/0013-scorecard-behind-a-switch.md)) |
| `.github/workflows/draft-release.yml` | creates a draft release for a pushed tag from an artifact holding the release files | `runner` (label, default `ubuntu-26.04`); `artifact` (name of the artifact holding the files, default `release-files`) | `<calling job> / Store the files in a draft release` | none |
| `.github/workflows/release-please.yml` | proposes release pull requests and creates forge releases from Conventional Commits through a GitHub App token ([ADR-0056](docs/adr/0056-release-please-and-the-commit-hook-are-shared.md)); the release commit is written by the app, so the caller's config sets a top-level `signoff` to the app bot's commit address (`<app-slug>[bot] <<user id>+<app-slug>[bot]@users.noreply.github.com>`), else a commit-message check that requires `Signed-off-by` refuses the release pull request; the workflow output `prs_created` is "true" when a release pull request was opened or updated | `runner` (label, default `ubuntu-26.04`); `app_client_id` (required); `config_file` (default `release-please-config.json`); `manifest_file` (default `.release-please-manifest.json`); `issues_permission` (default `write`; an empty string asks for no issues scope, for a release app installed without it, [ADR-0123](docs/adr/0123-a-release-please-caller-sets-the-issues-scope-and-reads-prs-created.md)); secret `app_private_key` (required) | `<calling job> / Release please`, never a check of a pull request | none |
| `.github/workflows/hook-copy.yml` | verifies that the caller's copy of the commit-msg hook files matches the repository source at the pinned commit and passes its test suite ([ADR-0056](docs/adr/0056-release-please-and-the-commit-hook-are-shared.md)) | `runner` (label, default `ubuntu-26.04`); `hooks_path` (default `.config/hooks`) | `<calling job> / Hook copy` | none |
| `.github/workflows/merge-train.yml` | in every repository the merge-train app is installed on, lands one clean pull request (through the merge queue where the default branch has one) or updates the next one by merge ([ADR-0029](docs/adr/0029-a-forge-app-drives-the-merge-train.md), [ADR-0034](docs/adr/0034-the-merge-train-queues-where-the-branch-has-a-merge-queue.md), [ADR-0037](docs/adr/0037-the-merge-train-writes-the-squash-message.md), [ADR-0039](docs/adr/0039-the-merge-train-closes-the-issues-its-merges-name.md), [ADR-0040](docs/adr/0040-the-merge-train-leaves-a-release-to-its-writer.md), [ADR-0041](docs/adr/0041-the-merge-train-refreshes-a-draft-stopped-pull-request.md), [ADR-0062](docs/adr/0062-dependency-updates-wait-while-a-security-update-is-open.md), [ADR-0067](docs/adr/0067-the-train-settles-reviews-before-landing.md), [ADR-0068](docs/adr/0068-the-train-holds-on-failed-code-scanning.md), [ADR-0070](docs/adr/0070-the-train-holds-on-unanswered-review-bodies.md), [ADR-0076](docs/adr/0076-train-holds-on-a-required-status.md), [ADR-0079](docs/adr/0079-dependency-updates-wait-while-a-session-pull-request-lands.md), [ADR-0080](docs/adr/0080-the-train-outlasts-transient-forge-errors.md), [ADR-0090](docs/adr/0090-the-train-holds-on-an-incomplete-review.md), [ADR-0092](docs/adr/0092-the-train-requires-a-completed-review-on-the-head.md), [ADR-0093](docs/adr/0093-a-person-commit-ends-the-dependency-exemption.md), [ADR-0094](docs/adr/0094-the-review-settle-rule-leaves-the-rules-step.md), [ADR-0096](docs/adr/0096-the-release-labels-module-leaves-the-release-step.md)) | `app_client_id` (required); `runner` (required, needs python3 and openssl); `switch` (default `on`); `merge_method` (default `SQUASH`); `accept_states` (default empty); `min_age_days` (default 3); `release_age_repositories` (default empty); `hold_labels` (default `hold,do-not-merge,planted`, one line of at most 4096 characters); `dependency_branches` (default `renovate/ dependabot/`); `regenerate_label` (default `rebase`, empty turns the recreate request off); `regenerate_workflows` (up to 10 space-separated producer paths, default `.github/workflows/regenerate.yml .github/workflows/generated-files.yml`, empty accepts none, [ADR-0130](docs/adr/0130-the-train-checks-the-artifact-producer.md)); `onboarding_branches` (default `renovate/configure`, exact head names; an unsigned head of these is never asked to be recreated); `person_branches` (default `release-please--`); `ready_batch` (default 1, whole number 1–100, held drafts marked ready per sweep); `release_off` (default empty); `release_workflow` (default `merge-train-release.yml`); `security_labels` (default `security`); `required_status`, `review_bots`, `session_authors` (default empty); `session_hold_hours` (default 4, whole hours 1–48); secret `app_private_key` | `<calling job> / Merge train`, never a check of a pull request | none |
| `.github/workflows/merge-train-release.yml` | release fan-out in a separate run dispatched by the train job after uploading a nonempty release list, while the train run may still be in progress ([ADR-0098](docs/adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)) | `train_run_id`, `runner` and `app_client_id` (required); `train_workflow` (default `merge-train.yml`); `artifact_id` (default empty, set by the train); `release_max_parallel` (default 3, whole number 1–3); secret `app_private_key` | `<calling job> / Release pull request and release`, never a check of a pull request | none |

The licence job reads the contents and takes no secret; the caller grants
`contents: read` and nothing else. On a draft pull request the job stops with
an error instead of running. `root` must be a plain relative path (letters,
digits, dot, underscore, hyphen, slash; no `..`); anything else stops the job
before the tool runs. A run with another `root` than `.` checks that folder
only: its check carries the folder in its name, so it never satisfies a
required `REUSE lint`, and its summary says that files outside it were not
checked ([ADR-0027](docs/adr/0027-a-narrowed-licence-run-is-named-for-its-folder.md)).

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
See [ADR-0118](docs/adr/0118-a-shared-osv-scan-reads-lock-files-offline-with-dated-exceptions.md).

The scorecard job passes whatever it finds and takes no secret. The caller
grants `contents: read`, `security-events: write` and `id-token: write`. Two
of its hosts are asked with the repository's name, so a caller switches the
job on by the repository's visibility and never with a plain `true`, and the
caller is kept in a public repository only. A run that analyses nothing
fails: with `outside_hosts` false, `<calling job> / Analysis` is a failed job
with the reason in its text, because a skipped analysis would read as a pass
([ADR-0026](docs/adr/0026-a-call-that-analyses-nothing-fails.md)). A caller that passes `true` for
either input in a repository that is not public gets a failed check,
`<calling job> / Public repository`, with the reason in its text, and the
analysis does not start
([ADR-0015](docs/adr/0015-refusal-outside-a-public-repository-is-a-failed-job.md)).
The runner is no input: the Scorecard
service takes a published result only from a job whose label is written out,
and `make check-scorecard` holds the file to that and the service's other
rules.

The draft release workflow creates a draft release on a pushed tag from an
artifact holding the release files. The caller grants `contents: write` and
calls the workflow on tag push. `artifact` defaults to `release-files` and must
be a plain name; anything with slashes, spaces, leading hyphens or shell
metacharacters stops the job before files are fetched. When the tag contains a
hyphen, the release is created with `--prerelease`
([ADR-0052](docs/adr/0052-the-draft-release-job-is-shared.md)):

```yaml
  draft:
    name: Draft release
    needs: [build, verify]
    permissions:
      contents: write
    uses: plurano/horistes/.github/workflows/draft-release.yml@<commit> # main
    with:
      artifact: release-files
```

The comment is one ref and nothing else (`# main` or a release tag), so the
update bot moves the pin. `pins.py check` in the shared workflow check refuses
any other comment (ADR-0075). A pin behind main's head passes while its commit
is on main's history (ADR-0075).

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
repository's queued workflow runs. A first-attempt manual dispatch idle for
more than six hours stops counting only when the jobs API confirms zero jobs.
When that read fails, the run still counts and the sweep goes on. The train
reads the jobs one run at a time, and only while a release has no free slot and
the runs left to read could still open one. The summary names each run
that left the count or whose jobs could not be read, also when the repository is
refused later in the sweep. This accounting step never cancels
a run. The separate cancellation rule still applies to not-started runs on held drafts
([ADR-0106](docs/adr/0106-the-train-cancels-queued-runs-on-a-held-draft.md)).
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
the app merges. It leaves alone drafts, forks, other bases, the hold labels,
release branches (`release-please--`, a release is a person's act), dependency
updates younger than the minimum age and archived repositories. After the
sweep, the train job starts the separate [release caller](templates/callers/merge-train-release.yml.tmpl)
by `workflow_dispatch` with its run id only for a nonempty release list; an empty list
uploads and dispatches nothing. The plan checks that train run before starting
release-please in its own workflow run with release creation and release pull request updates
split into separate steps: a repository that writes its own release skips
release creation and has its labels moved once the tag is on the merge commit,
while a pre-existing release is verified
([ADR-0031](docs/adr/0031-the-merge-train-app-runs-release-please.md),
[ADR-0040](docs/adr/0040-the-merge-train-leaves-a-release-to-its-writer.md)).
Its `runner` input can select a separate runner set. Queued release legs cannot hold
the train; each repository releases one leg at a time across runs
([ADR-0098](docs/adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)).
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
([ADR-0100](docs/adr/0100-release-off-follows-a-moved-repository.md)).
A push trigger counts only when its branch and tag filters admit the default
branch ([ADR-0088](docs/adr/0088-a-push-trigger-counts-only-for-the-default-branch.md)).
The app is one public app installed on every account
of the fleet; its rights are in `apps/merge-train.json`, and a test holds them
equal to what the train asks the forge for.

When `review_bots` lists comma-separated reviewer logins, an eligible pull request
needs a completed review on its current head from at least one listed reviewer.
Logins are case-insensitive and may end in `[bot]`. Head evidence may be a completed
formal review naming the full head commit, a summary carrying a reviewed range
ending at that full head, or a completed pause summary from a listed reviewer
carrying only pause notices whose block names the full head commit as last
reviewed. Empty is the default and turns off only the zero-review hold; the sweep
summary names that state. Repositories without a review bot can keep it empty.
Incomplete-review notices and unanswered findings still hold independently
([ADR-0092](docs/adr/0092-the-train-requires-a-completed-review-on-the-head.md)).

The dependency review exemption requires a bot PR author and a complete read of
every commit author as a bot, up to 50 commits. A person commit or an unreadable
author history applies the full review rules. A paused review holds across later
pushes until the same reviewer covers the head with a completed formal review of
the head, a reviewed range ending at the head, or a later pause summary naming
the full head as last reviewed commit
([ADR-0093](docs/adr/0093-a-person-commit-ends-the-dependency-exemption.md)).

Review settling holds a pull request while a `COMMENTED` or `CHANGES_REQUESTED`
head review that is not a response is at or after the last push or response
([ADR-0067](docs/adr/0067-the-train-settles-reviews-before-landing.md)).
On a person's pull request, reviews by the author are responses and reviews by
anyone else can hold. On an app pull request, only a person's approval, or a
person's `COMMENTED` review with an empty body whose comments are all fetched
thread replies, is a response; any other review can hold
([ADR-0081](docs/adr/0081-a-person-review-answers-an-app-pull-request.md)).
Every such review counts, including a bot follow-up that only replies inside a
thread the author already resolved and raises nothing new. The train query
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
Every workflow run step has a conservative 4000-field guard
([ADR-0094](docs/adr/0094-the-review-settle-rule-leaves-the-rules-step.md)).

The train hand-off and release-plan validation live in `tools/release_plan.py`
([ADR-0098](docs/adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)).
Release settings and label handling live in `tools/release_labels.py`, checked
out from the workflow's own commit to keep the release step below the same cap
([ADR-0096](docs/adr/0096-the-release-labels-module-leaves-the-release-step.md)).

When `session_authors` lists comma-separated logins, non-security dependency
updates become drafts labelled `merge-train: session hold` while a matching
session pull request is ready to land, BEHIND, or BLOCKED while a workflow run
on its head is pending. A session that still needs a review, or is superseded
the way the train's verdict reads it, does not wait; neither does one in an
accepted merge state whose configured `required_status` is missing or failing,
while a BEHIND or pending session still waits. The train does not read thread
state, so a session blocked by an unresolved conversation still waits while a
run is pending, within the bound below. The hold is off by default. It releases when
no session waits or the update's first hold reaches `session_hold_hours`
(default 4, whole hours 1–48); an update that reaches the bound is never
session-held again. A managed hold label keeps an update from landing even when
a person marks it ready, and the next run drafts it again. Full query pages
fail closed: 30 check suites count as pending, more than 100 open pull requests
keep the hold within the bound, and 20 label events without the session event
release the update. The train job runs one at a time per app client. Security
updates keep landing, and a draft stays a draft until both managed holds are
gone
([ADR-0079](docs/adr/0079-dependency-updates-wait-while-a-session-pull-request-lands.md)).
To turn the hold off, clear `session_authors` and keep the train enabled until
a run has removed every `merge-train: session hold` label; a train without the
hold, such as an older pin, does not release those drafts.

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
([ADR-0126](docs/adr/0126-an-unread-repository-leaves-the-sweep-green.md)).
A failed token revocation is a warning, since the token
expires within the hour. A merge or enqueue refused as not mergeable after
another merge moved the pull request is a note, and the next run serves its
new state. A failed
release pull request step gets one second attempt after 30 seconds.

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
([ADR-0076](docs/adr/0076-train-holds-on-a-required-status.md)).

## Actions

| File | Purpose | Inputs | Outputs | Hosts beyond the forge |
| :--- | :--- | :--- | :--- | :--- |
| `actions/verified-download/action.yml` | bounded, digest-verified release download over HTTPS; a failed `github.com` release download falls back to `gh release download` ([ADR-0058](docs/adr/0058-shared-installer-actions.md), [ADR-0071](docs/adr/0071-a-failed-release-download-falls-back-to-the-forge-api.md)) | `url` (required); `sha256` (required); `output` (required); `max-bytes` (default `33554432`); `timeout-seconds` (default `120`) | `lib` (absolute path of `verified-download.sh`) | host of `url` (HTTPS only); `api.github.com` on the fallback |
| `actions/install-gitleaks/action.yml` | installs pinned Gitleaks release binary after SHA-256 verification on Linux/x86_64 ([ADR-0058](docs/adr/0058-shared-installer-actions.md), [ADR-0071](docs/adr/0071-a-failed-release-download-falls-back-to-the-forge-api.md)) | `version` (required, no leading `v`); `sha256` (required); `install-dir` (required) | `path` (absolute path of installed `gitleaks` binary) | `github.com`; `api.github.com` on the fallback |
| `actions/rust-mutation/action.yml` | runs the installed `cargo-mutants` on changed Rust lines and writes the counts and missed mutants to the step summary | `base-sha` and `head-sha` (required; both commits and their merge base must be available in the checkout) | none | Cargo dependency sources used by the consumer build |
| `actions/docker-hub-mirror/action.yml` | merges a pull-through mirror into `/etc/docker/daemon.json` and restarts Docker so `docker.io` pulls go through the mirror, preserving existing daemon settings | `mirror` (default empty: the script's default `https://mirror.gcr.io`) | none | host of `mirror` and the runner's Docker daemon (`sudo`, Linux only; skips on other runners or without `docker`) |
| `actions/release-pr-ci/action.yml` | approves waiting CI runs on release PR heads ([ADR-0128](docs/adr/0128-shared-release-pr-ci-and-regenerate-actions.md)) | `repository` (current repository), `token` (job token), `expected` (`false`), `expected-branches` (empty), `tries` (`18`), `wait` (`10` seconds), `list-backoff` (`2` seconds) | none | none |
| `actions/regenerate/action.yml` | runs consumer generators and packages declared changes for the merge train ([ADR-0128](docs/adr/0128-shared-release-pr-ci-and-regenerate-actions.md)) | `config` (`.github/regenerate.json`), `out` (`${{ runner.temp }}/regenerated`), `upload` (`true`), `retention-days` (`7`) | `regenerated` (`true` or `false`), `manifest` (path or empty) | artifact storage and hosts used by consumer commands |

Pin each action to a full commit. Until the first release, pin a commit of
`main` and leave the version comment out
([ADR-0024](docs/adr/0024-public-before-the-first-release.md)); afterwards pin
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

The [reusable workflow](.github/workflows/release-please.yml) exposes only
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

## Layout

| Path | Content |
| :--- | :--- |
| `.github/workflows/` | reusable workflows, this repository's own gate (`ci.yml`), its callers (`licence-check.yml`) and scheduled checks (`codeql.yml`, `image-age.yml`, `pins.yml`) |
| `actions/<name>/` | composite steps ([ADR-0058](docs/adr/0058-shared-installer-actions.md)) |
| `hooks/` | files a consumer keeps as a copy, checked by hook-copy.yml ([ADR-0056](docs/adr/0056-release-please-and-the-commit-hook-are-shared.md)) |
| `templates/callers/` | the caller a consumer keeps, one template per shared workflow ([ADR-0009](docs/adr/0009-caller-templates-in-the-engines-syntax.md)) |
| `tools/` | the checks of the gate, the same-verdict check for a switch, the renderer of the caller templates, the release read-back, the check of action pins and runner labels, and the check of relative Markdown links |
| `tests/` | tests of those checks; each rule has a planted defect that must fail |
| `tests/fixtures/` | planted cases a workflow is run on: `unlicensed` must fail the licence check, `licensed` must pass it ([ADR-0006](docs/adr/0006-planted-case-as-a-fixture.md)); `readback` holds the parameter files of three read releases |
| `apps/` | manifests of the forge apps the workflows use, with their computed rights ([ADR-0029](docs/adr/0029-a-forge-app-drives-the-merge-train.md)) |
| `interface.lock.json` | recorded interface of every workflow and action |
| `hosts.toml` | hosts and outside actions the workflows may reach; a host without a switch has a day it ends and a MEL category ([ADR-0073](docs/adr/0073-suppressions-name-a-mel-category.md)); a host for public repositories only is marked ([ADR-0013](docs/adr/0013-scorecard-behind-a-switch.md)), and its workflow refuses another repository in a job of its own ([ADR-0015](docs/adr/0015-refusal-outside-a-public-repository-is-a-failed-job.md)) that runs on every call and is given the visibility and every such input ([ADR-0026](docs/adr/0026-a-call-that-analyses-nothing-fails.md)) |
| `exceptions.yaml` | exceptions to rules no other list can carry, each with its issue, a MEL category and a day it ends ([ADR-0007](docs/adr/0007-one-own-exception-list.md), [ADR-0073](docs/adr/0073-suppressions-name-a-mel-category.md), [ADR-0086](docs/adr/0086-an-exception-for-a-finding-without-a-file-names-no-path.md)) |
| `docs/adr/` | decision records |

## Gate

`make verify-all` is the one gate, locally and in CI. It needs Python 3.12 or
newer, actionlint 1.7.12, gitleaks 8.30.1 and `praetorctl` on the path; the
other tools are installed into `.venv` from `requirements/tools.txt` with their
hashes.

- `make verify` runs this repository's own checks without the engine: YAML and
  Python lint, actionlint and zizmor, the interface record, the host scan, the
  accepted findings and exceptions, the caller templates, the Scorecard
  service's rules, the runner labels, the relative Markdown links and their
  heading anchors (`tools/links.py`, no host asked), the tests and the licence
  headers. The test run measures coverage and fails below the floor
  `fail_under` in `pyproject.toml` (94%), which only goes up;
  `tests/test_coverage_floor.py` holds the floor and the coverage steps of
  the `test` recipe. Each coverage step reads `pyproject.toml` only, so a
  `COVERAGE_RCFILE` in the environment cannot lower the floor. Each run keeps
  its data files in its own temporary directory, so data an earlier or a
  concurrent run left behind cannot change the total. The report shows two
  decimals and a last step compares the total at ten decimals, so a total
  that only rounds up to the floor still fails.
- The shared `Sign-off` workflow matches sign-offs to the author's name and
  email ([ADR-0095](docs/adr/0095-pull-requests-check-the-full-sign-off-ident.md)).
  It applies the same credit rules as the hook and gate to every commit the
  pull request adds ([ADR-0129](docs/adr/0129-the-pull-request-range-judges-credit.md)).
- The tests read the message of every commit between the base of the change
  and `HEAD` (`tests/test_commit_messages.py`), on every run of the gate. A
  message fails without a `Signed-off-by` trailer, and when it credits
  a tool or a model: a trailer whose key is not `Signed-off-by` or `Migration`,
  a co-author line, or a line that opens with "generated with". The engine's
  own message check passes such a message; this test retires when the pinned
  engine refuses it. The commit-msg hook judges each message by the same rules
  when it is written (`make check-message`, `tools/commit_message.py`), and the
  squash helper runs that hook on the squash message before it sends it
  ([ADR-0072](docs/adr/0072-the-commit-msg-hook-judges-each-message.md),
  [ADR-0074](docs/adr/0074-the-commit-message-judge-runs-on-the-host-python.md)). A
  squash message written on the forge by hand is read only afterwards, on the
  run of `main`.
- No tracked file holds the address this repository had under its working name
  (`tests/test_name.py`): the forge does not redirect a call to it. Two
  accepted records keep it and are named in the test
  ([ADR-0023](docs/adr/0023-the-name-is-horistes.md)).
- Before `make verify-all`, the gate workflow scans every commit of the
  checkout for secrets with gitleaks and its own rules. It refuses a
  `.gitleaks.toml` or `.gitleaksignore` in the tree and ignores allow comments;
  a finding is printed redacted ([ADR-0028](docs/adr/0028-every-commit-is-scanned-for-secrets.md)).
  `tests/test_secret_scan.py` runs the step on planted repositories.
- `make interface-snapshot` rewrites `interface.lock.json` after an interface
  change. A change that breaks a caller also raises the recorded version:
  `interface_minor` while `interface_major` is 0, `interface_major` from 1 on
  ([ADR-0026](docs/adr/0026-a-call-that-analyses-nothing-fails.md)).
- Each line anchor that `.bestpractices.json` links as evidence is derived
  from a pin in `tools/anchors.py`: the source text that opens and closes the
  range, and the answers that must link it. `tests/test_bestpractices.py`
  fails when an anchor matches no pin of its answer or a pin's answer does not
  link it. The `anchors` pre-commit job runs `make check-anchors`, which judges
  the staged contents, so a commit that moves pinned lines is refused until
  `make fix-anchors` runs. After that, stage the repaired `.bestpractices.json`
  (`git add .bestpractices.json`) before you retry the commit: the check
  compares staged anchors against staged sources, not unstaged edits.
  `make fix-anchors` moves anchors through `ANCHORS_BASE`, a revision
  whose files hold the source at the lines the current anchors record (for a
  committed change, usually `git merge-base HEAD main`); `main` works only
  while it still holds those lines, and nothing is written if mapping fails.
  `fix` rechecks the answers and pinned sources just before it replaces the
  file and refuses if they changed; the recheck is best effort. Between the
  recheck and replacement, an edit to `.bestpractices.json` is overwritten;
  an edit to a pinned source stays on disk but may leave the written anchors
  pointing at moved lines, so `tests/test_bestpractices.py` fails. A second
  `make fix-anchors` through the same base then refuses, because the base
  does not hold the lines the first run wrote. Put back the anchors from
  before the first run (`git restore .bestpractices.json` when that run made
  its only uncommitted change), or set each anchor that `check` names to the
  pin lines it reports, then run `make fix-anchors` again.
- The floor job runs the read-back and stranger tests on Python 3.12
  ([ADR-0048](docs/adr/0048-the-python-floor-is-tested-in-ci.md)).

## Caller templates

A consumer's caller is rendered from `templates/callers/<name>.yml.tmpl`:

```sh
python3 tools/render.py render --template templates/callers/licence.yml.tmpl --context context.toml \
  > .github/workflows/licence-check.yml
```

The rendered licence caller skips its job on a draft and reports the draft.

`context.toml` holds the values of the template's fields:

```toml
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "owner/name"
Commit = "<full id of the commit of this repository the caller names>"
Version = "<the version that commit carries, written as a comment>"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"
```

The licence caller uses `DefaultBranch` as its literal push branch. Existing contexts that omit it continue to use `main`.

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
(cordanaLLM/praetor issue 1211), so `tools/render.py` reads the part a caller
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
([ADR-0013](docs/adr/0013-scorecard-behind-a-switch.md)). The scorecard
template is rendered in public repositories only: elsewhere, and with false,
its `Analysis` check fails ([ADR-0026](docs/adr/0026-a-call-that-analyses-nothing-fails.md)). It takes no
`RunnerTag`.

A caller that runs on pull requests or in a merge queue also holds the job
`result`. It carries the calling job's own name, which the engine declares as
the required check, and fails unless the call passed; the forge reports the
calling job itself only as "<name> / <called job>"
([ADR-0030](docs/adr/0030-a-result-job-reports-the-calling-jobs-name.md)).

## Switching a consumer

A repository replaces its own job by a shared workflow only after both ran
side by side and decided the same
([ADR-0004](docs/adr/0004-same-verdict-before-a-switch.md)):

```sh
python3 tools/verdict.py --map trial.toml --live --record runs.json --markdown verdict.md
```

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
([ADR-0012](docs/adr/0012-row-outside-the-trial.md)).

A planted case can also be a fixture: a folder of the repository both forms
of the job are run on, in jobs of their own that exist only on the trial's
branch. Such a pair must reach the named verdict on every subject and counts as
a planted case of its family
([ADR-0006](docs/adr/0006-planted-case-as-a-fixture.md)):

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
([ADR-0011](docs/adr/0011-uploaded-result-of-a-job-that-always-passes.md)):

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

`--root` is the consumer's checkout and `--called-root` the checkout of this
repository when the two differ. `--runs FILE` judges a recorded file instead of
the forge. Exit code 0 allows the switch; 1, 2 and 3 do not.

## Reading a release back

A published release is verified the way a stranger does it: with no login,
no token and an empty home folder
([ADR-0014](docs/adr/0014-release-read-back-without-credentials.md)):

```sh
python3 tools/readback.py verify --params release.toml --tag v1.2.3
```

Before a release exists on the forge, a release workflow can read its own
build files back from a local folder before creating the draft release
([ADR-0033](docs/adr/0033-read-back-of-local-files-before-the-draft.md)):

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

## Action pins

Every outside action and called workflow is named by a commit with its
release in a comment. One tool lists, writes and checks those lines for any
checkout
([ADR-0016](docs/adr/0016-action-pins-checked-with-zizmor-behind-three-guards.md)):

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
starts it on every pull request, once a week, and by hand
([ADR-0017](docs/adr/0017-pin-check-as-its-own-job-outside-the-gate.md),
[ADR-0047](docs/adr/0047-the-pin-check-is-required-on-every-pull-request.md)).
It is a required check of `main`. The summary of each run names the forge requests the
check took. Other repositories run the three targets from a checkout of this
one until a reusable workflow exists.

### Runner labels

The same tool refuses a floating label of a hosted machine
([ADR-0018](docs/adr/0018-floating-runner-labels-refused-by-the-pin-tool.md)):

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

## Updates

Newer releases are proposed by Renovate (the update bot; the English verb)
from `renovate.json` and the preset it extends, `default.json`
([ADR-0019](docs/adr/0019-update-proposals-from-renovate-configured-here.md),
[ADR-0020](docs/adr/0020-shared-update-bot-values-as-a-preset.md),
[ADR-0036](docs/adr/0036-the-update-bot-moves-pinned-release-tools-and-checksums.md)).
A proposal waits three days after the release, with exceptions for known
vulnerability fixes, own releases and container image digest updates; forks of
outside projects keep three days. It is never merged by the bot and has to pass
the gate like any other pull request.

| Read by the bot | Where | How it finds the release |
| :--- | :--- | :--- |
| outside actions | `.github/workflows/` | the commit and the release in the comment behind it |
| tools of the gate | `requirements/tools.txt` | the compile command in the header of the file, which it reruns |
| the licence tool's image | `.github/workflows/licence.yml` | the comment `# release X.Y.Z` on the line above `uses:` and the digest in it |
| actionlint and gitleaks | `.github/workflows/ci.yml` and `Makefile` | the release tag in `*_VERSION`, and the checksum from the release's checksum file into `*_SHA256` |
| OSV-Scanner | `.github/workflows/osv-scan.yml` | the release tag in `OSV_SCANNER_VERSION` and the amd64 binary's checksum in `OSV_SCANNER_SHA256` |

Not read: the files the Praetor engine writes (`.devcontainer/` among them)
and the machine of a job.

`make requirements` recompiles the tool pins by hand with the same command.
Keep the header and the comment above the image line: `tests/test_update_bot.py`
fails when the bot could no longer read one of them.
`.github/workflows/image-age.yml` bounds the licence tool's image age weekly
against Docker Hub ([ADR-0035](docs/adr/0035-a-weekly-job-bounds-the-licence-tool-image-age.md)).
`.github/workflows/codeql.yml` runs CodeQL on the workflows and the Python tools
and reports to the forge's code scanning ([ADR-0043](docs/adr/0043-codeql-reports-to-code-scanning.md)).

### The preset other repositories extend

`default.json` holds what is the same in every repository
([ADR-0020](docs/adr/0020-shared-update-bot-values-as-a-preset.md)):

| Value | Setting |
| :--- | :--- |
| base | `config:recommended` |
| commits of the bot | carry the sign-off line (`:gitSignOff`) |
| waiting time after a release | three days; none for a fix of a known vulnerability, own releases, the Praetor engine pin or container image digest updates; forks of outside projects keep three days |
| update batching | non-major updates (including pin updates) share one batch per manager and are proposed at any time; a repository rule that names its own group keeps its own branch; a rule with a templated group name such as `{{manager}} tooling` sets its own `groupSlug`. A major update and an own release stay their own proposals; a vulnerability fix stays its own proposal (`batch_problems`, `schedule_problems`, `consumer_group_problems`, `templated_group_slug_problems`, `test_planted_batch_f_vulnerability_group_is_refused`, and `test_a_vulnerability_fix_skips_the_waiting_time` in `tests/test_update_bot.py`; [ADR-0099](docs/adr/0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md), [ADR-0127](docs/adr/0127-non-major-batches-carry-no-schedule.md)). |
| merge by the bot | never |
| after a Go module update | `go mod tidy` (`gomodTidy`) |
| pull request body | Shared preset: `prHeader` adds a neutral description and checklist that names no command (`neutral_header_problems` in `tests/test_update_bot.py`; [ADR-0121](docs/adr/0121-the-shared-update-header-names-no-command.md)). This repository sets its own `prHeader` in `renovate.json` so the header matches `.github/pull_request_template.md` (`pr_header_problems`). Every box stays unticked; every heading carries text beyond blanks and HTML comments. |
| the machine a job runs on | not proposed |

Own releases skip the waiting time; forks of outside projects keep three days
([ADR-0054](docs/adr/0054-own-releases-skip-the-waiting-time.md)). The Praetor
engine pin on the `git-refs` datasource skips the waiting time as well, because
`git-refs` supplies no release timestamp
([ADR-0132](docs/adr/0132-the-engine-pin-skips-the-waiting-time.md)). Other
`git-refs` packages keep the three-day hold. A digest
update of a container image skips the waiting time too, because a re-pushed tag
restarts it; version updates of outside images keep three days, and the last
package rule keeps fork image digests at three days
([ADR-0078](docs/adr/0078-docker-digest-updates-wait-for-no-release-age.md)).
Version updates of outside images on GHCR, Quay, ECR, or other registries
other than Docker Hub carry no release timestamp in Renovate; they stay pending
under the default `timestamp-required` behaviour until a person requests them
on the Dependency Dashboard ([ADR-0117](docs/adr/0117-undated-images-outside-docker-hub-keep-the-waiting-time.md)).
Fork image digests still keep three days through the last package rule.
The digest rule adds a `prBodyNotes` explanation to the proposal.

A fix of a known vulnerability skips the waiting time
([ADR-0050](docs/adr/0050-a-vulnerability-fix-skips-the-waiting-time.md)) and is
rebased as soon as it falls behind its base branch, so it also lands where the
default branch demands linear history
([ADR-0061](docs/adr/0061-a-vulnerability-fix-is-rebased-when-behind.md)).
Renovate learns of the vulnerability from the OSV database
(`osvVulnerabilityAlerts`) and, where the repository has Dependabot alerts on,
from the forge (`vulnerabilityAlerts`). For the Go standard library it reads the
`toolchain` line of `go.mod`, not the `go` line: a Go repository without a
`toolchain` line receives a standard-library fix only after the waiting time.
For a Go module a fix found in the OSV database may move the required version
itself (`gomod` `vulnerabilityAlerts.rangeStrategy` `auto`), since `go.mod`
holds no locked version and the default `update-lockfile` drops a fix of a
pseudo-version requirement
([ADR-0120](docs/adr/0120-a-go-vulnerability-fix-may-move-the-required-version.md)).
A fix from the forge's Dependabot alerts is built from the top-level block:
the Go setting does not reach it, and it keeps `update-lockfile`. Renovate's
validator warns about the Go setting; the preset check below takes it out
first.

After a Go module update Renovate runs `go mod tidy` (`postUpdateOptions`,
[ADR-0051](docs/adr/0051-a-go-module-update-is-tidied.md)), so the proposal
carries every module hash the build needs.

The preset also reads archive pins for `CARGO_DENY`, `CARGO_SEMVER_CHECKS`,
`GITLEAKS`, `GOLANGCI_LINT`, `TRIVY` and `CARGO_MUTANTS` in
`.github/workflows/*.yml`, `.github/workflows/*.yaml` and any
`tool-versions.env` ([ADR-0131](docs/adr/0131-the-preset-reads-tool-pins-with-digests.md)).
Use a numeric `X.Y.Z` without a leading `v`. The next line after any
full-line `#` comments must give the same tool's SHA-256 checksum as 64 hex
digits. Both `:` and `=` work, with or without quotes. Either line can end
with a comment. Leave a space or tab before `#`.

Use `<TOOL>_SHA256`, `<TOOL>_SHA256_<PLATFORM>` or `<TOOL>_<PLATFORM>_SHA256`.
Start the platform name with `LINUX`, `MACOS`, `DARWIN` or `WINDOWS`.
You can append `X64`, `X86_64`, `AMD64`, `ARM64`, `AARCH64`, `GNU`, `MUSL`
or `MSVC`. Separate each part with an underscore.

```text
  CARGO_DENY_VERSION: "0.20.2"
  CARGO_DENY_SHA256_LINUX: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

GITLEAKS_VERSION=8.20.0
# Linux archive
GITLEAKS_LINUX_X64_SHA256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

Renovate updates every occurrence of the version in the matched lines.
This keeps a URL in a `# sha256-of:` comment in sync with the pin.
It also rewrites any other comment there that contains the version, so keep
version history out of these lines.
If one file pins the same tool twice, put a blank line or a comment line
between the two pairs. Without it Renovate reads only the first pair.
Your repository's regenerate workflow must recompute the archive digests
for every platform on the proposal.
Without that workflow the old digests remain and the checksum check fails.
An image digest such as `TRIVY_IMAGE_SHA256` does not qualify.

If you set `enabledManagers`, include `custom.regex`. Renovate appends your
`customManagers` to the preset's list, so remove any local manager that
reads the same line. Keep managers for other formats, such as the
`v`-prefixed tags in this repository's workflows.

A repository extends the preset by reference and keeps its own settings
in `renovate.json`.

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["github><owner>/<this repository>"]
}
```

Without a file name Renovate reads `default.json` of the named repository;
in this family the reference is `github>plurano/horistes`. This
repository's own `renovate.json` extends the preset the same way and repeats
none of its values.

- As the repository is public, any repository can extend the preset
  ([ADR-0024](docs/adr/0024-public-before-the-first-release.md)).
- From the first release on, a consumer names the release
  (`github><owner>/<this repository>#<release tag>`) and adds
  `renovate-config` to its `enabledManagers`: Renovate then proposes the
  next release of the preset like any other update. A reference without a
  release follows the default branch.
- A repository that lints with REUSE names the configuration in its
  `REUSE.toml`, because JSON carries no comment for a header:

  ```toml
  [[annotations]]
  path = ["renovate.json"]
  precedence = "aggregate"
  SPDX-FileCopyrightText = "<year> <holder>"
  SPDX-License-Identifier = "<licence of the repository>"
  ```

  If the repository already has an `aggregate` table for files without a
  header, add `"renovate.json"` to its `path` list instead.

### The preset for a repository under settings sync

`settings-sync.json` is for a repository that holds its Rust toolchain file
equal to a source in another repository and compares it in its gate
([ADR-0021](docs/adr/0021-settings-sync-preset-switches-the-toolchain-manager-off.md)).
There a toolchain proposal of the bot changes the copy and can never pass, so
the preset switches the manager `rust-toolchain` off and does nothing else.
Such a repository names both presets:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": [
    "github><owner>/<this repository>",
    "github><owner>/<this repository>:settings-sync"
  ]
}
```

- A repository that cannot extend the preset yet (see above) writes the one
  key into its own file, in the same form as the preset holds it:
  `"rust-toolchain": { "enabled": false }`.
- A repository that names its managers in `enabledManagers` and leaves
  `rust-toolchain` out needs neither.
- A repository that owns its toolchain file does not extend this preset: it
  would receive no toolchain proposal, and nothing reports that.

Check a changed preset before it is merged, with the validator that ships in
the Renovate image. The validator warns about the Go block of `default.json`
that Renovate applies
([ADR-0120](docs/adr/0120-a-go-vulnerability-fix-may-move-the-required-version.md)),
and any warning makes it exit 1. The check therefore takes the block out when
it holds exactly the reviewed value, which `tests/test_update_bot.py` pins,
and validates the rest:

```sh
d=$(mktemp -d) && chmod 755 "$d" &&
  jq 'if .gomod.vulnerabilityAlerts == {"rangeStrategy": "auto"}
      then del(.gomod.vulnerabilityAlerts) else . end' \
    default.json >"$d/default.json" &&
  cp settings-sync.json renovate.json "$d/" &&
  docker run --rm --network=none -v "$d:/data:ro" -w /data \
    --entrypoint renovate-config-validator renovate/renovate:<release> \
    --strict --no-global default.json settings-sync.json renovate.json
```

`--no-global` makes it read the files as repository configuration. Each step
runs only when the one before succeeded: `jq` writes the first document of a
file before it fails on trailing text, and the check must not validate that
part alone. A Go block with any other value reaches the validator and fails
the check. The planted
files `tests/fixtures/update-bot/planted-preset.json` and
`tests/fixtures/update-bot/planted-settings-sync.json` must each fail the
same command in place of the file they plant.

## Licence

EUPL-1.2, see [LICENSE](LICENSE).
