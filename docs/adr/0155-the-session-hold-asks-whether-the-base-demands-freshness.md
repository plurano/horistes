<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0155: The session hold asks whether the base demands freshness

- **Status**: Accepted
- **Date**: 2026-12-29
- **Authors**: Lusoris
- **Amends**: [ADR-0079](0079-dependency-updates-wait-while-a-session-pull-request-lands.md)
- Amended by [ADR-0148](0148-the-train-lifts-only-holds-it-set.md): the train releases only session labels it set itself.

## Context

When the default branch requires an up-to-date head, a dependency merge can
send a waiting session back through its checks. Where the base takes branches
that are behind, holding the update saves no test run.

## Decision

The [train](../../tools/merge_train.py) skips the session hold and plans the
release of the session labels it set itself when it can verify all three facts.
A session label of a person stays
(`test_a_non_strict_base_releases_only_the_trains_buried_session_hold`). The
ready batch (`test_session_branch_read_only_for_wait_or_label`), a switched-off
train, an invalid lander lease or a refused hold write can leave a label for a
later run.

- The [pull query](../../.github/workflows/merge-train.yml) returns a complete
  page of rules for the default branch. Each required status checks rule
  reports `strictRequiredStatusChecksPolicy` as `false`.
- No open pull request read against that branch is `BEHIND`
  (`test_session_behind_pull_only_proves_its_own_base_strict`).
- The branch GET returns `protection.enabled` as `false`. This rules out
  classic branch protection. The top-level `protected` flag also covers
  rulesets and cannot answer that question:
  `test_session_non_strict_base_lands_clean_update` has it `true` while
  `protection.enabled` is `false`.

The train reads the branch once per repository and sweep, only if the first
two checks pass and a session may wait or a session label it set itself remains
(`test_a_non_strict_base_releases_only_the_trains_buried_session_hold`). The read
shares the [GET retry policy](0080-the-train-outlasts-transient-forge-errors.md)
and has a deadline. After an unread or late answer the rules of ADR-0079
apply: the bounded hold stays while a session waits or may wait
(`test_session_classic_or_unread_protection_holds_and_continues`), and
otherwise the train releases the labels it set
(`test_session_failed_branch_read_releases_when_no_session_waits`). The summary
gives the reason when it keeps the hold, and the sweep continues.

The drafts of the security hold are written before this read. While the read
waits, the forge could otherwise merge an armed update ahead of the fix
(`test_security_hold_is_written_before_the_branch_read`).

## Consequences

On a verified non-strict base even unread pull request pages cause no session
hold. The [security hold](0062-dependency-updates-wait-while-a-security-update-is-open.md)
still keeps a draft in place. The ready batch, checks and review rules still
apply. A strict or unknown base keeps the time limit in ADR-0079.

## Verification

[The train tests](../../tests/test_merge_train.py) exercise landing, release,
conflicting rules, unread pages, classic protection, branch read failures and
both holds on one draft. The forge fault sweep exhausts the branch GET retries.
