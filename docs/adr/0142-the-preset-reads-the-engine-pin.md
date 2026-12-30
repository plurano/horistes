<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0142: The preset reads the engine pin

- **Status**: Accepted
- **Date**: 2026-12-24
- **Authors**: Lusoris

## Context

A repository that adopts the Praetor engine pins it by commit in a workflow, as
`PRAETOR_REF` or `PRAETOR_COMMIT`. Renovate finds such a pin only with a custom
manager. The engine wrote that manager into the `renovate.json` of each
adopter, together with two rules that every adopter repeats: no proposal for
engine packages, and none for the files the engine writes.

A fix therefore needed one pull request per repository. In a survey on
2026-12-24 most copies still asked for the commit of `HEAD`, which Renovate
cannot resolve, at the former address of the engine. They found no update at
all. The maintainer decided that these parts live here once and that the engine
stops writing its copy for repositories that extend this preset.

## Decision

- [`default.json`](../../default.json) carries the manager
  `praetor-workflow-engine-pin`. It reads a `PRAETOR_COMMIT` of 40
  lowercase hex digits or a `PRAETOR_REF` of 7 to 40 hex digits in
  `.github/workflows/` and follows the branch `main` of `tekmora/praetor`.
- One rule turns off proposals for the other engine packages. The pin is
  looked up by its repository address, which that rule does not name.
- One rule turns off proposals for `.devcontainer/devcontainer.json` and
  `.devcontainer/Dockerfile.praetor`, the two files the engine writes
  everywhere. Files it writes only in some repositories stay in the rule of
  that repository.
- [ADR-0132](0132-the-engine-pin-skips-the-waiting-time.md) applies to the
  pin: it waits for no release age and stays its own proposal.
- The bot does not merge the pin, although it waits for no release age
  ([ADR-0140](0140-the-bot-merges-non-major-updates-after-their-age.md)). The
  pin alone does not renew the files the engine writes, and in some
  repositories no check runs the pinned engine. The checks then stay green
  while the hooks run another engine.
- The rule key `matchFileNames` is new in the preset.
  [ADR-0131](0131-the-preset-reads-tool-pins-with-digests.md) had left out new
  rule keys because some consumers refuse a key they do not know. The
  [preset key list](../../.config/preset-keys.json) names those consumers, and
  the change text tells them.

### Alternatives

- **Repair every copy.** The next change would need the same pull requests
  again.
- **A second preset file for adopters only.** Every repository would have to
  add it to `extends`. A repository without an engine pin gives the manager
  nothing to match.

## Consequences

- **Positive**: a change of the manager or of the two rules reaches every
  repository that extends the preset with the next run of the bot.
- **Neutral**: until the engine removes its copy, a repository has the manager
  twice. Both copies use the same name, so they lead to one branch and one
  changed line. An old copy that asks for `HEAD` keeps its lookup warning on
  the dashboard until it is removed.
- **Negative**: the merge train does not know this rule. Where it serves a
  repository, it still lands a green pin update three days after the pull
  request opened, unless a hold label keeps it.
- **Negative**: a repository that reads the same line with a manager of its own
  under another name gets two proposals. It removes its own manager.
- **Negative**: a repository that maintains its own
  `.devcontainer/devcontainer.json` gets no proposals for it. It adds a rule
  with that file name and `enabled: true`.
- **Negative**: a repository that restricts `enabledManagers` must include
  `custom.regex`.

[The update bot tests](../../tests/test_update_bot.py) read the pin of this
repository with the manager, refuse branch names, shortened `PRAETOR_COMMIT`
values and commented-out lines, and hold both rules to exactly these packages
and files.

## Revisit trigger

Revisit when the engine no longer pins itself by commit in a workflow, or when
it writes other files into every repository.

## References

- [Renovate custom regex manager](https://docs.renovatebot.com/modules/manager/regex/)
  and [`matchFileNames`](https://docs.renovatebot.com/configuration-options/#packagerulesmatchfilenames),
  read 2026-12-24.
- Lookup dry runs with Renovate 45.50.3 on 2026-12-24 against five adopters:
  without a copy, with a copy that follows `main`, with a copy that asks for
  `HEAD`, and with a manager under another name.
