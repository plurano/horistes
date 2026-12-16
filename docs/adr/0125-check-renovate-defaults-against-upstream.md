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
with the release tag, source file and line. The [weekly workflow](../../.github/workflows/renovate-defaults.yml)
runs [the checker](../../tools/renovate_defaults.py) on the latest release's
option declarations. It compares values by option and field so line moves alone pass.
Only object literals directly in the single top-level `const options` array
count as declarations. The checker rejects duplicate recorded names and
spreads or computed keys that could override a recorded option.

## Consequences

Local tests stay offline. A missing or changed literal fails the workflow and
names the affected fact. Review the preset and the emulation before refreshing
the fixture. The latest release may differ from the version deployed by the app.
