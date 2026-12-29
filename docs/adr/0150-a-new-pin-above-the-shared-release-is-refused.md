<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0150: A new pin above the shared release is refused

- **Status**: Accepted
- **Date**: 2026-12-29
- **Authors**: Lusoris

## Context

[ADR-0149](0149-shared-modules-carry-their-dependencies.md) groups routine
updates in shared releases. A consumer can still raise a version in `go.mod`,
directly or on an `// indirect` line, or replace a package
(`test_planted_new_pin_with_committed_hub`, `test_indirect_pin`,
`test_package_replacement`).

## Decision

Run [`actions/hub-pins`](../../actions/hub-pins/action.yml) in consumer pull
requests. The caller supplies Go and checks out the base commit as part of
the history (`test_composite_step`, `test_bad_base`).

- Read shared names and inclusions from [`hub/modules.toml`](../../hub/modules.toml).
  Require the exact untagged preset for a direct shared module. One preset
  covers the modules it includes. Another hub preset of this repository
  fails; other presets do not matter
  (`test_wrong_or_missing_preset`, `test_extra_preset`, `test_root_includes_core`,
  `test_no_direct_shared_module`).
- Check only names in those lists that the shared release requests in
  `go mod graph`. If two of them carry a package, take the higher version.
  Judge direct and indirect requirements alike. A requirement passes if
  something asks for that exact version, other than the changed pins and
  what only they bring in. Count a package replacement as a pin.
  A shared module replacement prevents comparison (`test_scope`,
  `test_included_release_from_graph`, `test_highest_carried_version_decides`,
  `test_indirect_pin`, `test_another_module_needs_the_version`,
  `test_pins_that_only_need_each_other`, `test_package_replacement`,
  `test_shared_replacement`).
- Report an unchanged base pin and let it pass. Judge a changed version,
  every pin in a new file and every pin when the base is empty
  (`test_standing_pin`, `test_changed_pin`, `test_new_module_in_subdirectory`,
  `test_planted_new_pin_with_committed_hub`).
- Ask OSV only for a pin that would fail. An advisory on the carried
  version allows the pin. Print the ids. Otherwise, suggest the matching
  `go get` command or a change to the shared module first
  (`test_osv_pages`, `test_planted_new_pin_with_committed_hub`).

## Consequences

- A consumer can keep an existing pin while changing another dependency
  (`test_standing_pin`). The check does not find the newest version or
  judge packages outside the list (`test_scope`).
- A failed graph read or an incomplete OSV answer stops the check with
  exit 3 (`test_go_failure`, `test_malformed_graph`, `test_retry`,
  `test_bad_osv_response`, `test_osv_page_limit`). So does a Renovate
  configuration it cannot read
  (`test_unreadable_config_is_not_a_finding`) and any error the
  action does not expect (`test_unexpected_exception_is_not_a_finding`).

## Alternatives

- **Refuse every difference.** This would also refuse a version needed
  by another module (`test_another_module_needs_the_version`).
- **Accept any request in the graph.** `go.opentelemetry.io/otel` and its
  `metric` module require each other, so raising both would excuse both
  (`test_pins_that_only_need_each_other`).
- **Use the preset generator's release.** The consumer can require a
  different release, including a different version of core
  (`test_included_release_from_graph`).

## Verification

The tests named above are in [`tests/test_hub_pins.py`](../../tests/test_hub_pins.py).
They use local Git history, a Go stub and recorded OSV answers.
`test_host_declarations` checks the hosts in [`hosts.toml`](../../hosts.toml).

## Revisit trigger

Reconsider if Go changes how the graph records the source of a version
request, or if OSV changes its query or pagination format.
