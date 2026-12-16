<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0125: Check Renovate defaults against upstream

- **Status**: Accepted
- **Date**: 2026-12-16
- **Authors**: Lusoris

## Context

The [weekly batch tests](../../tests/test_update_bot.py) model how Renovate
groups pin updates and updates open branches outside the schedule
([ADR-0099](0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md)).
A change in the hosted app can leave those tests passing with stale defaults.

## Decision

The emulation reads each default from [one fixture](../../tests/fixtures/update-bot/renovate-defaults.json)
that records the npm package, version, file and JSON path for each value.
The [weekly workflow](../../.github/workflows/renovate-defaults.yml) extracts
`renovate-schema.json` from the latest `renovate` npm package.
Renovate [generates this schema](https://github.com/renovatebot/renovate/blob/45.39.0/tools/docs/schema.ts)
from its option declarations. This lets [the checker](../../tools/renovate_defaults.py)
read `definitions.<option>.default` or a direct field of that default without
parsing TypeScript.

## Consequences

Local tests stay offline. A missing or changed literal fails the workflow and
names the affected fact. Review the preset and the emulation before refreshing
the fixture. The latest release may differ from the version deployed by the app.
