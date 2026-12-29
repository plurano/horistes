<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0130: The train checks the artifact producer

- **Status**: Accepted; [ADR-0133](0133-a-malformed-download-refuses-one-pull-request.md) supersedes the download address clause
- **Date**: 2026-12-22
- **Authors**: Lusoris

## Context

Two workflows on the same branch and commit can upload an artifact named
`regenerated-<head sha>`. The artifact lists its run ID but omits the workflow
path. The file list on the default branch limits what the train can commit.
It does not identify which workflow may supply those files.

## Decision

Extend [ADR-0032](0032-the-merge-train-commits-generated-files.md).
The [train](../../tools/merge_train.py) requests up to 100 artifacts by name.
Each listed entry must have an integer ID and a download address with a host
and the API scheme. Its run object and creation time may be absent or null.
Any other entry shape refuses the list as malformed. The train checks
unexpired matches for the head commit and branch newest first. It checks the
sweep budget before reading the artifact list and before each run read. An
unreadable list or run stops selection for that pull request. Each matching
artifact must have an integer run ID. The run must return a nonempty string
path.

Each repository gets 120 seconds for producer reads across all candidate
pull requests. Failed reads count too. The remaining allowance also limits
retries and the wait of each attempt inside a read. The timeout applies per
socket wait, so a slowly dripping body can still pass the deadline. Once the
allowance is spent, the train starts no more producer reads in that
repository. This leaves time for later repositories when many runs are slow to
read.

The train keeps paths ending in `.yml` or `.yaml` intact. Otherwise it strips
the suffix starting at the last `@`. It refuses paths with an appended ref
that contains `@` or ends in `.yml` or `.yaml`. It compares the resulting path
with the paths in `regenerate_workflows` and downloads the first allowed match.

The input accepts up to ten space-separated paths. It defaults to
`.github/workflows/regenerate.yml` and `.github/workflows/generated-files.yml`.
An empty list accepts none.

## Consequences

A caller with another producer file name must set `regenerate_workflows`.
The train skips a readable but unapproved workflow and checks the next
artifact on the page. It never falls back to an older artifact after an
unreadable run. The [train tests](../../tests/test_merge_train.py) cover
both outcomes.

The check names the workflow file and does not judge its content. Whoever can
push to the dependency branch can edit an allowed workflow there, or add one
under an allowed path, and choose what it uploads. A run started by a caller
workflow carries the path of the caller, so an allowed caller also vouches for
the reusable workflows it calls. The file list on the default branch remains
the limit on what such a run can change.
