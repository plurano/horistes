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
  caller's repository. It checks the first 30 labeled PRs and warns when
  the list reaches that limit because more PRs may be pending.
  The author varies with the release token. Approval
  requires an `action_required` pull request run on the listed commit, branch
  and repository. Missing expected PRs fail after polling. A missing run
  produces a notice and can be approved on the next invocation.
- [regenerate](../../actions/regenerate/action.yml) runs a consumer's ordered
  argument lists from a clean checkout. Before starting, it compares
  `HEAD` with the `GITHUB_SHA` used to name the artifact and rejects paths
  excluded by Git ignore rules, even if already tracked. Each command has
  a deadline. An optional pass budget lets dependent outputs converge.
  Only changed regular files declared in `.github/generated-files` enter
  the artifact. The
  [train reader](../../tools/merge_train.py) independently checks the head,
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
