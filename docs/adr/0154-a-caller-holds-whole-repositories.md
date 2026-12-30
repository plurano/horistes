<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0154: A caller holds whole repositories

- **Status**: Accepted
- **Date**: 2026-12-29
- **Authors**: Lusoris

## Context

A caller may need the train to leave a repository alone while the app stays
installed. [ADR-0045](0045-the-merge-train-opens-no-release-pull-request-where-the-release-train-is-off.md)
limits `release_off` to releases. Pull requests and issues still receive writes.

## Decision

The [workflow](../../.github/workflows/merge-train.yml) accepts
`held_repositories`, an optional string of up to 50 whitespace-separated
`owner/name` entries such as `example-org/parked`. Repeats count. The default
is empty. A caller passes `none` alone to report a successful empty read.
If the caller cannot read its list, it can pass `unread`. This invalid entry
stops the run before the first token request, as does a 51st entry or
`none` beside another entry.

[The sweep](../../tools/merge_train.py) resolves both lists with the read-only
installation token under [ADR-0100](0100-release-off-follows-a-moved-repository.md).
It compares current names without regard to case. For unmatched names it
follows at most one allowed redirect and compares the returned ID with
the installation's repository IDs. A 404 matches nothing there. Any other
failure to resolve a hold, including a spent sweep budget, holds every
target in that installation for this run. The summary names the entry,
reason and installation.

## Consequences

The sweep removes held targets before counting repositories or calling
`one`. It mints no repository token and makes no writes there. An existing
auto-merge stays armed. The summary names held targets on one
`Held by the caller:` line and warns for each entry with no confirmed match
across readable installations. Neither condition fails the run.

Only `one` reports the two release files. A held target cannot enter
`SweepResult.releases` or the `merge-train-releases.json` artifact that
feeds the [release matrix](../../.github/workflows/merge-train-release.yml).
A whole hold takes precedence when both lists name the same target.

## Verification

In [the train tests](../../tests/test_merge_train.py),
`test_held_repository_gets_no_write_or_token` checks the writes, token
requests and release artifact while a second pull lands.
`test_held_repository_failed_read_holds_only_its_installation` checks that
a failed read leaves another installation running.
