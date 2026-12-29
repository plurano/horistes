<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0149: Shared modules carry their dependencies

- **Status**: Accepted
- **Date**: 2026-12-29
- **Authors**: Lusoris

## Context

Go repositories in the family require `github.com/golusoris/golusoris` or
`github.com/golusoris/golusoris/core` alongside packages that those shared
modules already require directly. Under [`default.json`](../../default.json),
Renovate proposes direct non-major batches and major updates for those
packages in every consumer even though the next release of the shared module
carries the tested upgrade.

A Renovate package rule cannot inspect `go.mod` to ask whether a consumer
requires a given shared module. Without `vulnerabilityAlerts.enabled` set to
`true`, a package disabled by `enabled: false` in a rule also receives no OSV
or Dependabot security update in Renovate 45.50.3.

## Decision

- [`hub/modules.toml`](../../hub/modules.toml) pins each shared Go module preset
  (`golusoris` for `github.com/golusoris/golusoris` and `golusoris-core` for
  `github.com/golusoris/golusoris/core`), with `includes` naming entries whose
  direct requirements the module carries too. `golusoris` includes
  `golusoris-core` at the version that the pinned `golusoris` `go.mod` names,
  not the standalone pin of `golusoris-core`. That holds for every included
  module, also for one that only another included module includes. The pinned
  `go.mod` must name it, directly or as an indirect requirement; the tool
  refuses one that it does not name and works out no version itself. A consumer
  gets at least the named version. One module has one entry.
- [`tools/hub_presets.py`](../../tools/hub_presets.py) uses the Python standard
  library and the `go` command. `write` fetches each `go.mod` from
  `proxy.golang.org` and its checksum record from `sum.golang.org`. Each wait on
  a connection lasts at most 15 seconds per address of the host (the name lookup
  has no limit of its own), and a piece of the body that arrives later than 15
  seconds after the start ends the attempt. The lines around the body (status,
  headers, chunk sizes) have no time limit as a whole. A body may hold 1 MiB. A
  lost or broken answer and the statuses 408, 429 and 5xx are retried once. A
  redirect counts as a failure: both services answer directly. `write` verifies
  the `h1:` digest before parsing, has Go read the file with `go mod edit
  -json`, takes the direct requirements without applying `replace`, filters out
  packages of own organisations read from the `"Own Go modules wait for no
  release age"` rule in [`default.json`](../../default.json), fetches every
  module before writing any output, and writes canonical 2-space JSON to
  `hub/<name>.json`.
- Each generated `hub/<name>.json` sets `description` (naming the module,
  version, `go.mod` `h1:` hash, and generator notice), sets
  `vulnerabilityAlerts` to `{"enabled": true}`, and carries one `packageRules`
  entry with `matchManagers: ["gomod"]`, `matchDatasources: ["go"]`, sorted
  exact `matchPackageNames`, and `enabled: false`, leaving the `go` and
  `toolchain` directives (`golang-version` datasource) untouched.
- `tools/hub_presets.py check` compares `hub/<name>.json` byte-for-byte with
  live proxy and checksum database reads, refuses unknown files in `hub/`, and
  names `python3 -B tools/hub_presets.py write` on drift. `check --offline`
  verifies file presence, canonical JSON form, pinned module and version,
  `h1:` digest format, absence of own-organisation packages and duplicates, and
  sort order without network calls and without `go`. It does not compare the
  digest with the published one.
- [`renovate.json`](../../renovate.json) adds a custom `regex` manager on the
  `go` datasource for `hub/modules.toml`. [`Makefile`](../../Makefile) runs
  `check --offline` in `make verify`,
  [`.github/workflows/renovate-defaults.yml`](../../.github/workflows/renovate-defaults.yml)
  runs `check` with network access (`proxy.golang.org` and `sum.golang.org`
  declared in [`hosts.toml`](../../hosts.toml)), and
  [`REUSE.toml`](../../REUSE.toml) covers `hub/*.json`.
- A consumer that requires a shared module opts in by extending
  `github>plurano/horistes//hub/golusoris` or
  `github>plurano/horistes//hub/golusoris-core` after `github>plurano/horistes`.
  The repository that publishes a shared module does not extend that module's
  preset, because it is where those updates are tested.

## Consequences

- **Positive**: a consumer on `golusoris` or `golusoris/core` receives routine
  updates of packages carried by the shared module through the shared release
  instead of separate direct proposals, while an advisory still opens a direct
  security update.
- **Positive**: own-organisation exclusions come from the single rule in
  `default.json`, and `check --offline` runs in the local and CI gate with no
  network dependency.
- **Negative**: Renovate cannot express "direct only while no fixed shared
  release exists", so both the direct security proposal and the shared module
  release proposal can be open for a while.
- **Negative**: a moved pin in `hub/modules.toml` turns `check --offline` and
  `check` red until `python3 -B tools/hub_presets.py write` runs.
- **Negative**: `vulnerabilityAlerts` `{"enabled": true}` in the extended
  preset also reopens security updates for packages that `default.json` or the
  consumer switches off.

## Alternatives

- **Disable the packages in `default.json`.** Renovate rules cannot test
  whether a repository requires `golusoris`, so repositories that do not use
  the shared module would stop receiving updates for those Go packages.
- **Maintain the package list by hand.** Drifts whenever `golusoris` or
  `golusoris/core` adds or drops a direct requirement.
- **Leave `vulnerabilityAlerts.enabled` unset.** An advisory on a package
  disabled by `enabled: false` opens no direct security fix before a new
  shared release ships.

- **Parse `go.mod` in Python.** A first version did. Its reviews kept finding
  lines that it read differently from Go, so Go reads the file now.
- **Work out the version of an included module.** Earlier versions compared what
  the other included modules ask for. Their reviews kept finding graphs in which
  that differs from the version Go selects. A `go.mod` for Go 1.17 or later lists
  every module that its packages need, so the tool reads the version there.

## Verification

- [`tests/test_hub_presets.py`](../../tests/test_hub_presets.py):
  `test_committed_hub_presets_pass_offline_check`,
  `test_parse_gomod_positive_all_directives_single_and_block`,
  `test_parse_gomod_boundary_empty_and_limits`,
  `test_indirect_marker_follows_the_rule_of_go`,
  `test_parse_gomod_negative_refuses_what_go_refuses`,
  `test_a_missing_or_hanging_go_is_not_a_finding`,
  `test_shared_includes_are_all_read`,
  `test_the_pinned_module_names_the_version_of_every_include`,
  `test_a_result_that_cannot_be_written_is_neither_pass_nor_finding`,
  `test_write_generates_expected_presets_and_excludes_own_orgs`,
  `test_generated_rule_leaves_go_and_toolchain_untouched`,
  `test_uppercase_module_path_uses_go_proxy_bang_encoding`,
  `test_hash_mismatch_and_missing_sum_line_exit_3_without_writing`,
  `test_an_unexpected_exception_is_not_a_finding`,
  `test_nothing_overwritten_when_second_module_fails`,
  `test_fetch_url_deadline_and_size_limit`,
  `test_a_slow_body_ends_at_the_deadline`,
  `test_a_broken_answer_is_retried_and_then_not_checked`,
  `test_fetch_url_retry_and_http_errors`,
  `test_the_real_opener_retries_and_follows_no_redirect`,
  `test_fetch_url_404_urlerror_and_non_https`,
  `test_stale_and_unknown_files_refused_with_repair_command`,
  `test_offline_check_refuses_moved_pin_missing_and_noncanonical`,
  `test_offline_check_refuses_own_pkg_duplicates_and_unsorted`,
  `test_missing_or_changed_default_json_rule_exits_3`,
  `test_invalid_modules_toml_exits_3`, and
  `test_included_module_missing_from_parent_direct_requires_exits_3`.
- [`tests/test_update_bot.py`](../../tests/test_update_bot.py):
  `test_hub_module_manager_reads_every_pin`,
  `test_planted_hub_module_pin_is_not_read`, and
  `test_planted_switch_in_a_vulnerability_block_is_refused`.

## Revisit trigger

Reconsider when Renovate can scope `vulnerabilityAlerts.enabled` to a single
package rule or express conditional suppression based on another required
module in `go.mod`.
