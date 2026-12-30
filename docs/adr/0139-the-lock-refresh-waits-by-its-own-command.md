<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0139: The lock refresh waits by its own command

- **Status**: Accepted
- **Date**: 2026-12-24
- **Authors**: Lusoris
- **Amended by**: [ADR-0146](0146-the-lock-refresh-waiver-is-a-preset-of-its-own.md)

## Context

The preset holds every update for three days after its release
([ADR-0019](0019-update-proposals-from-renovate-configured-here.md)). The weekly
refresh of [`requirements/tools.txt`](../../requirements/tools.txt) covers many
packages and has no single release date. Under Renovate's default
`timestamp-required` behaviour such an update stays pending for ever.

Renovate can hand the waiting time to the package manager instead
(`minimumReleaseAgePackageManagerSync`). It does not support `pip-compile`
there, so that option does not release this refresh.

The lock file has its own waiting time. `uv` compiles it with
`--exclude-newer=P3D` and leaves out every release younger than three days.
Renovate repeats the command it finds in the header of the lock file.

## Decision

One package rule in [`renovate.json`](../../renovate.json) sets
`minimumReleaseAge` to `null` for update type `lockFileMaintenance` of manager
`pip-compile`. It is not in the shared preset: a repository may only do this
when its own lock command has the cutoff and a required check holds it.

Here `cutoff_problems` in
[`tests/test_update_bot.py`](../../tests/test_update_bot.py) is that check, and
it runs in the required Verification gate. It reads the command in the header of
every tracked lock file the bot refreshes, in any folder, and fails unless:

- `--exclude-newer=P<days>D` is there exactly once, with three days or more
- no `--exclude-newer-package` gives one package another cutoff

`uv` also reads its configuration files. The same gate therefore refuses an
`exclude-newer` setting at any depth of a tracked `uv.toml` or of the `uv` table
of a tracked `pyproject.toml`. A cutoff on one package index, for example, wins
over the one in the command. The gate also refuses any other
`minimumReleaseAge` setting in `renovate.json`, and an `extends` below its top
level, because a preset named there could change the waiting time unseen.

Other ways to write a cutoff, such as `PT72H` or a date, are refused, although
`uv` accepts them. A date does not move with each refresh.

## Consequences

- The weekly refresh no longer waits in Renovate. It still needs green checks
  and a merge.
- Every other `pip-compile` update keeps the waiting time of the preset.
- The check reads the recorded command. It does not look up when each locked
  version was released, so a lock file edited by hand under an unchanged header
  passes it.

## Revisit trigger

Reconsider when Renovate supports `minimumReleaseAgePackageManagerSync` for
`pip-compile`, or when a locked version younger than three days reaches a pull
request.
