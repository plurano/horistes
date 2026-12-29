<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0127: Non-major batches carry no schedule

- **Status**: Accepted (amends [ADR-0099](0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md)). Superseded in part by [ADR-0140](0140-the-bot-merges-non-major-updates-after-their-age.md): pin and digest updates have a batch of their own.
- **Date**: 2026-12-20
- **Authors**: Lusoris

## Context

Under [ADR-0099](0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md),
the non-major batch rule (`packageRules[1]`) in [`default.json`](../../default.json)
held every `minor`, `patch`, `digest`, `pin`, and `pinDigest` batch to
`schedule: ["* 0-3 * * 1"]` (Monday 00:00-03:59 UTC) and set
`updateNotScheduled: false`. Each consumer extending the preset received its
routine updates in a Monday burst and sat several releases behind between
windows on top of `minimumReleaseAge: "3 days"` (issue 323).

## Decision

Remove `schedule` and `updateNotScheduled` from `packageRules[1]` in
[`default.json`](../../default.json). Keep `matchUpdateTypes`,
`groupName` (`{{manager}} non-major`), and `groupSlug` (`{{{groupName}}}`)
unchanged so non-major updates, including `pin` and `pinDigest`, still share
one batch branch per manager while major updates stay separate proposals
([ADR-0099](0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md)).

Keep `schedule: []`, `groupName: null`, and `minimumReleaseAge: null` on the
four own-release rules (`packageRules[2..5]` in
[`default.json`](../../default.json)) so own releases still clear any global
`schedule` set by an extending repository
([ADR-0054](0054-own-releases-skip-the-waiting-time.md)). Keep
`minimumReleaseAge: "3 days"`, container digest handling
([ADR-0078](0078-docker-digest-updates-wait-for-no-release-age.md)), and
`vulnerabilityAlerts`
([ADR-0050](0050-a-vulnerability-fix-skips-the-waiting-time.md)) unchanged.

A consumer that wants a schedule window sets `schedule` in its own
`renovate.json` (at top level or in a later `packageRules` entry). With
`updateNotScheduled` absent from the preset, Renovate's upstream default
`updateNotScheduled: true` recorded in
[`tests/fixtures/update-bot/renovate-defaults.json`](../../tests/fixtures/update-bot/renovate-defaults.json)
([ADR-0125](0125-check-renovate-defaults-against-upstream.md)) applies to that
consumer unless it also sets `updateNotScheduled: false`. `schedule` and
`updateNotScheduled` stay in the `RULE` allow-list of
[`tests/test_update_bot.py`](../../tests/test_update_bot.py) and in
[`.config/preset-keys.json`](../../.config/preset-keys.json): the own-release
rules still set `schedule`, and this change removes no key from the list that
consumers check.

In [`tests/test_update_bot.py`](../../tests/test_update_bot.py), `batch()`
starts its resolved schedule from top-level `schedule` when present before
applying matching `packageRules`, and `schedule_problems()` checks every
`BATCH_OUTSIDE`, major, and `BATCH_OWN` probe so
`test_preset_proposes_every_update_at_any_time` and
`test_planted_preset_schedule_window_is_refused` fail on any non-empty preset
schedule window. `batch_branch_problems()` and
`test_planted_batch_branch_defect_is_refused` verify that `updateNotScheduled`
resolves to the fixture default `True` and refuse a planted
`updateNotScheduled: false` on the batch rule.

## Consequences

- **Positive**:
  - Non-major batches are proposed and updated on any Renovate run once
    `minimumReleaseAge` passes, removing the Monday burst and multi-release lag
    (`test_preset_proposes_every_update_at_any_time` in
    [`tests/test_update_bot.py`](../../tests/test_update_bot.py)).
  - Per-manager batch branches, consumer group overrides, separate major and
    vulnerability proposals, and own-release exceptions stay intact
    (`test_preset_batches_non_major_updates_per_manager` and
    `test_a_vulnerability_fix_skips_the_waiting_time` in
    [`tests/test_update_bot.py`](../../tests/test_update_bot.py)).
- **Negative**:
  - Open non-major batch branches update and rebase throughout the week as
    eligible releases arrive, increasing batch rebases and CI gate runs per
    consumer.
  - Consumers that carry local `schedule` or `updateNotScheduled` overrides in
    their own `renovate.json` files need follow-up changes in those
    repositories to drop them.
