<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0122: The train disarms an armed pull request a hold label covers

- **Status**: Accepted
- **Date**: 2026-12-10
- **Authors**: Lusoris

## Context

With `required_status` and `review_bots` empty, `updatable` in the
[merge-train workflow](../../.github/workflows/merge-train.yml) can arm
auto-merge on a BEHIND pull request the train updates. The verdict
`labelled <name>` blocks landing and arming for labels in `hold_labels` and
for the managed security and session hold labels. Only red code scanning,
a review-body hold or a required-status hold could turn off auto-merge.
Auto-merge can stay armed through a push by someone with write access, so
the forge could merge a pull request with a hold label once its required
checks passed. [GitHub auto-merge documentation](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request)

## Decision

`disarm_red_scanning` in [`tools/merge_train.py`](../../tools/merge_train.py)
disables auto-merge on an armed pull request carrying a hold label. Red
code scanning, review-body holds and required-status holds keep priority
in the summary. When the label is the cause, the summary records
`disarmed: labelled <name>` using the first matching label in sorted order.

`re_arm_drifted` skips pull requests carrying those same labels, so a title
change cannot re-arm a pull request disarmed earlier in the sweep.
Both steps treat a label connection read short of its `totalCount` as a hold
because the hold label may be past the first page.
The arming step also skips a pull request whose labels were not fully read.

## Consequences

- A pull request read with a hold label ends each successful sweep unarmed.
- A pull request with an incomplete label read stays disarmed until its labels fit one page.
- After the hold label is removed, the train can arm the pull request on a
  later update or land it directly when it is CLEAN.
- The forge can still merge an armed pull request between a push and the
  next sweep. The calling workflow's cron cadence determines that window.
- Issue 273 covers the regeneration wait on a held armed pull request; this
  record leaves `regenerate()` to it.

## References

- [ADR-0064](0064-an-armed-pull-request-is-re-armed-when-retitled.md): the re-arm after a
  title change that now skips a held pull request.
- [ADR-0068](0068-the-train-holds-on-failed-code-scanning.md),
  [ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md) and
  [ADR-0076](0076-train-holds-on-a-required-status.md): the holds that already disarmed.
- Issue 281: the armed pull request that keeps auto-merge after a hold label appears.
- Fleet decision k8s-train-armed-hold-20261210, 2026-12-10 (paraphrased): the train sweep
  disarms an armed pull request whose labels hit the hold set, one fix for every hold label in
  every fleet repository.
