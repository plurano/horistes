<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0126: An unread repository leaves the sweep green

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
Retry reads only for HTTP 502, 503 or 504, connection errors, timeouts and
cut bodies, as the HTTP client of Python reports them. A status line that this
client cannot read is a refusal on the first attempt. The refusal does not
repeat that line, because callers look for a status in its text. A line that the
client does read counts with the number it reports, so a gateway error written
as `0502` is an outage like any other 502.
A body whose length differs from its `Content-Length` counts as cut. So does a
chunked body with an invalid chunk size, because Python's HTTP client raises the
same `IncompleteRead` for it as for a truncated chunk.

Only two operations can leave an entry **Not read** after transient retries
run out. If the train cannot list an account's repositories, mark the account
`not read` and continue with the next account. If it cannot fetch a repository's
open pull requests, list the repository after the refusals and continue with
the next repository. Emit one warning per unread entry and leave it out of the
refusal count. The next sweep reads these entries again.

This holds only while the forge has served no part of that read. After the
first page of a listing, or the first page of a repository's pull requests, an
outage on a later page or on a repeated read is a refusal, as before this
record. Otherwise a wrong value in the served part, which the checks below do
not cover, could end in a green run. So a repository with more open pull
requests than one page holds (25, or fewer after a split) can still turn the
sweep red when a later page is down. The other repositories are served all the
same.

One function judges every open pull request page against the whole paging
contract before its rows are used. The repository is refused unless

- the answer decodes as JSON and its `data` is an object,
- `pullRequests` and `pageInfo` are objects and `nodes` is a list,
- the page holds at most as many rows as requested,
- every row is an object with a positive integer `number`, a nonempty
  `mergeStateStatus` and a boolean `isDraft`,
- no pull request appears twice on the page,
- `hasNextPage` is a boolean, and
- a page that another one follows holds a row and names an `endCursor` that is
  nonempty text and was not used before in the same pass.

A merge state may be any nonempty string: an unknown one is reported for its
pull request and never lands. A pull request met on two pages is no fault,
because the list can shift between two reads. Both rows are kept, as before this
record, so a supersession that only one of them names still holds the pull
request. Every other condition, such as the required status, is judged for each
row on its own, also as before.

Deeper fields and the other readers are not checked here.

Failure to list installations or look up the app's bot identity remains a
refusal. Every account depends on those reads, so a failed lookup could leave
the entire fleet unserved. Once the train starts processing the fetched pulls,
it can write to the repository. Treat an exhausted read that escapes `run()`
or `close_issues()` as a refusal because a merge may already have landed.
Keep the original cause, any page split and any unsigned bot entries.

Require an answer that decodes as JSON and holds a list. Every entry needs a
positive integer ID (never a boolean) and nonempty strings for installation
`account.login` or repository `name` and `full_name` (`owner/name`). Require
each repository's `name` to match the part of `full_name` after the slash when
both are casefolded.
Before serving any entry, refuse the whole listing if two IDs share a
casefolded name or one ID has two casefolded names, using `account.login`
for installations and `full_name` within each installation. Also refuse
repeated IDs that disagree on whether an installation is suspended
(`suspended_at`) or a repository is archived or disabled.
Otherwise keep the first entry for each ID in listing order because serving
it twice can skew the majority alert. Then skip suspended installations and
archived or disabled repositories. Count each attempted repository once,
including unread ones.
A transiently unread account listing counts as one attempt.

A refusal can prevent a repository from reporting a merge that already
landed. In that case the tally may be incomplete, so report the refusal and
exit 1 without a majority alert. Permanent failures and pull-page budget
exhaustion remain refusals. Writes still run once.

With no refusals, alert only if the train lands nothing and more than half
of the attempted entries go unread. Show the unread and attempted counts
below the account table, emit an error and exit 1. Otherwise exit 0.

## Consequences

The train does no work in an unread repository until a sweep can read it
again. The previous behavior skipped the same work and failed the sweep.

- A pull request that is already armed or queued stays so, even when a hold
  calls for taking it out: a
  [failed code scan](0068-the-train-holds-on-failed-code-scanning.md), an
  [unanswered review body](0070-the-train-holds-on-unanswered-review-bodies.md),
  a [required status](0076-train-holds-on-a-required-status.md) that was
  withdrawn, or a
  [hold label](0122-the-train-disarms-an-armed-pull-request-a-hold-label-covers.md).
  The forge blocks the merge only where its own rules require the same check.
  Otherwise the pull request can land before the train reads it again. The
  previous behavior missed the hold too, but the run was red. Where such a
  hold must never be missed, make it a required check in the forge and act
  on the unread warning.
- [Issue closing under ADR-0039](0039-the-merge-train-closes-the-issues-its-merges-name.md)
  also waits, even for merges already made. The train can catch up only for
  merges from the last seven days that are still among the ten most recently
  updated merged pull requests. Issues outside either bound need manual
  reconciliation.

Each unread entry produces a warning annotation. The majority alert is a
second defence when individual warnings go unseen. It fails the sweep so
the fleet watch can detect it.

## Alternatives

- Keeping the sweep red obscures the work that finished in other repositories.
- More retries spend the remaining sweep budget on the same payload. They
  cannot shrink a page that has already reached its minimum size.
- Leaving a repository unread after an outage on any page would also keep
  large repositories from turning the sweep red. Every value that the page
  checks do not cover could then hide behind the outage.

## Verification

[The merge train tests](../../tests/test_merge_train.py) check both sides of
the boundary.

- `test_planted_unread_repository_does_not_fail_the_fleet` lands the next pull
  after repeated HTTP 502 responses or cut bodies.
- `test_unread_and_refused_repository_still_fails` checks both report sections
  and exit 1 when another repository returns HTTP 500.
- `test_outage_after_the_first_answer_is_refused` and
  `test_listing_outage_is_not_read_only_on_the_first_page` check that an
  outage after a served page is a refusal.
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
- `test_mostly_unread_with_refusal` checks that a refusal suppresses the
  alert for unread repositories and for a mix of repository and account reads.
- `test_landing_then_refusal_with_unread_majority_shows_no_false_alert`
  checks that the forge records the merge and the failed issue scan produces
  a refusal and exit 1 without a summary alert or error about zero landings.
- `test_duplicate_repository_page_entry_is_served_once` checks one pull
  read and one table count for a repository listed on two pages.
- `test_duplicate_repository_does_not_hide_the_alert` checks that repeating
  the readable repository still triggers the alert for two unread out of three.
- `test_duplicate_installation_page_entry_is_swept_once` checks one repository
  listing and one account row for an installation on two pages.
- `test_duplicate_unread_installation_counts_once` checks that a repeated
  unread installation leaves one of two entries unread without an alert.
- `test_duplicate_installation_keeps_its_landing` checks that a second listing
  cannot erase a landing and trigger an alert for two unread repositories.
- `test_pages_keeps_first_entry_per_id_across_full_page` checks that a full
  page with a duplicate still leads to the next page and preserves the first
  entry for each ID.
- `test_pages_only_lists_id_bearing_endpoints` and
  `test_pages_rejects_unverified_endpoint` check the train's pagination calls
  and reject unlisted or dynamic paths.
- `test_exhausted_installation_read_refusal_stays_on_one_line` and
  `test_exhausted_identity_read_still_fails` check exit 1 when a shared
  prerequisite fails.
- `test_exhausted_read_inside_run_stays_a_refusal` checks that the refusal
  names the failed commit read and the earlier page split.
- `test_exhausted_close_issues_read_after_landing_still_fails` checks that
  the forge recorded the merge and the subsequent issue scan fails the sweep.
- `test_unread_error_keeps_transient_cause` checks the final HTTP cause and
  distinguishes a transient failure from HTTP 500 for both read paths.
