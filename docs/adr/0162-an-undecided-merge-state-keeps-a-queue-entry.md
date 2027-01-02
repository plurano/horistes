<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0162: An undecided merge state keeps a queue entry

- **Status**: Accepted (amends [ADR-0157](0157-a-limit-notice-leaves-a-queue-entry-alone.md))
- **Date**: 2026-12-31
- **Authors**: Lusoris

## Context

The forge computes merge states anew after each push to the default branch.
[ADR-0029](0029-a-forge-app-drives-the-merge-train.md) records that they read
`UNKNOWN` for a short time then. ADR-0157 keeps a queue entry with a limit
notice only when the merge state permits landing. The
[train](../../tools/merge_train.py) took `UNKNOWN` for a state that prevents
landing, so a green entry left the queue because another pull request landed.
An entry also read `UNKNOWN` without such a push, while the checks of its merge
group ran. The removal note did not name the state.

## Decision

`UNKNOWN` means undecided. For a queue entry that only a limit notice holds,
the train reads the state again before it decides, in `_queue_state_again` of
the [train](../../tools/merge_train.py):

- A state that permits landing keeps the entry, as ADR-0157 says
  (`test_queue_limit_waits_for_an_undecided_merge_state`).
- A settled state that prevents landing removes it, such as `DIRTY` or
  `BLOCKED`, and the removal note names the state. A state listed as settled is
  not read again (`test_queue_limit_waits_for_an_undecided_merge_state`).
- If the state is still `UNKNOWN` or missing, the entry stays and the summary
  says that the merge state is undecided.
  `test_queue_limit_waits_for_an_undecided_merge_state` checks these cases.
- If the second read fails or its time ends, the state is undecided too, and
  the summary names the reason (`test_unread_merge_state_stays_undecided`). So
  it is after an answer the train cannot use
  (`test_unusable_merge_state_answer_stays_undecided`).

The other conditions of ADR-0157 stand. A red check, an open thread or a new
head removes the entry while the state is undecided, as
`test_undecided_merge_state_never_hides_another_hold` checks.

## Consequences

An entry can stay in the queue while its state is undecided. The next run
reads the state anew. The second read, `_queue_state_again` in the
[train](../../tools/merge_train.py), costs one request for each such entry. A
gateway or connection error is tried again, as for every read, so it can cost
up to `READ_ATTEMPTS` requests.
