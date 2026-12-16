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

When the train cannot finish reading one repository, list it under **Not read**
after the refusals and continue with the next repository. When it cannot list
an account's repositories, mark that account `not read` and continue with the
next account. Preserve any unsigned bot entries already collected. Emit one
warning per unread entry and leave it out of the refusal count. The next
sweep reads these entries again.

A sweep with no refusals exits 0. A refusal still produces an error and exit 1.
Permanent failures and pull-page budget exhaustion remain refusals. Writes
still run once. Failure to read `/app/installations` still ends the run with
an error and exit 1 because the train cannot start a sweep.

## Alternatives

- Keeping the sweep red obscures the work that finished in other repositories.
- More retries spend the remaining sweep budget on the same payload. They
  cannot shrink a page that has already reached its minimum size.

## Verification

[The merge train tests](../../tests/test_merge_train.py) cover four cases.

- `test_planted_unread_repository_does_not_fail_the_fleet` lands the next pull
  after repeated HTTP 502 responses or cut bodies.
- `test_unread_and_refused_repository_still_fails` checks both report sections
  and exit 1 when another repository returns HTTP 500.
- `test_exhausted_repositories_read_names_account_as_not_read` checks the
  account row and warning after repeated HTTP 504 responses.
- `test_unread_error_keeps_transient_cause` checks the final HTTP cause and
  distinguishes a transient failure from HTTP 500 for both read paths.
