<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0144: A hold label takes an entry out of the queue

- **Status**: Accepted (amends [ADR-0138](0138-a-review-section-without-a-thread-holds-the-train.md))
- **Date**: 2026-12-25
- **Authors**: Lusoris

## Context

[ADR-0122](0122-the-train-disarms-an-armed-pull-request-a-hold-label-covers.md)
turns off auto-merge on a pull request with a hold label. It did not cover the
merge queue that public organisation repositories use since
[ADR-0107](0107-public-organisation-repositories-land-through-the-merge-queue.md). The
train took an entry out of the queue for a required status, a release age or a
hold from a review, but not for a label. An entry that got a hold label stayed
and landed once its checks passed.

## Decision

A hold label ends the queue entry. `disarm_red_scanning` in
[`tools/merge_train.py`](../../tools/merge_train.py) takes an entry with a label
from `hold_labels`, or with a managed security or session hold label, out of the
queue. A label list that was not read in full counts as a hold, as it does for
an armed pull request. For the same reason the train neither queues nor merges
a pull request whose labels it could not read in full.

## Consequences

- The forge can still land an entry between the label and the next sweep. A person
  who must stop it at once removes the entry on the forge.
- An entry with a hold label of the train that nothing needs any more leaves the
  queue in the same sweep that removes the label. A later sweep can queue it again.
- The train reads the oldest open pull requests up to its read limit. An entry past
  that limit stays in the queue.
- A sweep with the switch off takes no entry out of the queue.
- A pull request that the forge lists on two pages is taken out once: the train
  keeps one row for each number.
- When the forge refuses to take one entry out, the train still tries the other
  held entries until the time for holds is over, as
  [ADR-0138](0138-a-review-section-without-a-thread-holds-the-train.md) says.

## Alternatives

- **Block the landing with a required check that reads the labels.** It closes the
  time before the next sweep, but each repository then needs that check on the
  pull request and on the queue's commit.

## Revisit trigger

Reconsider when an entry lands with a hold label that was set before the last
sweep.
