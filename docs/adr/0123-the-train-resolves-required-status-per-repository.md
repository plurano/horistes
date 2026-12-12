<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0123: The train resolves required status per repository

- **Status**: Accepted
- **Date**: 2026-12-12
- **Authors**: Lusoris

## Context

[ADR-0076](0076-train-holds-on-a-required-status.md) lets a caller require a
commit status on every pull request the train serves. An installation can
serve repositories with different status writers. Requiring a context that
only one repository reports holds the pull requests in every other repository.

## Decision

The [merge-train workflow](../../.github/workflows/merge-train.yml) accepts
whitespace-separated `owner/repo=context` entries and at most one bare
context as a fallback for repositories without an entry.

The train matches repository names case-insensitively and resolves the
context once per repository before choosing token rights or querying pull
requests. Empty input turns the check off. A second bare context, a repeated
repository, a malformed repository name or an empty or invalid context fails
the run before the first forge call.

## Consequences

- With only repository entries, unlisted repositories keep their usual
  landing and auto-merge behaviour and their tokens omit commit statuses read.
- Where a context resolves, the train requests commit statuses read and
  holds a pull request until its head reports `SUCCESS` for that context.
  The train can then land a CLEAN pull request. While the check is active,
  the train skips arming auto-merge, disarms held armed pull requests and
  dequeues held queued pull requests.
- If the forge refuses permissions for a repository token that requests
  `statuses: read`, a bare context keeps the installation-wide skip. With
  only repository entries, the train refuses repositories with a context
  and still serves repositories without one.
- A single bare context still applies to every repository. Callers using a
  context that contains whitespace must switch to one without whitespace.

## References

- Issue 285: a single installation-wide context holds repositories without its writer.
