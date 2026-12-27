<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0107: Public organisation repositories land through the merge queue

- **Status**: Accepted
- **Date**: 2026-12-24
- **Authors**: Lusoris

## Context

The rule set of this repository requires a branch to contain the newest default
branch before it lands. After every landing, each other open pull request has to
take in the default branch and run all its checks again. Where the rule set also
demands linear history, the train leaves that step to a person (`updatable` in
[`merge-train.yml`](../../.github/workflows/merge-train.yml)).

GitHub's merge queue does this work itself. It builds each entry on top of the
newest default branch, runs the required checks on that commit and lands it. It
is free for public repositories that an organisation owns. A private one needs
GitHub Enterprise Cloud
([Managing a merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)).

Two parts exist already:

- The train adds a clean pull request to the queue where the default branch has
  one ([ADR-0034](0034-the-merge-train-queues-where-the-branch-has-a-merge-queue.md)).
- The engine writes the queue's rule set when a repository sets
  `merge_queue: true` under `overrides.branch_protection` in `.standards.yaml`.

The public repository `vidiko/vmafx` has a queue and keeps the strict rule. These
facts were read there on 2026-12-24:

- A pull request that is behind but has green required checks reads `CLEAN`, so
  the train can queue it as it is. One with a red required check reads `BEHIND`.
- The landed commit is the commit the queue tested. It has one parent and a valid
  signature of the forge.
- Its headline is the pull request title and number, and it keeps the
  `Signed-off-by` lines.
- The forge adds a `Co-authored-by` line when a commit has another author than
  the pull request, and on pull requests of a bot.

## Decision

Public repositories owned by an organisation land through GitHub's merge queue.
This repository goes first. The others follow after its first landings are read
back.

1. **The engine writes the queue.** A repository declares the key above. It adds
   no rule set of its own and keeps the queue values the engine writes.
2. **Every required check runs for the queue.** A workflow that reports one has
   the `merge_group` trigger before the key is set. In this repository
   `codeql.yml` and `pins.yml` were the last two to get it. Without it the engine
   drops the check from the rule set, and a check that stays required holds the
   queue until its time limit. `tests/test_merge_queue.py` holds the triggers and
   the required checks together.
3. **Sign-off and credit are judged on the pull request.** That check has to pass
   before a pull request can enter the queue. On the queue's commit the job only
   reports that. The gate judges the same rules in `tests/test_commit_messages.py`
   and passes over them on a `merge_group` or `push` run, because the commit there
   is the forge's own. The forge writes it under its own profile name for the
   author, which need not match the name in the sign-off.
4. **The forge writes the squash message.** The repository sets
   `squash_merge_commit_title` to `PR_TITLE` and `squash_merge_commit_message` to
   `COMMIT_MESSAGES`. The first gives the headline the train writes today, also
   for a pull request with one commit.
5. **The forge's co-author line is accepted on the default branch.** It names the
   author of a commit whose sign-off and credit were already judged. A
   `Co-authored-by` line in a commit of the pull request is still refused
   ([ADR-0129](0129-the-pull-request-range-judges-credit.md)).
6. **A repository with `required_status` waits.** It declares the key only when
   its status writer also reports on the queue's commits
   ([ADR-0076](0076-train-holds-on-a-required-status.md)).

Private repositories and those of a personal account keep the train's own
landing, with the message it writes
([ADR-0037](0037-the-merge-train-writes-the-squash-message.md)).

## Consequences

- An open pull request no longer needs the default branch merged into it, or its
  checks and review repeated, only because another one landed.
- The required checks run once more for each landing, on the queue's commit.
- The train keeps its direct path, because private repositories need it.
- Git reads trailers from the last paragraph only. If the last listed commit is an
  unsigned clean merge, the squash commit can end without a sign-off trailer,
  although the sign-off lines stand above it.
- The train can no longer keep `Co-authored-by` off the default branch where a
  queue lands.
- No test reads the final squash message when it lands, also not one written by
  hand on the forge.
- A lander's lease
  ([ADR-0065](0065-the-train-yields-to-a-lander-lease.md)) holds back only what
  the train has not queued or armed yet. Security updates and the next pull
  request of the lease's own order
  ([ADR-0085](0085-the-train-holds-a-retried-red-pull-request.md)) still go in.
  The lease takes nothing out of the queue and disarms nothing. An entry can
  still land, and a pull request armed earlier can still enter the queue. So a
  lander relies on the landing order only when the queue is empty and no other
  open pull request is armed.
- Setting the key back does not remove the queue. Its rule set is deleted on
  GitHub by hand.

## Alternatives

- **Keep direct landing everywhere.** Every landing then costs each other open
  pull request a merge, a run and often a review.
- **Drop the strict rule without a queue.** Two pull requests that pass alone can
  then break the default branch together.
- **Judge sign-off again on the queue's commit.** The check compares author and
  sign-off, and would refuse commits only because the forge wrote another
  spelling of the name.
- **Take the squash body from the pull request text.** It carries no sign-off.

## Migration

The triggers are on `main`, and `.standards.yaml` sets the key together with this
record. The committed rule set stays as it is, with its strict rule, because the
engine keeps the queue in a rule set of its own.

The push gate compares the key with the rules on GitHub and refuses either one
without the other. So the queue starts just before the branch with the key is
pushed:

1. Set the two squash settings, run the engine's `sync --remote` from that branch
   and read both back. The branch must require no check that `main` does not run.
2. Read back the first landings: all required checks ran on the queue's commit,
   that commit landed, and its message has the headline and the sign-off lines.

Until this change lands, a push of any other branch fails the same comparison. An
older branch takes in `main` before its next push.

The other public organisation repositories then do the same, triggers first.

## Revisit trigger

Reconsider when a queue landing lacks a sign-off line, when the queue removes
entries because a check never reported, or when GitHub offers the queue for
private repositories without Enterprise Cloud.
