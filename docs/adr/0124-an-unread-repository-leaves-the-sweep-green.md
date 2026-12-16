<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0124: An unread repository leaves the sweep green

- **Status**: Accepted (amends [ADR-0080](0080-the-train-outlasts-transient-forge-errors.md) and [ADR-0116](0116-the-train-splits-a-pull-page-the-forge-times-out-on.md))
- **Date**: 2026-12-16
- **Authors**: Lusoris

## Context

The fleet train went red while other repositories landed their pull requests.
GraphQL reads of one repository returned HTTP 502 and 504, and one response
ended after 475072 of 684741 bytes. Under ADR-0116, a failure on the last
attempt at the smallest page size counts as a refusal and fails the sweep.

## Decision

In [the merge train](../../tools/merge_train.py), raise `UnreadError`, a
subclass of `RefusedError`, when the last attempt at a GET or GraphQL read
fails transiently. Keep the transport cause so `transient()` still recognizes
it. Keep the operation, page size, cursor and any earlier split in the report.
The page sizes, retry count and backoff stay the same.

Only two operations can leave an entry **Not read** after transient retries
run out. If the train cannot list an account's repositories, mark the account
`not read` and continue with the next account. If it cannot fetch a repository's
open pull requests, list the repository after the refusals and continue with
the next repository. Emit one warning per unread entry and leave it out of the
refusal count. The next sweep reads these entries again.

Failure to list installations or look up the app's bot identity remains a
refusal. Every account depends on those reads, so a failed lookup could leave
the entire fleet unserved. Once the train starts processing the fetched pulls,
it can write to the repository. Treat an exhausted read that escapes `run()`
or `close_issues()` as a refusal because a merge may already have landed.
Keep the original cause, any page split and any unsigned bot entries.

If the train lands nothing and more than half of the entries it attempts go
unread, add an alert with both counts below the account table, emit an error
and exit 1. Count each repository in the table once, including unread ones.
An account whose repository listing failed transiently counts as one entry.
The fleet watch detects a failed run, while individual warnings can go unseen.

Otherwise the sweep exits 0 unless there is a refusal. A refusal still produces
an error and exit 1. Permanent failures and pull-page budget exhaustion remain
refusals. Writes still run once.

## Alternatives

- Keeping the sweep red obscures the work that finished in other repositories.
- More retries spend the remaining sweep budget on the same payload. They
  cannot shrink a page that has already reached its minimum size.

## Verification

[The merge train tests](../../tests/test_merge_train.py) check both sides of
the boundary.

- `test_planted_unread_repository_does_not_fail_the_fleet` lands the next pull
  after repeated HTTP 502 responses or cut bodies.
- `test_unread_and_refused_repository_still_fails` checks both report sections
  and exit 1 when another repository returns HTTP 500.
- `test_exhausted_repositories_read_names_account_as_not_read` checks the
  account row and warning after repeated HTTP 504 responses.
- `test_mostly_unread_sweep_fails_with_alert` and
  `test_unread_account_counts_toward_alert` check exit 1, the summary alert
  and the error annotation for two unread repositories or one unread account.
- `test_half_unread_sweep_stays_green` and
  `test_unread_majority_with_a_landing_stays_green` check that exactly half
  unread or a successful landing leaves the sweep green without an alert.
- `test_mostly_unread_threshold` checks zero attempts, exactly half unread
  and one entry above half across repositories and an unread account.
- `test_exhausted_installation_read_refusal_stays_on_one_line` and
  `test_exhausted_identity_read_still_fails` check exit 1 when a shared
  prerequisite fails.
- `test_exhausted_read_inside_run_stays_a_refusal` checks that the refusal
  names the failed commit read and the earlier page split.
- `test_exhausted_close_issues_read_after_landing_still_fails` checks that
  the forge recorded the merge and the subsequent issue scan fails the sweep.
- `test_unread_error_keeps_transient_cause` checks the final HTTP cause and
  distinguishes a transient failure from HTTP 500 for both read paths.
