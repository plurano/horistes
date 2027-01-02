<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0163: npm and Go updates prove their release age

- **Status**: Accepted
- **Date**: 2027-01-02
- **Authors**: Lusoris

## Context

[ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md)
measures the minimum waiting time of a dependency update from pull request
creation unless release evidence covers every changed package. Beside
`tools/cargo_release_age.py` for root `Cargo.lock` updates and
`tools/uv_release_age.py` for hashed universal Python locks, consumers need
verified publication dates for npm `package-lock.json` updates and Go `go.mod`
plus `go.sum` updates.

For Go modules, `Time` in `https://proxy.golang.org/` `.info` metadata records
the version control commit timestamp chosen by the commit author rather than
when the release became public, so a backdated commit carries an old `Time`. On
`https://index.golang.org/index`, each line records `Path`, `Version` and the
`Timestamp` at which the Go module proxy first observed the module version (for
example, `github.com/tidwall/gjson` `v1.22.3` carries `.info` `Time`
`2026-12-29T23:15:55Z` and index `Timestamp` `2026-12-29T23:18:14.690539Z`).

## Decision

- `registry_bytes` in [tools/cargo_release_age.py](../../tools/cargo_release_age.py)
  provides the shared HTTPS-only, redirect-free, credential-free five-second
  reader for `https://crates.io/api/v1/crates/`, `https://pypi.org/pypi/`,
  `https://registry.npmjs.org/`, `https://proxy.golang.org/`,
  `https://sum.golang.org/lookup/` and `https://index.golang.org/index`,
  and `registry_json` decodes JSON on top of `registry_bytes`
  (`test_registry_bytes_allowlist_and_no_redirect_transport` in
  [tests/test_npm_release_age.py](../../tests/test_npm_release_age.py)).
- [tools/npm_release_age.py](../../tools/npm_release_age.py) reads UTF-8
  `package-lock.json` version 3 documents up to 16 MiB and 10000 `packages`
  entries while refusing duplicate JSON keys (`read_lock`). In
  `changed_packages`, top-level keys outside `packages` must stay equal; root
  and workspace entries may change only the version text of existing names in
  the four dependency tables to plain `[~^]?X.Y.Z[-pre]` ranges; added or
  updated `node_modules/` entries must use an allow-list of known keys without
  `link`, `inBundle` or package aliases (an unchanged bundled copy does not
  block an update, `test_bundled_copy_of_a_listed_version_does_not_block_an_update`),
  carry one canonical 64-byte `sha512`
  integrity digest and resolve to that package's
  `https://registry.npmjs.org/` tarball; unchanged versions may change only
  `dev`, `optional`, `peer` and `devOptional` flags; and 1 to 64 deduplicated
  targets are verified against `https://registry.npmjs.org/` (`published` in
  `tools/npm_release_age.py` and
  `test_refused_lockfile_forms_next_to_passing_control` in
  [tests/test_npm_release_age.py](../../tests/test_npm_release_age.py), sharing
  `tools/cargo_release_age.py`).
- [tools/go_release_age.py](../../tools/go_release_age.py) reads UTF-8 `go.mod`
  and `go.sum` pairs up to 4 MiB each (`changed_modules`). Only `require`
  entries may change, be added or be removed while `module`, `go`, `toolchain`,
  `tool`, `ignore`, `replace`, `exclude`, `retract` and comments remain
  unchanged, only a line feed ends a line
  (`test_only_a_line_feed_ends_a_line`), and a
  version change on a path named by `replace` is refused. Every added `go.sum`
  entry and every added or changed `require` (1 to 64 targets, with both
  `go.sum` lines required for changed or added `require` entries) is checked
  against `https://sum.golang.org/lookup/` before `.info` on
  `https://proxy.golang.org/` supplies `Time` as the start of a bounded scan
  over at most four 2000-line pages (2 MiB each) of
  `https://index.golang.org/index`, advancing by the last `Timestamp` and
  stopping when a page does not advance (`published` in
  `tools/go_release_age.py`, `registry_bytes` in `tools/cargo_release_age.py`,
  `test_backdated_commit_returns_index_timestamp`
  and `test_version_absent_and_fifth_index_page_is_never_read` in
  [tests/test_go_release_age.py](../../tests/test_go_release_age.py)).
- Both modules expose command-line entry points documented in
  [docs/renovate.md](../renovate.md#release-age-of-npm-and-go-updates) and
  reuse `report_releases` from
  [tools/cargo_release_age.py](../../tools/cargo_release_age.py) so all target
  timestamps resolve before any line is written to standard output
  (`test_one_unproven_package_among_proven_ones_emits_nothing_on_stdout` and
  `test_one_unproven_module_among_proven_ones_emits_nothing_on_stdout`).

## Consequences

- [tools/merge_train.py](../../tools/merge_train.py) in this repository does not
  call `tools/npm_release_age.py` or `tools/go_release_age.py` yet; external
  consumers copy the readers by digest, and any `ValueError` leaves the update
  on its existing waiting time under
  [ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md).
- A valid Go module release whose `https://index.golang.org/index` row lies
  more than four 2000-line pages after its `.info` `Time` (for instance, a
  heavily backdated commit pushed days later) is refused by `published` in
  `tools/go_release_age.py` and keeps the pull-request waiting time from
  [ADR-0046](0046-the-merge-train-counts-the-minimum-age-from-the-pull-request.md).
- Neither `tools/npm_release_age.py` nor `tools/go_release_age.py` checks npm
  `deprecated` metadata or Go `retract` notices on the target version; OSV and
  review holds in [docs/workflows.md](../workflows.md) remain separate.
