<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0135: The train reads four hundred open pull requests

- **Status**: Accepted
- **Date**: 2026-12-23
- **Authors**: Lusoris

## Context

The train reads open pull requests oldest first. Under the limit in
[ADR-0029](0029-a-forge-app-drives-the-merge-train.md), a hundred old conflicts
can hide every newer update from every sweep. A held draft outside that window
has a separate lookup by label. The label lookup cannot find an ordinary
ready change.

## Decision

Read up to 400 open pull requests per repository in pages of 25. This gives
the train sixteen full pages at the usual size. Keep the existing timeout
splitting, sweep budget, review budget and promotion limit. The independent
REST lookup for hold labels still reads 100 issues per page.

## Consequences

Small repositories take the same number of reads. Larger ones can take up to
twelve more full pages. The summary identifies a truncated inventory, and
an unread page still prevents the train from treating a missing planned pull
request as closed. Revisit the window if the summary reports truncation again.

## References

- [Train reader](../../tools/merge_train.py)
- [Pagination, landing and hold-label tests](../../tests/test_merge_train.py)
