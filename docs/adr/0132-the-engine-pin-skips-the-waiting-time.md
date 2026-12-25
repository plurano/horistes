<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0132: The engine pin skips the waiting time

- **Status**: Accepted. Superseded in part by [ADR-0140](0140-the-bot-merges-non-major-updates-after-their-age.md) for merges by the bot.
- **Date**: 2026-12-22
- **Authors**: Lusoris

## Context

The shared Renovate preset [`default.json`](../../default.json) sets a top-level
`minimumReleaseAge` of three days ([ADR-0019](0019-update-proposals-from-renovate-configured-here.md),
[ADR-0020](0020-shared-update-bot-values-as-a-preset.md)) under Renovate's
default `minimumReleaseAgeBehaviour` of `timestamp-required`
([ADR-0117](0117-undated-images-outside-docker-hub-keep-the-waiting-time.md)).

[ADR-0054](0054-own-releases-skip-the-waiting-time.md) removed the three-day
waiting time for own packages across four datasource groups (`github-tags` and
its sibling GitHub release datasources, `go`, `docker`, and `npm`), while
keeping forks of outside projects on the three-day hold through the final
package rule. [ADR-0078](0078-docker-digest-updates-wait-for-no-release-age.md)
removed the release-age wait for container image digest updates before that
final forks rule.

Consumer repositories adopted by the Praetor engine pin the engine commit
through a regex custom manager on the `git-refs` datasource. Its package name is
`https://github.com/cordanaLLM/praetor` today and
`https://github.com/tekmora/praetor` after the owner rename (with or without a
`.git` suffix). The four existing own-package rules in
[`default.json`](../../default.json) neither match the `git-refs` datasource nor
match a package name starting with `https://`.

Measured with Renovate 45.20.7 (`--platform=local --dry-run=lookup` on
2026-12-22), `git-refs` supplies no `releaseTimestamp`. Under
`minimumReleaseAge: "3 days"` and `timestamp-required`, Renovate logs
`digest update of praetor-workflow-engine-pin has no releaseTimestamp to age against`
and sets `pendingChecks: true`, leaving the update pending forever. With
`minimumReleaseAge: null` for that package, the branch is not pending.

A separate defect in the consumer custom managers written by the Praetor engine
is not fixed here: those managers currently set `currentValueTemplate` to
`HEAD`, which Renovate 45.20.7 cannot resolve (`Could not determine new digest
for update`). Once the engine drops that `HEAD` template, the preset rule added
here takes effect without a further preset change.

## Decision

Add one package rule to [`default.json`](../../default.json) immediately before
the own `npm` rule, keeping the `npm` rule at index `-3`, the Docker digest rule
at index `-2`, and the outside-forks rule last.

The rule matches `matchDatasources: ["git-refs"]` and
`matchPackageNames: ["/^https:\\/\\/github\\.com\\/(cordanallm|tekmora)\\/praetor(\\.git)?$/i"]`,
and sets `minimumReleaseAge: null`, `groupName: null`, and `schedule: []`. It
covers only the one Praetor engine repository under its current and renamed
owners, with no wildcard over owners or repository names, and keeps the engine
pin in its own proposal at any time instead of the `custom.regex non-major`
batch. [`README.md`](../../README.md#the-preset-other-repositories-extend) names
the exception.

### Alternatives

- Set `minimumReleaseAgeBehaviour` to `timestamp-optional` across the preset:
  rejected because it drops the three-day hold for every undated outside package
  across all datasources, reversing
  [ADR-0117](0117-undated-images-outside-docker-hub-keep-the-waiting-time.md).
- Exempt all `git-refs` packages (or use an owner wildcard): rejected because
  `git-refs` supplies no release timestamp for outside repositories either, so a
  datasource-wide rule would drop the hold for outside `git-refs` dependencies
  as well.

## Consequences

- **Positive**: Once the engine drops `currentValueTemplate: "HEAD"` from its
  emitted consumer manager, a new Praetor engine commit is proposed at once in
  its own pull request instead of staying pending forever without a
  `releaseTimestamp`. Both `cordanaLLM/praetor` and `tekmora/praetor`, with or
  without `.git`, are covered across the owner rename.
- **Negative**: No three-day release-age protection applies to this one own
  engine package; a newly pushed engine commit is proposed immediately.
- **Neutral**: Merging is still gated by repository CI and the merge train, and
  never performed by the bot (`automerge` remains `false`). Outside `git-refs`
  packages, other datasources such as `git-tags`, and forks of outside projects
  keep the three-day hold. The rule uses existing package-rule keys only, so
  [`.config/preset-keys.json`](../../.config/preset-keys.json) needs no new key.
  [`tests/test_update_bot.py`](../../tests/test_update_bot.py) checks both
  owners, `.git` suffixes, outside URLs, the `git-tags` boundary, batching, and
  planted removal without contacting a forge.

## References

- [ADR-0019](0019-update-proposals-from-renovate-configured-here.md),
  [ADR-0020](0020-shared-update-bot-values-as-a-preset.md),
  [ADR-0054](0054-own-releases-skip-the-waiting-time.md),
  [ADR-0078](0078-docker-digest-updates-wait-for-no-release-age.md), and
  [ADR-0117](0117-undated-images-outside-docker-hub-keep-the-waiting-time.md).
- Renovate 45.20.7 local lookup measurements (`--platform=local --dry-run=lookup`),
  2026-12-22: `git-refs` carries no `releaseTimestamp`, leaving updates pending
  under `minimumReleaseAge: "3 days"` and not pending under
  `minimumReleaseAge: null`; `currentValueTemplate: "HEAD"` separately fails
  lookup with `Could not determine new digest for update`.
- [Preset](../../default.json), [tests](../../tests/test_update_bot.py), and
  [consumer documentation](../../README.md#the-preset-other-repositories-extend).
