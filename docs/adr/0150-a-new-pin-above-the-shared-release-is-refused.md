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
  Require the exact untagged preset for a direct shared module. A module
  that another direct one includes needs no preset of its own. Another hub
  preset of this repository fails; other presets do not matter
  (`test_wrong_or_missing_preset`, `test_extra_preset`, `test_root_includes_core`,
  `test_no_direct_shared_module`).
- Derive the presets from every tracked `go.mod`, because Renovate has one
  configuration for the whole repository. Judged by one module alone, a preset
  that another module needs would be refused
  (`test_module_beside_one_with_a_preset`,
  `test_modules_with_different_shared_modules`). Refuse a hub preset in
  `ignorePresets`, which would switch it off (`test_ignored_preset`).
- Read the carried versions from the published `go.mod` of each shared
  release in use, away from the consumer's `exclude` and `replace` lines. Go
  checks the file at `sum.golang.org`; if it cannot, the check stops. This
  read ignores exemptions such as `GOSUMDB=off` or `GOPRIVATE` and uses an
  empty module cache, because Go trusts a cached file
  (`test_an_exclude_does_not_hide_the_carried_version`,
  `test_a_release_go_cannot_verify`,
  `test_settings_of_the_runner_do_not_lift_the_checksum`). An included release can be missing from
  the consumer's `go.mod`. If the consumer and the including release name
  different versions of it, take the higher one
  (`test_included_release_from_the_shared_release`,
  `test_the_higher_version_of_an_included_module_decides`).
- Check only names in the lists of those modules, including the list of an
  included one (`test_scope`,
  `test_the_list_of_core_counts_beside_the_root_preset`). If two releases carry
  a package, take the higher version (`test_highest_carried_version_decides`).
- Judge direct and indirect pins alike. A changed pin passes if, in
  `go mod graph`, another requirement of the consumer asks for that exact
  version, itself or through its own dependencies. Another changed pin is no
  such requirement. A direct requirement always is, even if the pin raised its
  version, because the consumer uses that module itself. An indirect one is,
  unless a changed pin brings in that version of it
  (`test_an_indirect_update_needs_the_version`). A requirement that a local module
  of the same repository gained since the base is no reason. Count a
  package replacement as a pin. A shared module replacement prevents
  comparison (`test_indirect_pin`, `test_another_module_needs_the_version`,
  `test_pins_that_only_need_each_other`, `test_own_local_module`,
  `test_package_replacement`, `test_shared_replacement`). Of two lines for one
  module, take the higher version, as Go does
  (`test_two_lines_for_a_package`, `test_two_lines_for_a_shared_module`).
- Report an unchanged base pin and let it pass. Judge a changed version,
  every pin in a new file and every pin when the base is empty
  (`test_standing_pin`, `test_changed_pin`, `test_new_module_in_subdirectory`,
  `test_planted_new_pin_with_committed_hub`).
- Ask OSV only for a pin that nothing else explains. An advisory on the carried
  version allows the pin. Print the ids. Otherwise, suggest the matching
  `go get` command or a change to the shared module first
  (`test_osv_pages`, `test_planted_new_pin_with_committed_hub`).
- Count an allowed pin as a reason for the versions it asks for. A fix for
  `golang.org/x/net` also raises other `golang.org/x` packages, and lowering
  one of them would undo the fix (`test_an_allowed_pin_brings_what_it_needs`,
  `test_an_allowed_pin_excuses_nothing_else`,
  `test_each_allowed_pin_brings_its_versions`). A replacement still needs an
  advisory of its own (`test_an_allowed_pin_does_not_excuse_a_replacement`).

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
  (`test_included_release_from_the_shared_release`).
- **Read the carried versions from the graph.** Go leaves out requests for a
  version the consumer excludes, and it can leave out what an included
  release requests. Either would hide a carried version
  (`test_an_exclude_does_not_hide_the_carried_version`,
  `test_an_included_release_the_graph_leaves_out`).

## Verification

The tests named above are in [`tests/test_hub_pins.py`](../../tests/test_hub_pins.py).
They use local Git history, a Go stub and recorded OSV answers.
`test_host_declarations` checks the hosts in [`hosts.toml`](../../hosts.toml).

## Revisit trigger

Reconsider if Go changes how the graph records the source of a version
request, or if OSV changes its query or pagination format.
