<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0130: The train checks the artifact producer

- **Status**: Accepted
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
It checks unexpired matches for the head commit and branch newest first.
It reads each run, strips any `@ref` suffix and compares the full workflow path
with the paths in `regenerate_workflows`. It downloads the first allowed match.

The input accepts up to ten space-separated paths. It defaults to
`.github/workflows/regenerate.yml` and `.github/workflows/generated-files.yml`.
An empty list accepts none.

## Consequences

A caller with another producer file name must set `regenerate_workflows`.
A newer upload from another workflow cannot hide an allowed match on the
same page. A failed run read stops selection for that pull request. The
[train tests](../../tests/test_merge_train.py) cover both outcomes.

The check names the workflow file and does not judge its content. Whoever can
push to the dependency branch can edit an allowed workflow there, or add one
under an allowed path, and choose what it uploads. A run started by a caller
workflow carries the path of the caller, so an allowed caller also vouches for
the reusable workflows it calls. The file list on the default branch remains
the limit on what such a run can change.
