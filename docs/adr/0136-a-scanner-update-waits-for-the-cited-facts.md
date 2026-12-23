<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0136: A scanner update waits for the cited facts

- **Status**: Accepted
- **Date**: 2026-12-23
- **Authors**: Lusoris

## Context

The OSV tools work around what one OSV-Scanner release does with a record
([ADR-0118](0118-a-shared-osv-scan-reads-lock-files-offline-with-dated-exceptions.md)).
Their comments cite the scanner release and the commits of
[Scalibr](https://github.com/google/osv-scalibr/tree/5246807f6ff8d585f888bbc8de8984d09668240d) and the
[OSV schema](https://github.com/ossf/osv-schema/tree/55b2125a1ad8d0fbf636057952b302ecc40ef3b9) that it
links. The update bot moves only the release in the workflow. The update to
v2.8.0 passed the gate while the comments still described v2.7.1, and two of
their statements had become false.

## Decision

The [claims test](../../tests/test_osv_claims.py) holds the scanner release and
the two commits that were last read. It fails when the workflow runs another
release, or when `tools/osv_*.py` cites another release or commit. A commit
that follows no known source name fails too.

An update of the scanner therefore stays red until someone reads the cited
files at the commits in the new release's `go.mod`, corrects the code and the
comments, and then changes the reviewed values.

## Consequences

A reading for v2.8.0 found these differences from ADR-0118:

- The [matcher](https://github.com/google/osv-scalibr/blob/5246807f6ff8d585f888bbc8de8984d09668240d/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L97-L105)
  skips a Git range and still reads the ranges after it. Issue 316 tracks the
  removal of the workaround.
- The [matcher](https://github.com/google/osv-scalibr/blob/5246807f6ff8d585f888bbc8de8984d09668240d/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L165-L187)
  normalizes both PyPI names before it compares them.

The other cited behavior is unchanged. The test compares versions and commits.
It cannot tell whether a statement is true, so the reading stays manual. The
bot's pull request for a new scanner release needs a commit by a person.
