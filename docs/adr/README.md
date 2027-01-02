# Architectural Decision Records (ADRs)

This directory documents key architectural decisions. Records are append-only
like public APIs under HISS-14 (Append-Only ABI & Migration Footers).
An accepted record keeps its number and text; a changed decision is a new
record that supersedes it.

| Number | Date | Title | Status |
| :--- | :--- | :--- | :--- |
| [0000](0000-template.md) | 2026-09-11 | ADR template | Accepted |
| [0001](0001-three-layers.md) | 2026-10-11 | One source, a copy per owner, thin callers | Accepted |
| [0002](0002-versioning-and-pinning.md) | 2026-10-11 | Versions, pins and the recorded interface | Accepted |
| [0003](0003-declared-hosts.md) | 2026-10-11 | Every host a workflow reaches is declared | Accepted |
| [0004](0004-same-verdict-before-a-switch.md) | 2026-10-11 | A consumer switches only after the same verdict is shown | Accepted |
| [0005](0005-host-exception-with-an-end.md) | 2026-10-11 | A host without a switch is an exception with a day it ends | Accepted |
| [0006](0006-planted-case-as-a-fixture.md) | 2026-10-11 | A planted case may be a fixture in the tree | Accepted |
| [0007](0007-one-own-exception-list.md) | 2026-10-11 | Exceptions the engine's list cannot carry live in one own list | Accepted |
| [0008](0008-licence-tool-image-by-digest.md) | 2026-10-11 | The licence tool's image is named by digest | Accepted |
| [0009](0009-caller-templates-in-the-engines-syntax.md) | 2026-10-11 | Caller templates are written in the engine's syntax and rendered here until the engine does | Accepted |
| [0010](0010-one-longest-time-for-every-exception.md) | 2026-10-11 | A dated host runs no longer than any other exception | Accepted |
| [0011](0011-uploaded-result-of-a-job-that-always-passes.md) | 2026-10-11 | A job that passes whatever it finds is compared by the result it uploads | Accepted |
| [0012](0012-row-outside-the-trial.md) | 2026-10-11 | A push whose commit does not hold a job's workflow file lies outside the trial | Accepted |
| [0013](0013-scorecard-behind-a-switch.md) | 2026-10-11 | The scorecard run sits behind a switch that a caller sets by the repository's visibility | Accepted |
| [0014](0014-release-read-back-without-credentials.md) | 2026-10-11 | A release is read back without credentials, by one tool and a parameter file per repository | Accepted |
| [0015](0015-refusal-outside-a-public-repository-is-a-failed-job.md) | 2026-10-11 | A workflow with an input for public repositories only refuses another repository with a failed job | Accepted |
| [0016](0016-action-pins-checked-with-zizmor-behind-three-guards.md) | 2026-10-11 | Action pins are listed, written and checked by zizmor behind three guards, and `with` keys are read here | Accepted |
| [0017](0017-pin-check-as-its-own-job-outside-the-gate.md) | 2026-10-11 | The pin check runs as its own job, on workflow changes, weekly and by hand, outside the gate | Accepted |
| [0018](0018-floating-runner-labels-refused-by-the-pin-tool.md) | 2026-10-11 | A floating label of a hosted machine is refused by the pin tool, without an exception list for now | Accepted |
| [0019](0019-update-proposals-from-renovate-configured-here.md) | 2026-10-11 | Updates are proposed by Renovate from a configuration in this repository | Accepted |
| [0020](0020-shared-update-bot-values-as-a-preset.md) | 2026-10-12 | The update bot's shared values are a preset file here, and this repository extends it | Accepted |
| [0021](0021-settings-sync-preset-switches-the-toolchain-manager-off.md) | 2026-10-12 | A second preset switches the toolchain manager off in a repository under settings sync | Accepted |
| [0022](0022-public-consumers-call-this-repository-directly.md) | 2026-10-12 | Public consumers call this repository directly; the copy per owner is not built | Accepted |
| [0023](0023-the-name-is-horistes.md) | 2026-10-12 | The repository is named Horistes, and the rename comes before the first release | Accepted |
| [0024](0024-public-before-the-first-release.md) | 2026-10-12 | The repository turns public before its first release | Accepted |
| [0025](0025-the-rule-set-goes-live-before-the-engine-fix.md) | 2026-10-12 | The rule set goes live before the engine names the licence check right | Accepted |
| [0026](0026-a-call-that-analyses-nothing-fails.md) | 2026-10-12 | A scorecard call that analyses nothing fails; a break at interface 0 raises the minor version | Accepted |
| [0027](0027-a-narrowed-licence-run-is-named-for-its-folder.md) | 2026-10-12 | A licence run narrowed to a folder is named for that folder | Accepted |
| [0028](0028-every-commit-is-scanned-for-secrets.md) | 2026-10-13 | Every commit is scanned for secrets in the gate, with the tool's own rules only | Accepted |
| [0029](0029-a-forge-app-drives-the-merge-train.md) | 2026-10-13 | A forge app drives the merge train, with no bypass | Accepted |
| [0030](0030-a-result-job-reports-the-calling-jobs-name.md) | 2026-10-14 | A result job reports the calling job's name | Accepted |
| [0031](0031-the-merge-train-app-runs-release-please.md) | 2026-10-14 | The merge-train app runs release-please, and a person still merges the release | Accepted |
| [0032](0032-the-merge-train-commits-generated-files.md) | 2026-10-15 | The merge train commits generated files for dependency updates | Accepted |
| [0033](0033-read-back-of-local-files-before-the-draft.md) | 2026-10-15 | The read-back reads a release's files from a local folder before the draft | Accepted |
| [0034](0034-the-merge-train-queues-where-the-branch-has-a-merge-queue.md) | 2026-10-16 | The merge train queues a pull request where the default branch has a merge queue | Accepted |
| [0035](0035-a-weekly-job-bounds-the-licence-tool-image-age.md) | 2026-10-16 | A weekly job bounds the licence tool's image age | Accepted |
| [0036](0036-the-update-bot-moves-pinned-release-tools-and-checksums.md) | 2026-10-16 | The update bot moves pinned release tools and their checksums | Accepted |
| [0037](0037-the-merge-train-writes-the-squash-message.md) | 2026-10-16 | The merge train writes the squash message | Accepted |
| [0038](0038-the-merge-train-skips-superseded-pull-requests.md) | 2026-10-16 | The merge train skips superseded pull requests | Accepted |
| [0039](0039-the-merge-train-closes-the-issues-its-merges-name.md) | 2026-10-17 | The merge train closes the issues its merges name | Accepted |
| [0040](0040-the-merge-train-leaves-a-release-to-its-writer.md) | 2026-10-18 | The merge train leaves a release to its writer | Accepted |
| [0041](0041-the-merge-train-refreshes-a-draft-stopped-pull-request.md) | 2026-10-18 | The merge train refreshes a draft-stopped pull request | Accepted |
| [0042](0042-the-merge-train-judges-each-workflow-by-its-newest-run.md) | 2026-10-18 | The merge train judges each workflow by its newest run | Accepted |
| [0043](0043-codeql-reports-to-code-scanning.md) | 2026-10-18 | CodeQL analyses the workflows and the Python tools and reports to code scanning | Accepted |
| [0044](0044-the-merge-train-updates-only-what-it-armed.md) | 2026-10-18 | The merge train updates only what it armed, and never a linear-history branch | Accepted |
| [0045](0045-the-merge-train-opens-no-release-pull-request-where-the-release-train-is-off.md) | 2026-10-19 | The merge train opens no release pull request where the release train is off | Accepted |
| [0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md) | 2026-10-19 | The merge train counts the minimum age from the pull request | Accepted |
| [0047](0047-the-pin-check-is-required-on-every-pull-request.md) | 2026-10-19 | The pin check runs on every pull request and is a required check | Accepted |
| [0048](0048-the-python-floor-is-tested-in-ci.md) | 2026-10-19 | The Python floor is tested in CI | Accepted |
| [0049](0049-the-merge-train-leaves-a-frozen-release-pull-request-alone.md) | 2026-10-20 | The merge train leaves a frozen release pull request alone | Accepted |
| [0050](0050-a-vulnerability-fix-skips-the-waiting-time.md) | 2026-10-21 | A vulnerability fix skips the waiting time | Accepted |
| [0051](0051-a-go-module-update-is-tidied.md) | 2026-10-21 | A Go module update is tidied | Accepted |
| [0052](0052-the-draft-release-job-is-shared.md) | 2026-10-21 | The draft release job is shared | Accepted |
| [0053](0053-the-train-sweep-is-a-checked-out-file.md) | 2026-10-25 | The train sweep is a checked-out file | Accepted |
| [0054](0054-own-releases-skip-the-waiting-time.md) | 2026-10-26 | Own releases skip the waiting time | Accepted |
| [0055](0055-a-shared-secret-scan-keeps-dated-exceptions.md) | 2026-10-26 | A shared secret scan keeps dated exceptions | Accepted |
| [0056](0056-release-please-and-the-commit-hook-are-shared.md) | 2026-10-26 | Release-please and the commit hook are shared | Accepted |
| [0057](0057-a-shared-workflow-check.md) | 2026-10-27 | A shared workflow check | Accepted |
| [0058](0058-shared-installer-actions.md) | 2026-10-27 | Shared installer actions | Accepted |
| [0059](0059-the-merge-train-skips-an-installation-without-its-rights.md) | 2026-10-27 | The merge train skips an installation that has not accepted its rights | Accepted |
| [0060](0060-the-merge-train-serves-security-updates-first.md) | 2026-10-28 | The merge train serves security updates first | Accepted |
| [0061](0061-a-vulnerability-fix-is-rebased-when-behind.md) | 2026-10-28 | A vulnerability fix is rebased when it falls behind | Accepted |
| [0062](0062-dependency-updates-wait-while-a-security-update-is-open.md) | 2026-10-28 | Dependency updates wait while a security update is open | Accepted |
| [0063](0063-codeql-runs-on-every-pull-request.md) | 2026-10-29 | CodeQL runs on every pull request | Accepted |
| [0064](0064-an-armed-pull-request-is-re-armed-when-retitled.md) | 2026-10-29 | An armed pull request is re-armed when retitled | Accepted |
| [0065](0065-the-train-yields-to-a-lander-lease.md) | 2026-10-30 | The train yields to a lander lease | Accepted |
| [0066](0066-a-train-write-holds-the-landing-order.md) | 2026-11-01 | A train write holds the landing order | Accepted |
| [0067](0067-the-train-settles-reviews-before-landing.md) | 2026-11-08 | The train settles reviews before landing | Accepted |
| [0068](0068-the-train-holds-on-failed-code-scanning.md) | 2026-11-08 | The train holds on failed code scanning | Accepted |
| [0069](0069-the-first-release-is-0-1-0-from-release-please.md) | 2026-11-08 | The first release is 0.1.0 from release-please | Accepted |
| [0070](0070-the-train-holds-on-unanswered-review-bodies.md) | 2026-11-09 | The train holds on unanswered review bodies | Accepted |
| [0071](0071-a-failed-release-download-falls-back-to-the-forge-api.md) | 2026-11-09 | A failed release download falls back to the forge API | Accepted |
| [0072](0072-the-commit-msg-hook-judges-each-message.md) | 2026-11-09 | The commit-msg hook judges each message | Accepted |
| [0073](0073-suppressions-name-a-mel-category.md) | 2026-11-09 | Suppressions name a MEL category and expiry | Accepted |
| [0074](0074-the-commit-message-judge-runs-on-the-host-python.md) | 2026-11-09 | The commit-message judge runs on the host Python | Accepted |
| [0075](0075-caller-pins-name-one-ref.md) | 2026-11-09 | Caller pins name one ref | Accepted |
| [0076](0076-train-holds-on-a-required-status.md) | 2026-11-10 | Train holds on a required status | Accepted |
| [0077](0077-maintainer-answers-count-on-bot-pull-requests.md) | 2026-11-10 | Maintainer answers count on bot pull requests | Accepted |
| [0078](0078-docker-digest-updates-wait-for-no-release-age.md) | 2026-11-12 | Docker digest updates wait for no release age | Accepted |
| [0079](0079-dependency-updates-wait-while-a-session-pull-request-lands.md) | 2026-11-12 | Dependency updates wait while a session pull request lands | Accepted |
| [0080](0080-the-train-outlasts-transient-forge-errors.md) | 2026-11-12 | The train outlasts transient forge errors | Accepted |
| [0081](0081-a-person-review-answers-an-app-pull-request.md) | 2026-11-13 | A person's review answers an app pull request | Accepted |
| [0082](0082-the-train-graphql-documents-leave-the-rules-step.md) | 2026-11-13 | The train's GraphQL documents leave the rules step | Accepted |
| [0083](0083-a-fenced-example-is-read-by-its-languages-parser.md) | 2026-11-14 | A fenced example is read by its language's parser | Accepted |
| [0085](0085-the-train-holds-a-retried-red-pull-request.md) | 2026-11-15 | The train holds a retried red pull request | Accepted |
| [0086](0086-an-exception-for-a-finding-without-a-file-names-no-path.md) | 2026-11-15 | An exception for a finding without a file names no path | Accepted |
| [0087](0087-the-regenerate-commit-message-fits-commitlint.md) | 2026-11-16 | The regenerate commit message fits commitlint | Accepted |
| [0088](0088-a-push-trigger-counts-only-for-the-default-branch.md) | 2026-11-16 | A push trigger counts only for the default branch | Accepted |
| [0089](0089-a-decision-record-change-points-at-its-source.md) | 2026-11-16 | A decision record change points at its source | Accepted |
| [0090](0090-the-train-holds-on-an-incomplete-review.md) | 2026-11-16 | The train holds on an incomplete review | Accepted |
| [0093](0093-a-person-commit-ends-the-dependency-exemption.md) | 2026-11-17 | A person commit ends the dependency exemption | Accepted |
| [0094](0094-the-review-settle-rule-leaves-the-rules-step.md) | 2026-11-17 | The review-settle rule leaves the rules step | Accepted |
| [0095](0095-pull-requests-check-the-full-sign-off-ident.md) | 2026-11-17 | Pull requests check the full sign-off ident | Accepted |
| [0096](0096-the-release-labels-module-leaves-the-release-step.md) | 2026-11-19 | The release labels module leaves the release step | Accepted |
| [0098](0098-the-release-fan-out-runs-in-its-own-workflow-run.md) | 2026-11-20 | The release fan-out runs in its own workflow run | Accepted |
| [0099](0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md) | 2026-11-20 | Non-major updates wait for a weekly batch per manager | Accepted |
| [0100](0100-release-off-follows-a-moved-repository.md) | 2026-11-20 | Release-off follows a moved repository | Accepted |
| [0105](0105-the-train-asks-the-update-bot-to-recreate-an-unsigned-update.md) | 2026-11-21 | The train asks the update bot to recreate an unsigned update | Accepted |
| [0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md) | 2026-11-21 | The train cancels queued runs on a held draft | Accepted |
| [0107](0107-public-organisation-repositories-land-through-the-merge-queue.md) | 2026-12-24 | Public organisation repositories land through the merge queue | Accepted |
| [0112](0112-the-test-stage-runs-on-parallel-workers.md) | 2026-11-22 | The test stage runs on parallel workers | Accepted |
| [0114](0114-a-sourcery-budget-skip-yields-to-a-coderabbit-review-on-the-head.md) | 2026-11-22 | A Sourcery budget skip yields to a CodeRabbit review on the head | Accepted |
| [0115](0115-scorecard-callers-publish-by-visibility.md) | 2026-11-23 | Scorecard callers publish results for public repositories | Accepted |
| [0116](0116-the-train-splits-a-pull-page-the-forge-times-out-on.md) | 2026-11-25 | The train splits a pull page the forge times out on | Accepted |
| [0117](0117-undated-images-outside-docker-hub-keep-the-waiting-time.md) | 2026-11-23 | Undated images outside Docker Hub keep the waiting time | Accepted |
| [0118](0118-a-shared-osv-scan-reads-lock-files-offline-with-dated-exceptions.md) | 2026-11-23 | A shared OSV scan reads lock files offline with dated exceptions | Accepted |
| [0119](0119-an-exception-whose-cause-stays-open-renews-in-category-d.md) | 2026-12-08 | An exception whose cause stays open renews in category D | Accepted |
| [0120](0120-a-go-vulnerability-fix-may-move-the-required-version.md) | 2026-12-08 | A Go vulnerability fix may move the required version | Accepted |
| [0121](0121-the-shared-update-header-names-no-command.md) | 2026-11-23 | The shared update header names no command | Accepted |
| [0122](0122-the-train-disarms-an-armed-pull-request-a-hold-label-covers.md) | 2026-12-10 | The train disarms an armed pull request a hold label covers | Accepted |
| [0123](0123-a-release-please-caller-sets-the-issues-scope-and-reads-prs-created.md) | 2026-12-12 | A release-please caller sets the issues scope and reads prs_created | Accepted |
| [0124](0124-the-train-resolves-required-status-per-repository.md) | 2026-12-12 | The train resolves required status per repository | Accepted |
| [0125](0125-check-renovate-defaults-against-upstream.md) | 2026-12-16 | Check Renovate defaults against upstream | Accepted |
| [0126](0126-an-unread-repository-leaves-the-sweep-green.md) | 2026-12-16 | An unread repository leaves the sweep green | Accepted |
| [0127](0127-non-major-batches-carry-no-schedule.md) | 2026-12-20 | Non-major batches carry no schedule | Accepted |
| [0128](0128-shared-release-pr-ci-and-regenerate-actions.md) | 2026-12-21 | Shared release PR CI and regeneration actions | Accepted |
| [0129](0129-the-pull-request-range-judges-credit.md) | 2026-12-21 | The pull-request range judges credit | Accepted |
| [0130](0130-the-train-checks-the-artifact-producer.md) | 2026-12-22 | The train checks the artifact producer | Accepted |
| [0131](0131-the-preset-reads-tool-pins-with-digests.md) | 2026-12-22 | The preset reads tool pins with digests | Accepted |
| [0132](0132-the-engine-pin-skips-the-waiting-time.md) | 2026-12-22 | The engine pin skips the waiting time | Accepted |
| [0133](0133-a-malformed-download-refuses-one-pull-request.md) | 2026-12-22 | A malformed download refuses one pull request | Accepted |
| [0136](0136-a-scanner-update-waits-for-the-cited-facts.md) | 2026-12-23 | A scanner update waits for the cited facts | Accepted |
| [0137](0137-queued-runs-without-jobs-leave-the-release-count.md) | 2026-12-23 | Queued runs without jobs leave the release count | Accepted |
| [0138](0138-a-review-section-without-a-thread-holds-the-train.md) | 2026-12-24 | A review section without a thread holds the train | Accepted |
| [0139](0139-the-lock-refresh-waits-by-its-own-command.md) | 2026-12-24 | The lock refresh waits by its own command | Accepted |
| [0140](0140-the-bot-merges-non-major-updates-after-their-age.md) | 2026-12-24 | The bot merges non-major updates after their age | Accepted |
| [0142](0142-the-preset-reads-the-engine-pin.md) | 2026-12-24 | The preset reads the engine pin | Accepted |
| [0146](0146-the-lock-refresh-waiver-is-a-preset-of-its-own.md) | 2026-12-26 | The lock refresh waiver is a preset of its own | Accepted |
| [0147](0147-the-documentation-site-is-built-from-docs.md) | 2026-12-26 | The documentation site is built from docs | Accepted |
| [0148](0148-the-train-lifts-only-holds-it-set.md) | 2026-12-26 | The train lifts only holds it set | Accepted |
| [0154](0154-a-caller-holds-whole-repositories.md) | 2026-12-29 | A caller holds whole repositories | Accepted |
| [0155](0155-the-session-hold-asks-whether-the-base-demands-freshness.md) | 2026-12-29 | The session hold asks whether the base demands freshness | Accepted |
| [0157](0157-a-limit-notice-leaves-a-queue-entry-alone.md) | 2026-12-30 | A limit notice leaves a queue entry alone | Accepted |
| [0158](0158-a-review-label-does-not-stop-regeneration.md) | 2026-12-30 | A review label does not stop regeneration | Accepted |
| [0159](0159-release-notes-are-judged-before-they-are-published.md) | 2026-12-31 | Release notes are judged before they are published | Accepted |
| [0160](0160-maintainer-replies-count-on-contributor-pull-requests.md) | 2026-12-31 | Maintainer replies count on contributor pull requests | Accepted |
| [0161](0161-the-train-reads-every-check-suite-of-a-head.md) | 2026-12-31 | The train reads every check suite of a head | Accepted |
| [0162](0162-an-undecided-merge-state-keeps-a-queue-entry.md) | 2026-12-31 | An undecided merge state keeps a queue entry | Accepted |
