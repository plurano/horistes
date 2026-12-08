<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0119: An exception whose cause stays open renews in category D

- **Status**: Accepted
- **Date**: 2026-12-08
- **Authors**: Lusoris
- **Amends**: [ADR-0073](0073-suppressions-name-a-mel-category.md), [ADR-0086](0086-an-exception-for-a-finding-without-a-file-names-no-path.md)

## Context

[ADR-0073](0073-suppressions-name-a-mel-category.md) tracks eleven engine-owned lines in
`exceptions.yaml` with category `C` until an updated engine release emits them.
[ADR-0086](0086-an-exception-for-a-finding-without-a-file-names-no-path.md) removed the path of
the `CIIBestPracticesID` entry and left its expiry unchanged.

Those twelve entries expired on 2026-12-03. From 2026-12-04, `make check-exceptions`
(`tools/exceptions.py check`) failed on the default branch. Their causes were still open:

- cordanaLLM/praetor issues 1878 and 1853: the engine writes these suppressions without the
  fleet inline format.
- plurano/horistes issue 116 and release pull request 150: the best-practices release criteria
  wait for the first release ([ADR-0069](0069-the-first-release-is-0-1-0-from-release-please.md)).

A further category `C` renewal would end after ten more days while the causes stay open.

## Decision

An entry whose cause is still open when its category `C` interval ends moves to category `D`.
It is not renewed in category `C` again.

- The renewed entry is entered on the renewal day and expires 120 days later, the category `D`
  interval of ADR-0073.
- Its reason names the open cause, a revisit trigger (the cause closes or its pull request
  merges) and the condition for removing the entry.
- A closed cause starts the revisit; it does not remove the entry by itself. An engine line keeps
  its entry until re-adoption of a fixed engine release produces a compliant file, even when the
  engine issue closed earlier. An entry whose suppression this repository can fix is fixed and
  removed instead of renewed.
- No rule, threshold or category interval changes.

On 2026-12-04 this renews the eleven engine lines and the `CIIBestPracticesID` entry: entered
2026-12-04, expiring 2027-04-03. The two entries already in category `D` (plurano/horistes issue
161 and zizmorcore/zizmor issue 2378) stay as they are.

## Consequences

- `make check-exceptions` passes again on the default branch.
- The renewed entries end on 2027-04-03 at the latest; each is revisited earlier when its cause
  closes.
- A renewal never widens what an entry covers. `suppression-baseline.json` still fails the check
  when a directive count grows. A planted second `# noqa: BLE001` in
  `.config/lefthook/scripts/checkpoint.py` makes `tools/exceptions.py check` report
  `FAIL: noqa grew from 4 to 5`; the same tree without it passes.
- The category `C` sentence of ADR-0073 and the expiry sentence of ADR-0086 stay as the records
  of those decisions. Both files point here.

## References

- [ADR-0069](0069-the-first-release-is-0-1-0-from-release-please.md): the first release.
- [ADR-0073](0073-suppressions-name-a-mel-category.md): categories and their intervals.
- [ADR-0086](0086-an-exception-for-a-finding-without-a-file-names-no-path.md): the entry without
  a path.
- Fleet order horistes-exceptions-category-d-20261204, 2026-12-04 (paraphrased): an entry whose
  cause is still open on 2026-12-03 moves to category D with a revisit trigger; there is no third
  category C renewal.
