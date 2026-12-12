<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0123: A release-please caller sets the issues scope and reads prs_created

- **Status**: Accepted (amends [ADR-0056](0056-release-please-and-the-commit-hook-are-shared.md))
- **Date**: 2026-12-12
- **Authors**: Lusoris

## Context

The deduplication scan found the same GitHub App token and release-please
steps in `plurano/template-native-gpu` and `plurano/golusoris`. Their release
app installations grant write access to contents and pull requests. A
request for issues write access fails because the installations lack that
permission. The pinned token action skips a permission input when its
value is empty, and golusoris already runs release-please with a token
without issues access.
[`actions/create-github-app-token`, `lib/get-permissions-from-inputs.js` line 11](https://github.com/actions/create-github-app-token/blob/f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc/lib/get-permissions-from-inputs.js#L11).

Golusoris uses `prs_created` to approve CI on its release pull request. The
pinned release-please action sets that output based on whether it opened or
updated a release pull request. A caller can read the value once the reusable
workflow exposes it through a job output and a `workflow_call` output.
[`googleapis/release-please-action`, `src/index.ts` line 221](https://github.com/googleapis/release-please-action/blob/45996ed1f6d02564a971a2fa1b5860e934307cf7/src/index.ts#L221).

## Decision

The optional string input `issues_permission` defaults to `write`. The
token action receives the input as `permission-issues`. A caller can pass
`read` for read access or `""` to omit the permission request. The action
still requests write access to contents and pull requests.

The `release` step's `prs_created` output feeds the `release-please` job
output of the same name. The `workflow_call` output `prs_created` exposes
that job output to the caller.

## Consequences

- **Positive**. Repositories whose release app lacks issues access can call
  the workflow with `issues_permission: ""`. A caller can run a follow-up
  job only when `prs_created` is `'true'`.
- **Negative**. A caller passing `""` to an app installed without issues
  access gets a token without that scope. A release-please operation that
  needs issues access fails for that caller.
- **Neutral**. Callers that omit `issues_permission`, including SnatchArr,
  keep requesting issues write access.

## References

- [ADR-0056](0056-release-please-and-the-commit-hook-are-shared.md)
- [`.github/workflows/release-please.yml`](../../.github/workflows/release-please.yml)
- [`tests/test_hook_copy.py`](../../tests/test_hook_copy.py)
