<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0131: The preset reads tool pins with digests

- **Status**: Accepted
- **Date**: 2026-12-22
- **Authors**: Lusoris

## Context

[ADR-0020](0020-shared-update-bot-values-as-a-preset.md) left file patterns
and package names to each repository. Several repositories now pin the same
tools in workflow environment variables or `tool-versions.env`. They put
the version on one line and archive checksums on the following lines.
Renovate's built-in managers miss these pairs.

The upstream [custom manager presets](https://docs.renovatebot.com/presets-customManagers/)
offer no preset for these six tools. `customManagers:githubActionsVersions`
requires a `# renovate:` comment with a datasource and dependency name.
The pins carry no such annotation, and the preset does not read
`tool-versions.env`.

## Decision

[default.json](../../default.json) makes one exception to ADR-0020. Six
[regex managers](https://docs.renovatebot.com/modules/manager/regex/) look up
GitHub releases for cargo-deny, cargo-semver-checks, gitleaks, golangci-lint,
trivy and cargo-mutants. Each manager names one upstream repository and
requires the same tool prefix on the version and checksum lines. This keeps
image pins and standalone versions out of archive updates.

The managers capture only the numeric `currentValue`. They strip an optional
`v` from release tags so cargo-deny's bare tags and the other tools' prefixed
tags both yield the version stored in the file. The first checksum identifies
the pin. The repository's regenerate workflow recomputes all platform digests.

A `# sha256-of:` comment between the lines can repeat the version in a URL.
Renovate 45.39.0 [replaces every occurrence by default](https://github.com/renovatebot/renovate/blob/45.39.0/lib/workers/repository/update/branch/auto-replace.ts#L285-L301).
The preset sets [`autoReplaceGlobalMatch`](https://docs.renovatebot.com/configuration-options/#autoreplaceglobalmatch)
to `false` for these six packages under `custom.regex` and `github-releases`.
The first occurrence is always the version assignment.

## Consequences

Without regeneration, the proposal fails its checksum check. Repositories
that restrict `enabledManagers` must include `custom.regex`. Renovate merges
[`customManagers`](https://docs.renovatebot.com/configuration-options/#custommanagers)
from both files, so consumers remove local managers for the same lines.
The tagged pins in [this repository](../../renovate.json) keep the release
attachment managers from
[ADR-0036](0036-the-update-bot-moves-pinned-release-tools-and-checksums.md).

[The update bot tests](../../tests/test_update_bot.py) replay both file
formats, remove each manager in turn and check that no shared manager
claims a pin in this repository. The [preset key list](../../.config/preset-keys.json)
records the new manager and package rule keys for consumers that validate them.

## Revisit trigger

Revisit the managers when an upstream preset recognises both unannotated
formats and can leave archive checksums to the repository.
