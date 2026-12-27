<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0137: Queued runs without jobs leave the release count

- **Status**: Accepted (amends [ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md))
- **Date**: 2026-12-23
- **Authors**: Lusoris
- Amended by [ADR-0138](0138-a-review-section-without-a-thread-holds-the-train.md): a read ends at its deadline in every part of the answer, so a slow part no longer overruns it.

## Context

[ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md) subtracts all
queued workflow runs of a repository from its ready batch. The forge can keep a
run in the queue that has no jobs and never starts. With the default batch of
one, a single such run holds back every release.

In one repository a `push` run and a `dynamic` run of code scanning, both from
2026-12-07, were still queued without jobs on 2026-12-23, and eight drafts
waited for them. A run that waits for a runner is different: it has queued jobs.

## Decision

The [train](../../tools/merge_train.py) takes a queued run out of the count when
all of these hold:

- its event is `workflow_dispatch`, `push` or `dynamic`
- it is on its first attempt and was last updated more than six hours ago
- its jobs page shows a count of zero and an empty list
- a second read of the run, after the jobs, still shows a queued first attempt
  that was last updated more than six hours ago

Runs of other events always count. No run of another event was measured to stay
queued without jobs. If one does, it still holds releases back.

A read that is refused, fails or gives an unusable answer leaves the run in the
count, and the summary names the run and the reason. The same holds for a run
whose ID, attempt or times in the run list are unusable. The train reads jobs
only while no slot is free and the runs left to check could open one. From 300
seconds before the end of the sweep budget no such read starts. A read that
started before is given up when a further part of the body arrives after that
point, and the text of an error answer follows the same rule. The train looks at
the clock only between parts of the body, so such a read can still end later.
Each single wait for the forge is at most 30 seconds, but reading one part can
take several waits, so a read can overrun by more than that. The 300 seconds are
kept for the run cancels of
[ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md), but this rule
does not guarantee them.

The producer reads of [ADR-0130](0130-the-train-checks-the-artifact-producer.md)
use the same body reader with their own deadline. Such a read is now given up
when a further part of its body, or of an error text, arrives after that
deadline. A body that is complete in its first part is still used. A read that
is given up makes the run unreadable, so the generated-file update waits for a
later sweep.

When the forge gives no usable total, the train counts the runs on the page. If
that page is full, more runs may follow, so no run leaves the count. The summary
still names the runs on it whose ID, attempt or times are unusable.

## Consequences

A draft is released although a run without jobs stays in the queue. Leaving the
count does not cancel the run; runs on the head of a held draft still follow
[ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md). The summary
names each run that left the count.

The [train tests](../../tests/test_merge_train.py) cover each event, a run with
a job, a run that was re-run, an unusable entry in the run list, and unusable
answers to both reads.
