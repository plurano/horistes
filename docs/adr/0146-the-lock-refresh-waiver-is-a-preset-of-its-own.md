<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0146: The lock refresh waiver is a preset of its own

- **Status**: Accepted
- **Date**: 2026-12-26
- **Authors**: Lusoris
- **Amends**: [ADR-0139](0139-the-lock-refresh-waits-by-its-own-command.md)

## Context

[ADR-0139](0139-the-lock-refresh-waits-by-its-own-command.md) waived Renovate's
release age on `lockFileMaintenance` updates of `pip-compile` in this
repository's own [`renovate.json`](../../renovate.json). A full lock refresh
has no release date, so the release age of [`default.json`](../../default.json)
keeps it pending forever, and `minimumReleaseAgePackageManagerSync` does not
support `pip-compile`.

Other repositories compile Python lock files with `uv pip compile` and
`--exclude-newer=P3D` as well. A Renovate preset rule cannot read the header of
a lock file to verify that the command carries a cutoff. Putting the waiver into
`default.json` would therefore lift the waiting time in repositories whose lock
command sets no cutoff.

## Decision

- [`lock-cutoff.json`](../../lock-cutoff.json) is a separate Renovate preset at
  the root of this repository, beside [`settings-sync.json`](../../settings-sync.json)
  ([ADR-0021](0021-settings-sync-preset-switches-the-toolchain-manager-off.md)).
  Its sole package rule matches manager `pip-compile` and update type
  `lockFileMaintenance`, and sets `minimumReleaseAge` to `null`.
- A repository whose lock command enforces a day cutoff extends
  `github>plurano/horistes:lock-cutoff` in its top-level `extends` and adds
  [`actions/lock-cutoff`](../../actions/lock-cutoff/action.yml) after checkout
  in its required gate.
- [`actions/lock-cutoff/lock_cutoff.py`](../../actions/lock-cutoff/lock_cutoff.py)
  accepts one plain spelling per setting and refuses the rest instead of
  reading them the way Renovate, a shell or uv would. It reads tracked
  paths from `git ls-files -z` under a deadline, requires a single supported
  JSON Renovate configuration without duplicate keys, exits cleanly when
  `lock-cutoff.json` is not extended, and refuses any non-canonical or nested
  `lock-cutoff` reference. When the preset is extended, it takes the lock files
  from `pip-compile.managerFilePatterns`. An entry is a plain path or an
  anchored regular expression with at most one wildcard between two slashes,
  and must match a tracked file with a plain name. The check refuses unknown
  keys in `pip-compile` and every top-level option outside a list of options
  known to add no lock file. `baseBranchPatterns` is outside it, because the lock
  files of another branch are not in the checkout. It requires each
  lock header to be plain words that start with `uv pip compile` and carry
  `--exclude-newer=P<days>D` of at least the preset release age without
  `--exclude-newer-package`, refuses every option outside two lists that follow
  the options Renovate accepts there, so `--config-file` cannot name a file that
  lifts the cutoff, refuses any
  `exclude-newer*` key or broken TOML in tracked `uv.toml` or `pyproject.toml`,
  refuses any `UV_*` entry in Renovate `env` blocks, and reports its findings
  on standard error and as escaped `::error` workflow commands. No name or key
  it prints can end a line or start a workflow command. A list cut at
  the output limit says how many findings are missing.
- [`renovate.json`](../../renovate.json) extends
  `github>plurano/horistes:lock-cutoff` and removes its local copy of the rule.
  [`tests/test_update_bot.py`](../../tests/test_update_bot.py) imports the
  shared parser functions from `lock_cutoff.py` instead of keeping a separate
  copy.

## Consequences

- **Positive**: a consumer adopts the waiver with a preset line and a gate step
  instead of copying the rule and header parser.
- **Positive**: [`default.json`](../../default.json) keeps the release age on
  `lockFileMaintenance` for every repository that does not opt in.
- **Negative**: nothing in Renovate forces a consumer that extends
  `github>plurano/horistes:lock-cutoff` to run `actions/lock-cutoff` in its
  required gate.
- **Negative**: as in [ADR-0139](0139-the-lock-refresh-waits-by-its-own-command.md),
  the check reads the recorded command in the lock header rather than package
  upload timestamps on the index.
- **Negative**: uv applies the cutoff only to packages from a package index. A
  Git or URL dependency and a `--find-links` package have none, and the check
  does not look for them; a refresh can take a commit made a minute ago.
- **Negative**: the check does not read other presets, so lock files or
  variables that such a preset adds stay unseen, whether it stands in the
  repository or outside it.
- **Negative**: a pattern or a lock command that Renovate accepts can still be
  refused here, and the repository then writes it in a supported form.
- **Negative**: a harmless top-level option that is not on the list is refused
  until somebody reads what it does and adds it.

## Alternatives

- **Put the rule in `default.json` with a repository list.** Every repository
  that adds or retires a `uv pip compile` lock file would require an edit to
  `default.json`. A public preset cannot list private repositories, and a
  repository list still does not check that the lock header keeps its cutoff.
- **Read patterns and commands the way Renovate and a shell do.** Each
  difference between two parsers would be a lock file the check misses, and a
  free regular expression can also keep the step busy without end.
- **Copy the package rule and header test into each repository.** Duplicates
  both the Renovate rule and the parser, so any tightening requires separate
  pull requests across consumers.

## Verification

- [`tests/test_lock_cutoff.py`](../../tests/test_lock_cutoff.py):
  `test_preset_file_waives_only_pip_compile_lock_maintenance`,
  `test_planted_preset_defect_is_refused`,
  `test_planted_repository_without_cutoff_fails_and_same_with_cutoff_passes`,
  `test_this_worktree_extends_and_passes_lock_cutoff`,
  `test_non_git_directory_and_subdirectory_fail`,
  `test_every_config_name_the_bot_reads_is_known`,
  `test_each_allowed_renovate_config_path_is_accepted`,
  `test_each_refused_renovate_config_path_fails_and_names_it`,
  `test_missing_or_multiple_renovate_configs_fail`,
  `test_unreadable_or_malformed_renovate_config_fails`,
  `test_not_extended_exits_zero_with_notice`,
  `test_noncanonical_extends_fails_and_names_allowed_form`,
  `test_accepted_manager_file_patterns_match_tracked_locks`,
  `test_invalid_manager_file_pattern_is_refused`,
  `test_a_pattern_of_the_longest_length_is_still_read`,
  `test_a_lock_file_the_check_would_miss_is_refused`,
  `test_an_unknown_key_of_the_lock_manager_is_refused`,
  `test_a_regular_expression_for_the_whole_path_starts_at_the_root`,
  `test_more_file_patterns_than_the_bound_are_refused`,
  `test_a_lock_file_name_cannot_write_a_workflow_command`,
  `test_a_key_with_half_a_character_is_a_named_problem`,
  `test_a_problem_line_is_never_a_workflow_command`,
  `test_a_lock_file_behind_a_linked_folder_is_refused`,
  `test_a_hostile_document_is_a_named_problem`,
  `test_missing_or_unmatched_manager_patterns_fail`,
  `test_refused_lock_header_fails_even_under_python_optimize`,
  `test_every_accepted_header_option_passes`,
  `test_tracked_uv_and_pyproject_toml_files_are_checked`,
  `test_renovate_env_uv_variable_is_refused_at_any_depth`,
  `test_multiple_problems_are_all_reported_on_stderr_and_as_workflow_errors`,
  `test_a_cut_problem_list_says_so`,
  `test_workflow_command_escapes_percent_cr_and_lf`,
  `test_action_manifest_and_composite_step_wiring`, and
  `test_planted_action_manifest_defect_is_refused`.
- [`tests/test_update_bot.py`](../../tests/test_update_bot.py):
  `test_lock_maintenance_syncs_the_age_without_exempting_any_manager`,
  `test_only_the_lock_cutoff_preset_skips_the_waiting_time_here`, and
  `test_every_lock_the_bot_refreshes_waits_three_days_by_its_own_command`.

## Revisit trigger

Reconsider when Renovate supports `minimumReleaseAgePackageManagerSync` for
`pip-compile`, or when a locked version younger than three days reaches a pull
request.
