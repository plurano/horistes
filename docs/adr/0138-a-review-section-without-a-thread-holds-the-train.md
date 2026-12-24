<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0138: A review section without a thread holds the train

- **Status**: Accepted (amends [ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md))
- **Date**: 2026-12-24
- **Authors**: Lusoris

## Context

[ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md) holds a pull
request while a bot's review body has an unanswered finding. For CodeRabbit it
reads the counts of the older body layout, and takes a body with a
`Review info` block as clean.

In the newer layout every body ends with that block. Findings without a review
thread are in sections and groups that the rule did not know. On 2026-12-24
this repository had 145 CodeRabbit review bodies. The rule called 40 of them
clean although they had a finding without a thread. In 33 of the 40 it was in an
`Architecture Findings` section, and pull request 312 landed with such a finding
unanswered.

## Decision

The [train](../../tools/merge_train.py) reads the sections and groups of a
CodeRabbit body and knows which of them are harmless:

- The headings `Review comments`, `Actionable comments` and `Inline Comments`
  announce findings that have their own threads. The forge already blocks the
  merge while a thread is open, where its rules require resolved threads.
- The group labels `Critical`, `Major`, `Minor`, `Trivial` and `Failed` are
  severities of such findings, or failed pre-merge checks.

Any other heading or label is a finding, so the pull request waits until an
answer names the review. This includes `Architecture Findings`,
`Outside the diff`, `Outside diff`, `Nitpick` and `Additional comments`.

Text inside a closed code fence does not count, because CodeRabbit repeats its
findings there as a prompt. A fence that never closes makes the body a finding.

The checks of [ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md)
stay in place, and so does its way to answer a review.

## Consequences

- More pull requests wait for an answer. Of the 145 bodies above, the new rule
  holds the 40 and every body that the old rule held.
- A section or label that CodeRabbit adds later holds pull requests until
  someone adds it to the list. That costs an answer, not a missed finding.
- Failed pre-merge checks do not hold a pull request through the review body.

## Alternatives

- A list of the sections with findings would miss the next new section in the
  same way.
- Holding on every CodeRabbit body would also ask for an answer to reviews
  whose findings all have threads.

## Verification

[The merge train tests](../../tests/test_merge_train.py) check both directions:

- `test_coderabbit_section_without_thread_is_a_finding` checks each section and
  label above, an unknown one, code fences and Windows line endings.
- `test_planted_coderabbit_architecture_body_held_until_answered` checks that
  the pull request stays open until the author's answer names the review.
