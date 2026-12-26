<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0099: Non-major updates wait for a weekly batch per manager

- **Status**: Accepted; [ADR-0127](0127-non-major-batches-carry-no-schedule.md) supersedes the weekly schedule and the updateNotScheduled clauses, and [ADR-0140](0140-the-bot-merges-non-major-updates-after-their-age.md) gives pin and digest updates a batch of their own and digests of outside container images another one
- **Date**: 2026-11-20
- **Authors**: Lusoris

## Context

The shared [preset](../../default.json) supplies dependency update defaults to
46 repositories (consumer inventory, 2026-11-20). Proposing each update in its
own pull request repeats review and CI work across those repositories. A weekly
batch per package manager reduces that load while keeping different toolchains
in separate proposals.

The three-day release age protects consumers of outside releases. Own releases
skip that age, while forks of outside projects keep it
([ADR-0054](0054-own-releases-skip-the-waiting-time.md)). Vulnerability fixes
already bypass the age and carry the security label
([ADR-0050](0050-a-vulnerability-fix-skips-the-waiting-time.md),
[ADR-0060](0060-the-merge-train-serves-security-updates-first.md)); batching
must preserve their immediate, separate proposals.

## Decision

Insert this package rule immediately after the rule that disables hosted-runner
updates in `default.json`, before the own-release rules:

```json
{
  "description": "Non-major updates wait for one weekly batch per manager; a major update stays its own proposal; pin updates share their manager's batch branch; a repository rule that names its own group keeps its own branch (a templated group name needs its own groupSlug); outside the window Renovate changes an open batch branch only after a requested rebase or when the branch is selected, on the Dependency Dashboard or in the global checkedBranches option; the merge train may still merge the default branch into it.",
  "matchUpdateTypes": ["minor", "patch", "digest", "pin", "pinDigest"],
  "groupName": "{{manager}} non-major",
  "groupSlug": "{{{groupName}}}",
  "schedule": ["* 0-3 * * 1"],
  "updateNotScheduled": false
}
```

Renovate applies `packageRules` twice around the update-type defaults
(`lib/workers/repository/updates/flatten.ts`, `lib/util/package-rules/index.ts`).
When a later matching rule sets `groupName` without `groupSlug` while config
already carries a slug, Renovate replaces that slug with the slug of the raw
`groupName` (slugify 1.6.9). The batch rule therefore needs an explicit
`groupSlug`: without one, pin and pinDigest updates of every manager share the
topic `manager-non-major`. `{{{groupName}}}` and `{{manager}}-non-major`
measure the same branch topics. A repository rule with a literal `groupName`
gets a branch named after it; a rule with a templated `groupName` (for example
`{{manager}} tooling`) must set its own `groupSlug` (for example
`{{manager}}-tooling`), or every manager shares `manager-tooling`.
`generateBranchName` in Renovate 44.257.9
(`lib/workers/repository/updates/branch-name.ts`) compiles and slugifies after
that merge. `templated_group_slug_problems` and `consumer_group_problems` in
`tests/test_update_bot.py` pin these topics.

`updateNotScheduled` defaults to `true`
(`lib/config/options/index.ts`). With `updateNotScheduled: false`, Renovate
skips changing an existing batch branch outside the cron window unless a rebase
was requested or the branch is selected. A branch is selected by any checked box
for it on the Dependency Dashboard (`unpend`, for example) or by the global
`checkedBranches` option (`readDashboardBody` in
`lib/workers/repository/dependency-dashboard.ts`). Those two inputs are the whole
condition of the schedule guard in
`lib/workers/repository/update/branch/index.ts` (read in Renovate 45.32.2, built
file lines 203-211).

The template uses Renovate's allowed `manager` field, so each manager has one
group. The cron window is Monday 00:00-03:59 UTC. Majors do not match this rule
and stay separate; `groupSingleUpdates` remains unset.

Each of the four own-release rules follows the batch rule and sets
`groupName: null` and `schedule: []` as well as its existing
`minimumReleaseAge: null`. Later matching rules override earlier values, so own
releases stay separate and eligible at any time. The last fork rule changes
only the release age back to three days: forks retain the own-release rules'
separate, unscheduled proposals. The container digest rule is unchanged.

The top-level `minimumReleaseAge: "3 days"` and the complete
`vulnerabilityAlerts` block remain unchanged. Renovate's vulnerability defaults
clear grouping, scheduling and release age and create the proposal immediately;
the preset continues to inherit those defaults. These behaviours follow the
configuration options and template fields measured on 2026-11-20 in Renovate's
`docs/usage/configuration-options.md`, `lib/config/options/index.ts`, and
`lib/util/template/index.ts` (template source SHA-256 prefix `ba190c732b57`).

[The update-bot tests](../../tests/test_update_bot.py) check the batch rule with
`batch_problems`, `batch_branch_problems`, `consumer_group_problems`, the fixed
manager probe table, and planted defects. Existing tests continue to pin the
vulnerability block and release-age exceptions.

## Consequences

- An outside non-major update subject to the three-day release age can wait up to a week
  plus three days before its proposal. Existing release-age exceptions still
  apply, including container image digests
  ([ADR-0078](0078-docker-digest-updates-wait-for-no-release-age.md)).
- A Renovate run must occur during Monday 00:00-03:59 UTC to create the weekly
  batch. A missed window defers creation to the next eligible run.
- A repository can override the batch with a later rule in its own
  `renovate.json`. Repository rules follow preset rules, as recorded by the
  `APPENDED` comment in [tests/test_update_bot.py](../../tests/test_update_bot.py)
  (base commit `3bca8d2`, lines 112-113).
- Extenders with their own per-manager groups keep those groups because their
  rules follow the preset's rules. A repository that also needs a different
  schedule overrides `schedule` in its own matching rule.
- Major updates, vulnerability fixes, and own releases remain separate
  proposals. Own releases and vulnerability fixes have no weekly waiting
  window; forks still wait for the three-day release age.
- When an open batch branch falls behind the default branch between Monday
  windows, the merge train can bring it up to date through the forge
  update-branch merge (`update()` in
  [tools/merge_train.py](../../tools/merge_train.py)); outside the window
  Renovate itself changes that branch only after a requested rebase or when the
  branch is selected, on the Dependency Dashboard or in the global
  `checkedBranches` option. The train
  refreshes only a batch it would otherwise serve. It holds a batch younger
  than its minimum age (`min_age_days`, three days by default; `too_young()`
  in [merge-train.yml](../../.github/workflows/merge-train.yml),
  [ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md)),
  so where the age counts from the pull request, a Monday batch that falls
  behind on Tuesday stays behind until Thursday. In a repository listed in
  `release_age_repositories` the age counts from the newest crates.io
  publication among the versions the batch changes in the root `Cargo.lock`
  (`dependency_publication_hold()` in
  [tools/merge_train.py](../../tools/merge_train.py)), so a batch of older
  releases can be refreshed on Tuesday. A batch that changes any other file,
  or whose publication dates cannot be read, stays held there.
  It also skips the refresh when the default branch requires linear history,
  or when the pull request is unarmed and the repository disallows auto-merge
  (`updatable()` notes the skip). In those cases, request a Renovate rebase or
  rebase the branch by hand.
