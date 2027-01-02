<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0157: A limit notice leaves a queue entry alone

- **Status**: Accepted (amends [ADR-0090](0090-the-train-holds-on-an-incomplete-review.md) and [ADR-0076](0076-train-holds-on-a-required-status.md))
- **Date**: 2026-12-30
- **Authors**: Lusoris
- Amended by [ADR-0161](0161-the-train-reads-every-check-suite-of-a-head.md): a full page of check suites is read further before it counts as pending.
- Amended by [ADR-0162](0162-an-undecided-merge-state-keeps-a-queue-entry.md): a merge state the forge still computes does not end the exception.

## Context

A reviewer can run out of reviews while a pull request waits in the merge
queue. Someone has chosen to queue it. Removing it also leaves work running
on a merge group that the forge can no longer land.

## Decision

Under ADR-0090 the [train](../../tools/merge_train.py) still never lands,
arms or queues a pull request with an incomplete review. It turns off
auto-merge. Bot dependency updates stay outside this rule, as ADR-0090 says.
The train leaves an existing queue entry alone only when all of the following
hold, or when the time limit ends the thread read as described below.

- The [review reader](../../tools/review_state.py) finds only limits,
  allowances or quotas among the outstanding notices. A pause, a review
  in progress, an unread body or an unrecognised summary rules this out.
  CodeRabbit's quoted limit block names the commits of the review it skipped,
  so the reader leaves that block out and never takes it as proof of a review.
  A finished formal review counts as a limit when each limit notice in it is a
  used allowance.
  "Review in progress" does not count in a comment of the pull request author.
  It does not count either in a closed fence that opens with plain backticks
  or `mermaid`. If any fence in that comment is of another kind, stays open or
  holds an HTML comment mark, the reader counts the text of every fence.
  `test_queue_notice_takes_only_live_progress_text` checks each case.
- Any required reviewer check passes. No bot review body has an unanswered
  finding, and no person's change request stands. A later approval by the
  same person or a dismissal ends one. The train reads every thread and all
  are resolved. `test_queue_limit_never_hides_another_hold` plants the holds,
  `test_queue_limit_change_request_ends_with_own_approval` the approval and
  `test_queue_limit_ignores_a_dismissed_change_request` the dismissal.
- The head is unchanged and its merge state permits landing. The newest run
  of each workflow and the newest suite of each other app on it are not red,
  and no newest workflow run is pending. An older red or pending run does not
  count once the same workflow ran again. A suite of another app may stay open
  forever, so an open one counts only through the merge state, as a commit
  status does. A page of 30 suites is full and may hide a running one, so
  the train reads the further pages first. If one stays unread the entry
  comes out; `test_unread_suite_page_holds_and_is_named` checks it. `is_red`
  in the [workflow](../../.github/workflows/merge-train.yml), and
  `suite_page_hold` and `runs_pending` in the
  [train](../../tools/merge_train.py) decide this.

The train reports why it leaves the entry in place. A failed read cannot
prove the exception. The time limit for reaching pull requests in
[ADR-0138](0138-a-review-section-without-a-thread-holds-the-train.md) still applies.
A thread read that this limit ends counts as not reached, so the entry stays
queued and auto-merge still goes off, as
`test_queue_limit_defers_when_time_ends_the_thread_read` checks.

For every removal, including a required status hold, the train reads the
entry ID and group commit before asking the forge to remove the entry.
After confirmation, and with Actions write and time left in the sweep, it
reads the first 100 runs for that commit. It cancels only queued or running
merge group runs on this pull request's queue branch. It checks each run and
reads the entry again before each cancel. An unknown commit or a different
entry in the removal answer keeps the runs. A return of the same group keeps
those not yet cancelled.
`remove_entry` and `cancel_guard` in the [train](../../tools/merge_train.py)
do this. The tests, by rule:

- which runs: `test_queue_group_cancels_only_its_active_runs` and
  `test_queue_group_one_page_and_live_run_guard`
- unknown commit, returned group, missing right:
  `test_queue_group_checks_live_entry_before_each_cancel`
- different entry: `test_queue_group_needs_the_removed_entry`
- time: `test_queue_group_stops_at_budget`

The train tries to explain the removal in a pull request comment. A hidden
marker names the head and a digest of the reason. Only the app's own marker
counts. The train reads up to 100 comments. If there are more, or it cannot
read them all, it skips the comment.
`test_queue_comment_once_per_head_reason_and_author` and
`test_queue_comment_needs_complete_read` check both rules.

## Consequences

The forge can land the entry someone queued. It can also rebuild a group
between the final read and a cancel. The first refused cancel and a failed
comment appear in the report. The train continues with the next hold, as
`test_refused_cleanup_does_not_stop_next_hold` checks.

## Verification

[Train tests](../../tests/test_merge_train.py) cover the queue choice, hidden
findings, requeue races and repeated comments. [Reader tests](../../tests/test_review_state.py)
combine notices from different reviewers and read a real limit notice.
Fault cases in the train tests check that a refusal leaves the next hold in
place.
