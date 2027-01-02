<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0161: The train reads every check suite of a head

- **Status**: Accepted (amends [ADR-0157](0157-a-limit-notice-leaves-a-queue-entry-alone.md) and [ADR-0079](0079-dependency-updates-wait-while-a-session-pull-request-lands.md))
- **Date**: 2026-12-31
- **Authors**: Lusoris

## Context

The train reads the first 30 check suites of each head, `SUITE_PAGE` in
[merge_train.py](../../tools/merge_train.py), with the list of open pull
requests. A full page may hide a running or red suite, so it counted as pending.
Repositories with many workflows reach 30 suites on every head. When a review
bot reports its usage limit, [ADR-0157](0157-a-limit-notice-leaves-a-queue-entry-alone.md)
leaves a green queue entry alone, but it took out every entry with a full page.
The reason could then call the head checks not green although all had passed.

## Decision

`read_full_suites` in [merge_train.py](../../tools/merge_train.py) reads the
suites of an open head that is no draft and whose first page is full, in pages of
100 and within the limits below. The rules then judge the whole list.

- A green head stays queued with any number of suites the read takes:
  `test_queue_limit_reads_every_check_suite`.
- A red or running newest run on a later page counts:
  `test_queue_limit_judges_suites_past_the_first_page`. So does a failed
  code-scanning suite before a landing:
  `test_landing_sees_red_code_scanning_past_the_first_page`.
- While the list cannot be read whole, the head counts as pending and not as red,
  because a newer run may sit on an unread page:
  `test_unread_suites_are_pending_and_not_red`. A failed code-scanning check on
  the first page still counts as failed: for security the train rather holds too
  often.
- The train does not land such a pull request, and it takes out a queue entry
  with a limit notice: `test_unread_suite_page_holds_and_is_named`. It also does
  not turn auto-merge on (`test_unread_suite_page_is_not_armed`) or renew it
  after a new title (`test_unread_suite_page_is_not_re_armed`). A head that moved
  during the read counts as unread.
- The removal from the queue names a merge state that the train does not accept
  first. In an accepted one, or while the state is `UNKNOWN`
  ([ADR-0162](0162-an-undecided-merge-state-keeps-a-queue-entry.md)),
  it names the unread suites, even if the first page holds an old red run:
  `test_unread_suite_page_is_named_before_an_old_red_run`. The
  other three holds name a failed code-scanning check on the first page instead,
  if there is one.
- The landing step makes this hold and the verdict stays. A security update with
  unread suites therefore still holds dependency updates, and a fresh commit of
  the train still keeps the landing order:
  `test_unread_security_update_still_holds_dependency_updates` and
  `test_unread_regenerate_commit_still_holds_other_landings`.
- Unread suites alone do not take out a queue entry without a limit notice or
  turn auto-merge off: `test_unread_suite_page_alone_writes_nothing`. The rules
  of the forge decide there.
- One head takes at most five pages; a head with more than 500 suites counts as
  unread: `test_more_suites_than_the_read_takes_hold`.
- The heads of one repository share 120 seconds, and a read that the time limit
  ends is the last one of that repository in the sweep:
  `test_heads_share_one_time_for_suite_reads`. An outage ends the reads too, and
  a draft is not read: `test_suite_reads_stop_after_an_outage_and_skip_drafts`.
  So does an HTTP error, or an answer that names a rate limit by its type or as
  a secondary one, because every further head would meet it too:
  `test_suite_reads_stop_after_a_refusal_of_every_request`.

## Consequences

A head with 30 or more suites that is read costs at least one more request per
sweep. A head with a full page that was landed on the merge state alone now
waits when its further suites cannot be read. A head with more than 500 suites
counts as pending as long as it stays the head. The retry history of a pull
request keeps its own page of 30 suites, which `completed_attempt` in
[merge_train.py](../../tools/merge_train.py) refuses when full.

## Verification

Most of [the tests](../../tests/test_merge_train.py) run the train against a
stand-in forge that hands out 30 suites with the list and 100 per further page.
