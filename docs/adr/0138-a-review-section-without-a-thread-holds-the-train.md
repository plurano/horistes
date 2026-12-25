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
thread are in sections and groups that the rule did not know. A replay of 280
CodeRabbit review bodies of this repository, read on 2026-12-25, shows 50 that
the earlier rule calls clean and the decision below holds. 35 of the 50 have an
`Architecture Findings` section, and pull request 312 landed with such a finding
unanswered. The other 15 have for example a group titled `Minor comments` or
labelled `Additional comments`.

## Decision

The [train](../../tools/merge_train.py) reads the headings of a CodeRabbit body
and the label and title of each group. It knows which of them are harmless:

- The headings `Review comments`, `Actionable comments` and `Inline Comments`
  announce findings that have their own threads. The forge already blocks the
  merge while a thread is open, where its rules require resolved threads.
- The group labels `Critical`, `Major`, `Minor`, `Trivial` and `Failed` are
  severities of such findings, or failed pre-merge checks. An empty label
  belongs to a decorative image.
- The group titles in `_CODERABBIT_GROUPS`, such as `Review info`, `Commits` and
  `Prompt to fix all issues`, describe the review itself. A group can also have
  only a count.

Any other heading, label or title is a finding, so the pull request waits until
an answer names the review. This includes `Architecture Findings`,
`Outside the diff`, `Outside diff`, `Nitpick`, `Additional comments` and
`Minor comments`.

Text inside a closed code fence does not count, because CodeRabbit repeats its
findings there as a prompt. A mark of a clean review does not count there
either, so an example cannot clear a body. The one exception is a count or a caution mark
outside HTML comments, which counts in a fence as well, as it did before. A
fence that never closes makes the body a finding.
The rule reads the body with its HTML comments. All 2,094 comments in the 280
bodies have one line, and none has a heading, a `<summary>` or a fence.

The checks of [ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md)
stay in place, and so does its way to answer a review.

One run read the reviews of at most `REVIEW_READS` (10) pull requests in a
repository. More held pull requests would now use up these reads in every run,
and a later one would never be read. So when more than ten wait, only the first
`REVIEW_FIRST` (5) go in serving order, security updates and the oldest first.
Every other pull request with auto-merge on is read as well. The train turns
auto-merge off on a pull request it has not read, and that costs a request too,
which can fail and stop the run for the whole repository. The rest of the ten
reads, and at least one, go to those without auto-merge. The number and the
attempt of the workflow run pick among them, a new draw each time.

## Consequences

- More pull requests wait for an answer. Of the 280 bodies above, the new rule
  holds 114: the 50, and the 64 that the old rule held.
- A section or group that CodeRabbit adds later holds pull requests until
  someone adds it to the list. That costs an answer, not a missed finding.
- With more than ten waiting pull requests, the sixth and later ones in serving
  order can stay unread for some runs. None of them has to wait for an older one
  to be answered. There is no fixed longest wait: a counter that moves with each
  run would skip the same ones again where runs are cancelled in a steady rhythm.
- No pull request loses auto-merge because it was not read. A run with many of
  them reads more than ten, up to the `PULL_LIMIT` pull requests it lists.
- The rule reads Markdown headings that start with `#`, and closed `<summary>`
  elements, also with attributes or in capitals. What can hide a section holds
  the pull request: a comment of several lines, a `<summary>` tag without its
  partner, a comment or a code fence in a `<summary>`, and a tag in or of a
  `<summary>` with `<` or `>` in an attribute. Before the title of a `<summary>`
  only tags, blanks, emoji and other signs outside ASCII are allowed. An ASCII
  sign can open a comment, code or a link that hides the end of the `<summary>`.
- Lines of three backticks or tildes count as a fence everywhere, also in raw
  HTML, where Markdown would show the text between them. A fence that opens
  behind a list or quote mark is not seen, and neither is a code block that is
  only indented.
- The rule does not see a section that is named only in bold, in a quote or in
  an HTML heading.
- Failed pre-merge checks do not hold a pull request through the review body.

## Alternatives

- A list of the sections with findings would miss the next new section in the
  same way.
- A higher limit of reads would only move the point at which held pull requests
  use all of them. Not counting held ones would leave the reads of a run without
  a limit.
- Holding on every CodeRabbit body would also ask for an answer to reviews
  whose findings all have threads.

## Verification

[The merge train tests](../../tests/test_merge_train.py) check both directions:

- `test_coderabbit_section_without_thread_is_a_finding` checks each section,
  label and title above, unknown ones, tag forms, code fences and Windows line
  endings.
- `test_planted_coderabbit_architecture_body_held_until_answered` checks that
  the pull request stays open until the author's answer names the review.
- `test_held_pull_requests_do_not_keep_a_later_one_unread` holds every pull
  request and checks that each one is read in some run, ten in each.
- `test_no_clean_pull_request_loses_auto_merge_unread` checks that a run with
  more than ten armed pull requests reads each and turns none off.
- `test_a_clean_mark_in_an_example_does_not_clear_a_review` checks each mark
  inside and outside a fence and a comment.
