<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0158: A review label does not stop regeneration

- **Status**: Accepted (amends [ADR-0032](0032-the-merge-train-commits-generated-files.md))
- **Date**: 2026-12-30
- **Authors**: Lusoris

## Context

A dependency update can fail checks because its generated files are stale.
Reviewers need the updated files and the checks on the resulting commit
while the pull request still waits for review.

## Decision

The [workflow](../../.github/workflows/merge-train.yml) accepts a comma-separated
list of `review_labels`, defaulting to `ai-review-open,ai-review-pending`.
Only names in `hold_labels` have an effect. The train still does not land, arm
or queue a pull request that carries one. A label set on a pull request that is
already in the merge queue does not take it out.

The verdict of the [train](../../tools/merge_train.py) names at most one hold
label. For regeneration the train checks every hold on the pull request: it must
have read all labels, and every hold must be a review label. A security or
session hold stops regeneration even when `review_labels` names it, also one the
train applies in the same sweep. Release branches, release labels and reserved
branch prefixes still exclude an update.

## Consequences

The train can commit changed files while review is open. As in
[ADR 0032](0032-the-merge-train-commits-generated-files.md), a sweep commits
generated files to at most one pull request of a repository. If the files
already match, the review hold still prevents landing
(`test_review_labels_regenerate_without_landing`). An empty `review_labels`
makes every hold block regeneration
(`test_review_labels_only_relax_configured_holds`).

## Verification

In [the train tests](../../tests/test_merge_train.py),
`test_review_labels_regenerate_without_landing` checks the single commit
and the clean head with current files. `test_regeneration_checks_every_hold_label`
and `test_regeneration_needs_complete_review_labels` cover a second hold and
an incomplete read, with and without a hold among the labels read. `test_review_label_cannot_hide_a_reserved_branch` checks
release and reserved updates. `test_new_train_hold_stops_review_label_regeneration`
checks a hold applied during the sweep.
