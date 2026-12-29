<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0145: One generator corrects tool digests

- **Status**: Accepted
- **Date**: 2026-12-26
- **Authors**: Lusoris

## Context

The shared Renovate preset in [`default.json`](../../default.json) updates bare
`<TOOL>_VERSION` pins that precede archive SHA-256 digests in workflows and
`tool-versions.env` ([ADR-0131](0131-the-preset-reads-tool-pins-with-digests.md)).
The managers of that preset rewrite the version line and leave the companion
`<TOOL>_SHA256...` digest lines at the previous release's hashes. Every such
dependency proposal therefore fails archive verification until a generator
recomputes the digests and uploads an artifact for the merge train
([ADR-0032](0032-the-merge-train-commits-generated-files.md),
[ADR-0128](0128-shared-release-pr-ci-and-regenerate-actions.md)).

Maintaining custom digest-refresh scripts across consuming repositories would
duplicate publisher asset naming, platform normalization, bounded HTTPS
streaming, and provenance checks, and would expose `github.token` to arbitrary
consumer commands if passed indiscriminately.

## Decision

- [`actions/regenerate/regenerate.py`](../../actions/regenerate/regenerate.py)
  accepts command entries of the form `{"builtin": "tool-digests", "timeout": N}`
  under the existing `horistes.regenerate.v1` schema alongside `{"argv": [...],
  "timeout": N}`. Configuring `argv` together with `builtin`, omitting every
  invocation key, or naming an unknown built-in command raises `ValueError`
  identifying the failing command entry. The built-in entry maps to Python's
  isolated mode (`-I -B`) executing
  [`actions/regenerate/tool_digests.py`](../../actions/regenerate/tool_digests.py)
  from the repository root.
- Built-in commands stand after every `argv` command; `check_order` raises
  `ValueError` for any other order before a command runs. The artifact holds
  the tree after the last command, so a later consumer command could otherwise
  rewrite a pin that the generator had already compared with the publisher,
  and repeated passes would settle on that value.
- The set of paths in `.github/generated-files` stays the same during a run.
  `check_declaration` refuses the artifact otherwise. The action packages by the
  set it read first and `tool_digests.py` reads the file again later, so a
  command that shortened the list could hide a pin from the check and still
  have it packaged.
- Without POSIX process groups the action cannot stop a process that an `argv`
  command leaves behind. `check_isolation` therefore refuses to run `argv` and
  built-in commands together there.
- [`actions/regenerate/action.yml`](../../actions/regenerate/action.yml) sets
  `TOOL_DIGESTS_TOKEN` from `github.token` in the generation step environment.
  `regenerate.py` strips `TOOL_DIGESTS_TOKEN` from the environment of consumer
  `argv` commands and of its own Git calls, and preserves it solely for
  built-in commands.
- `tool_digests.py` uses Python 3.12 standard library modules exclusively and
  loads `declared_paths` from `regenerate.py` by path so `.github/generated-files`
  validation shares a canonical implementation under `-I`.
- The generator parses `<TOOL>_VERSION` lines (`X.Y.Z` with optional leading
  `v`) followed by `<TOOL>_SHA256`, `<TOOL>_SHA256_<PLATFORM>`, or
  `<TOOL>_<PLATFORM>_SHA256` assignments separated only by `#` comments, across
  `:` and `=` delimiters, optional quotes, inline comments, and `LF` or `CRLF`
  endings. Platform tokens cover Linux, macOS/Darwin, and Windows across x64 and
  ARM64 architectures and `GNU`, `MUSL`, and `MSVC` runtimes. Publishers that
  ship `gnu` as well as `musl` archives on the same platform require the runtime
  token in the variable name and fail naming the valid alternatives when it is
  absent.
- Covered publishers verify downloaded archives according to upstream release
  artifacts:
  - Publishers with checksum files (`GITLEAKS`, `TRIVY`, `CARGO_DENY`,
    `GOLANGCI_LINT`, `OSV_SCANNER`, `ACTIONLINT`, `LEFTHOOK`) stream the archive
    and compare its SHA-256 hash against the unique entry in the release's
    published checksum file, never falling back to forge metadata when the
    checksum file is missing.
  - Marked publishers without upstream checksum files (`CARGO_MUTANTS` marked at
    `27.1.0`, `CARGO_SEMVER_CHECKS` marked at `0.52.0`) verify the streamed
    archive hash against the `sha256:<hex>` `digest` field on the GitHub API
    release asset record and print the repository and mark version as the
    verification source.
  - `ZIZMOR` (marked at `1.33.1`) verifies the downloaded archive with
    `gh attestation verify` bound to `refs/tags/v<version>` via `--source-ref`,
    receiving `GH_TOKEN` only in that child process environment and never
    relying on the forge `digest` field.
  - Every marked publisher fails immediately if a release lists a checksum asset
    (`checksum`, `shasum`, or `sha` directly followed by a digit, with an
    optional `-` or `_` between, in any case), surfacing that the mark is obsolete.
- Uncovered tool pins, and every line that holds a 64-digit digest and contains
  the name of a covered tool but is not read as a pin, are reported on standard
  error and left untouched; finding no covered pin across declared files fails
  the run. Unknown platform tokens, orphan digest lines without an immediately preceding version line,
  and pins of one tool with conflicting versions within a file fail closed.
- Network transfers use `urllib` over HTTPS before and after redirects, send the
  bearer token strictly to `api.github.com` without forwarding it on any
  redirect, cap the bytes while hashing archives to temporary files, and retry
  once, and solely on transport or HTTP protocol errors, timeouts, or HTTP 5xx
  responses.
- The generator checks its run deadline before every request and between two
  reads of a body. This is an early, readable refusal and no hard limit: a
  single read can wait for many small receives of a slow server. The hard limit
  is the `timeout` of the command item, which ends the whole process. A direct
  call of the script has none.
- Replacement updates only hexadecimal digest spans, verifies equality after
  masking all digest tokens, stages every pin before writing, and replaces
  modified files atomically in place while preserving file modes.

## Alternatives

- **Let Renovate move version and digest together.** Its
  `github-release-attachments` data source does this for actionlint and gitleaks
  in this repository
  ([ADR-0036](0036-the-update-bot-moves-pinned-release-tools-and-checksums.md)).
  By its source code (Renovate 45.51.1) it serves five of the ten tools in the
  table: `ACTIONLINT`, `GITLEAKS`, `LEFTHOOK`, `OSV_SCANNER` and `TRIVY`. It
  does not serve the other five:
  - `CARGO_DENY` publishes files that hold the digest without a file name. For
    the Linux and macOS archives the data source returns the digest of that file
    and not of the archive. The Windows file holds the digest in upper case, so
    a lower-case pin does not match it, and the data source hashes the download
    without a comparison.
  - The checksum file of `GOLANGCI_LINT` is larger than the 5120 bytes the data
    source reads. It then hashes the download without a comparison and without
    a message.
  - `CARGO_MUTANTS`, `CARGO_SEMVER_CHECKS` and `ZIZMOR` have no checksum file.
    The data source hashes the download and checks neither the forge record nor
    the provenance.

  The generator is needed for these five in any case. Serving the other five
  with it adds no second mechanism, and consumers keep their version lines; the
  data source needs the release tag with its `v` there. A repository whose own
  managers already use the data source for those tools can keep them. This
  choice is to be revisited when Renovate serves all ten tools with a verified
  digest; the generator is then removed.
- **Maintain per-repository digest update scripts.** Each consumer would repeat
  publisher URL templates, redirect stripping, and checksum parsing, requiring
  coordinated patches whenever an upstream release layout changes.
- **Trust the GitHub API `digest` field for every publisher.** Publishers that
  distribute checksum files or SLSA attestations provide publisher-authored
  verification material independent of forge metadata; falling back to forge
  records on a missing checksum file would weaken verification silently.
- **Expose `github.token` to all `regenerate.json` commands.** Consumer build
  commands such as package tidying need no forge token; scoping
  `TOOL_DIGESTS_TOKEN` to built-in commands keeps it out of the environment that
  third-party build tools inherit and may log.

## Consequences

- **Positive**:
  - Consumers adopt automatic archive digest updates by declaring pinned files
    in `.github/generated-files` and adding `{"builtin": "tool-digests",
    "timeout": ...}` to `.github/regenerate.json`
    ([`docs/actions.md`](../actions.md)).
  - When a marked publisher starts publishing a checksum file, regeneration
    fails explicitly so the table transitions from forge metadata to the
    publisher's checksum asset.
  - Consumer `argv` generators do not receive `TOOL_DIGESTS_TOKEN` in their
    environment, and redirect targets never receive `Authorization` headers.
- **Negative**:
  - Runners regenerating `ZIZMOR` pins must provide the `gh` CLI so provenance
    attestation verification can execute.
  - Adding a new tool or new upstream archive naming convention requires an
    update to `TOOLS` in `tool_digests.py`.
  - Leaving the token out of the environment is no isolation. A consumer command
    runs as the same user and can read the environment of its parent process, so
    the job token needs no more than read rights.
  - An `argv` command never runs after the correction within a pass. One that
    verifies an archive against the old digest fails in the first pass, and a
    higher `passes` value does not change that. One that copies the digests needs
    at least three passes, and with fewer its output can keep the old digests
    without an error. [`docs/actions.md`](../actions.md) states both.
  - A process that an `argv` command moves into its own session survives the
    process group and can still rewrite a verified pin.
- **Neutral**:
  - Uncovered `<TOOL>_VERSION` pairs beside covered pins remain untouched and
    emit a diagnostic line on standard error.

## Verification

- [`tests/test_tool_digests.py`](../../tests/test_tool_digests.py):
  - `test_correct_digest_stays_and_old_digest_is_corrected`
  - `test_monkeypatched_opener_crlf_v_prefix_quotes_comments_and_workflow`
  - `test_remaining_checksum_publishers_and_platforms`
  - `test_marked_publishers_and_same_version_repeat_in_file`
  - `test_uncovered_tool_reported_and_no_covered_pins_fails`
  - `test_case_a_missing_checksum_file_never_queries_api`
  - `test_case_a_checksum_file_failures`
  - `test_case_a_per_asset_checksum_failures`
  - `test_case_b_marked_forge_record_failures`
  - `test_case_c_marked_tool_now_ships_checksum_file`
  - `test_case_d_zizmor_subprocess_attestation_passes`
  - `test_case_d_zizmor_attestation_failures`
  - `test_pin_grammar_and_platform_failures`
  - `test_missing_libc_names_both_possible_names`
  - `test_redirects_https_enforcement_and_token_scoping`
  - `test_a_first_url_without_https_is_refused`
  - `test_a_dollar_sign_in_a_comment_does_not_hide_a_pin`
  - `test_a_tool_that_shares_a_covered_prefix_is_reported`
  - `test_a_digest_in_an_unread_form_is_reported`
  - `test_a_body_read_returns_after_one_receive`
  - `test_a_covered_digest_after_a_longer_tool_name_still_fails`
  - `test_a_malformed_redirect_names_the_pin`
  - `test_a_declared_file_that_does_not_exist_is_reported`
  - `test_a_declared_file_with_too_many_lines_is_named`
  - `test_a_checksum_file_with_too_many_lines_names_the_pin`
  - `test_a_verifier_that_cannot_run_names_the_pin`
  - `test_a_release_record_nested_too_deep_names_the_pin`
  - `test_a_file_that_cannot_be_written_is_named`
  - `test_a_name_with_an_empty_platform_is_refused`
  - `test_other_checksum_asset_names_end_a_mark`
  - `test_oversize_limits_checked_while_reading`
  - `test_retries_once_on_transient_errors_and_enforces_time_limit`
  - `test_nothing_written_when_second_pin_fails`
  - `test_mask_guard_refuses_non_hex_mutation`
- [`tests/test_regenerate_action.py`](../../tests/test_regenerate_action.py):
  - `test_action_contract`
- [`tests/test_regenerate_action_commands.py`](../../tests/test_regenerate_action_commands.py):
  - `test_bad_config`
  - `test_builtin_tool_digests_accepted`
  - `test_no_consumer_command_follows_a_builtin`
  - `test_a_changed_declaration_refuses_the_artifact`
  - `test_a_reworded_declaration_is_still_packaged`
  - `test_mixed_commands_need_process_groups`
  - `test_a_failing_digest_reader_ends_the_run_in_the_first_pass`
  - `test_argv_command_does_not_see_tool_digests_token`
  - `test_git_never_sees_the_built_in_token`
