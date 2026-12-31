<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0140: The bot merges non-major updates after their age

- **Status**: Accepted
- **Date**: 2026-12-24
- **Authors**: Lusoris

## Context

[ADR-0019](0019-update-proposals-from-renovate-configured-here.md) and
[ADR-0020](0020-shared-update-bot-values-as-a-preset.md) kept `automerge` off,
so every update waited for the merge train or a person, in every repository
that extends the preset. The maintainer decided on 2026-12-24 that updates
merge by themselves and that a major update stays a proposal.

The three days after a release have to keep holding. Renovate has two ways to
merge, and they treat the release age differently (read in Renovate 45.51.1):

| Way | Setting | What decides the merge |
| :--- | :--- | :--- |
| the forge merges | `platformAutomerge: true`, the default | the required checks only |
| Renovate merges | `platformAutomerge: false` | every check and status on the branch |

Renovate reports the release age as the status `renovate/stability-days`,
which is not a required check. `internalChecksFilter: strict` normally opens no
pull request before the age is met, but not in every case. For a digest update
it checks the date of the version the digest belongs to, and the new digest
itself has no date. The pull request then opens while the status is still
pending. On 2026-12-24 `plurano/goenvoy` pull request 528 (`golang.org/x/exp`)
was open in that state. Armed on the forge, it would merge as soon as the
required checks pass.

## Decision

- An update that has to wait for its release age and has no known release date is
  never merged by the bot, whatever its type. Its age stays pending for good.
- The bot merges `minor` and `patch` updates that have a date or wait for no
  age. This covers own releases and vulnerability fixes of these types.
- The bot merges `digest`, `pin` and `pinDigest` updates of own releases only,
  because those wait for no age. For most others Renovate knows no release
  date. It then reports `renovate/stability-days` as pending for good, and one
  such update holds back its whole batch. They stay proposals in a batch of
  their own per manager, `{{manager}} pins and digests`. The merge train lands
  them three days after the pull request opened.
- Digests of outside Go modules follow the same rule. Renovate dates one only
  when the module proxy lists a newer version for it. A digest ahead of the
  proxy, or past the last tag, has no date.
- The top-level `automerge` stays `false`. Major updates, replacements,
  rollbacks and lock file refreshes stay proposals, also when they fix a
  vulnerability.
- `platformAutomerge` is `false`. Renovate merges on one of its own runs, and
  only while no check or status on the branch is pending or failed.
- `internalChecksFilter` is written out as `strict`, so a changed default
  cannot open young updates.
- Digest updates of outside container images are not merged by the bot. They
  have no release age
  ([ADR-0078](0078-docker-digest-updates-wait-for-no-release-age.md)), so an
  image pushed minutes earlier would merge. They get their own batch, because
  one update that may not merge stops the merge of its whole batch. The merge
  train lands them three days after the pull request opened.
- The Praetor engine pin is not merged by the bot, because its green checks do
  not show that the repository was adopted again with that engine
  ([ADR-0142](0142-the-preset-reads-the-engine-pin.md)).
- Image names under a registry name reserved for examples
  ([RFC 2606](https://www.rfc-editor.org/rfc/rfc2606)) are not looked up. No
  such registry exists, and each lookup left a warning on the dashboard.

[ADR-0062](0062-dependency-updates-wait-while-a-security-update-is-open.md) stays as it is.

### Alternatives

- **Let the forge merge and make `renovate/stability-days` a required check.**
  The status exists only on pull requests of the bot, so every other pull
  request would wait for it forever.
- **Merge outside image digests as well.** Needs an age for a digest first.
- **Accept updates without a date (`minimumReleaseAgeBehaviour:
  timestamp-optional`).** A tag moved minutes earlier would then merge at once.
- **Put `automerge` into `vulnerabilityAlerts`.** Renovate forces that block
  onto every fix, so a major fix would merge as well.

## Consequences

- **Positive**: a non-major update whose age is met and whose checks are green
  merges without a person or the merge train.
- **Negative**: in a repository without the merge train, a person merges the
  pin and digest updates of outside projects.
- **Negative**: Renovate knows no release date for outside images outside Docker
  Hub. It proposes their version updates only on request, and the bot does not
  merge them after the request either
  ([ADR-0117](0117-undated-images-outside-docker-hub-keep-the-waiting-time.md)).
- **Negative**: a merge waits for the next run of the bot instead of following
  the last check at once.
- **Negative**: Renovate does not know the rules of the merge train. It merges
  such an update although it has a hold label (`do-not-merge`, `hold`), a status
  that only the train requires is absent
  ([ADR-0076](0076-train-holds-on-a-required-status.md)), or the train has not
  verified the release age of each changed file itself. A draft, the label
  `stop-updating`, a rule of the forge or a package rule of the repository stops
  the merge; the [guide](../renovate.md#stop-a-merge-by-the-bot) names the
  exceptions of the label. The train makes other
  updates drafts while it serves a security update
  ([ADR-0062](0062-dependency-updates-wait-while-a-security-update-is-open.md));
  until its run has done so, the bot can still merge one of them.
- **Negative**: Renovate waits for optional checks too, so one that never
  finishes or always fails holds the merge.
- **Negative**: a repository that sets `platformAutomerge: true` itself loses
  the protection described above.
- **Neutral**: Renovate rebases an update it may merge when the branch is
  behind, which costs extra check runs in a busy repository.
- **Neutral**: a repository without any check merges nothing, because Renovate
  reads a branch without checks as pending.

`merge_problems` in
[`tests/test_update_bot.py`](../../tests/test_update_bot.py) holds the merge
decision for each type of update. It refuses each setting that would merge too
early, a merge of an undated pin or digest, and a batch that mixes updates the
bot merges with updates it does not.

## Revisit trigger

Reconsider `platformAutomerge` when Renovate opens no pull request while
`renovate/stability-days` is pending. Reconsider undated pin and digest updates
when Renovate dates a digest by its own push.

## References

- [Renovate configuration options](https://docs.renovatebot.com/configuration-options/),
  read 2026-12-24: `platformAutomerge`, `automergeType`, `automergeSchedule`,
  `minimumReleaseAge`, `internalChecksFilter`.
- Renovate 45.51.1 source, read 2026-12-24:
  `workers/repository/process/lookup/digest`,
  `workers/repository/update/branch/status-checks`,
  `workers/repository/update/pr/automerge` and `getBranchStatus` in
  `modules/platform/github`.
