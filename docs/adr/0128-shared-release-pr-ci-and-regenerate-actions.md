<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0128: Shared release PR CI and regeneration actions

- **Status**: Accepted
- **Date**: 2026-12-21
- **Authors**: Lusoris

## Context

Three consumers maintain overlapping CI scripts. The release PR checks in
`plurano/goenvoy` and `plurano/golusoris` diverged on author filtering,
retries and late runs. The regeneration scripts in `plurano/amussis` and
`plurano/golusoris` package different build outputs for the same
[merge train](0032-the-merge-train-commits-generated-files.md). A change to
either contract requires each copy to keep up.

## Decision

Publish two composite actions alongside the [shared installers](0058-shared-installer-actions.md).

- [release-pr-ci](../../actions/release-pr-ci/action.yml) selects open PRs with
  the `autorelease: pending` label and a `release-please--` branch in the
  caller's repository. It warns once per invocation when the list reaches
  30 labeled PRs and once per head that reaches 100 runs.
  The author varies with the release token. With `expected: true`, any
  eligible PR satisfies the wait. With `expected-branches` (up to 30
  whitespace-separated release branch names), the action processes all
  listed heads before failing with the names still missing after polling.
  To support Bash 3.2, the action scopes `nocasematch` to the repository owner
  and name, keeping commit and branch matches exact even on a shared commit.
  Only matching `action_required` runs receive approval.
  If a run lookup exhausts its retries or an approval fails, the action reports
  the branch and commit and finishes the remaining runs on the page and the
  other heads before exiting with status 1.
  A failed initial PR listing stops the action immediately, while a later
  failure ends the wait and preserves the last successful list for approvals
  and missing-branch reporting before the action exits with status 1.
  A missing run produces a notice and can be approved on the next invocation.
- [regenerate](../../actions/regenerate/action.yml) runs a consumer's ordered
  argument lists from a clean checkout. Before starting, it compares
  `HEAD` with the `GITHUB_SHA` used to name the artifact and rejects paths
  excluded by Git ignore rules, even if already tracked. The `check` command
  applies the same ignore check and `write` repeats it after generation.
  To prevent late writes, the action kills the POSIX process group on
  exit or timeout, while platforms without group signaling can kill only
  the direct child on timeout.
  An optional pass budget lets dependent outputs converge.
  Only changed regular files declared in `.github/generated-files` enter
  the artifact. Because the train commits only file contents, the action
  rejects staged or unstaged executable-bit changes relative to `HEAD`
  and any new executable, including untracked files.
  On filesystems without executable bits, the comparison fails closed and
  rejects changes to outputs tracked as `100755`.
  The action reserves space for ZIP metadata and DEFLATE expansion within
  the 16 MiB download cap.
  The [train reader](../../tools/merge_train.py) independently checks the head,
  paths, lengths and digests against the default branch's declaration.

## Consequences

Consumers pin each action to a full commit
([ADR-0002](0002-versioning-and-pinning.md)). Until the first release this is a
commit of the default branch with no version comment
([ADR-0024](0024-public-before-the-first-release.md)); afterwards it is the
commit of a release tag, with the tag in the version comment. The [caller examples](../../README.md#actions) show the
permissions and inputs. The approval job needs Bash and the GitHub CLI.
The generation job needs Git, Python 3.12 or newer and the consumer's toolchain.

Consumers retain their own commands for module tidying, Scalar bundles,
dependency pins and other build steps. These commands run with the job's
access, so the caller uses a read-only checkout job without persisted
credentials. The train remains responsible for committing the files.

The [release tests](../../tests/test_release_pr_ci.py) record approval requests
against a stub. The [regeneration tests](../../tests/test_regenerate_action.py)
pass a ZIP of the output through the train's artifact validator.
