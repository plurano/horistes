<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Renovate presets

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

## Updates

Newer releases are proposed by Renovate (the update bot; the English verb)
from `renovate.json` and the preset it extends, `default.json`
([ADR-0019](adr/0019-update-proposals-from-renovate-configured-here.md),
[ADR-0020](adr/0020-shared-update-bot-values-as-a-preset.md),
[ADR-0036](adr/0036-the-update-bot-moves-pinned-release-tools-and-checksums.md)).
A proposal waits three days after the release, with exceptions for known
vulnerability fixes, own releases and container image digest updates; forks of
outside projects keep three days. The bot merges minor and patch
updates, and pins and digests of own releases, once the waiting time is over
and every check is green
([ADR-0140](adr/0140-the-bot-merges-non-major-updates-after-their-age.md)).

| Read by the bot | Where | How it finds the release |
| :--- | :--- | :--- |
| outside actions | `.github/workflows/` | the commit and the release in the comment behind it |
| tools of the gate | `requirements/tools.txt` | the compile command in the header of the file, which it reruns |
| the licence tool's image | `.github/workflows/licence.yml` | the comment `# release X.Y.Z` on the line above `uses:` and the digest in it |
| actionlint and gitleaks | `.github/workflows/ci.yml` and `Makefile` | the release tag in `*_VERSION`, and the checksum from the release's checksum file into `*_SHA256` |
| the Praetor engine | `.github/workflows/ci.yml` | the newest commit of the engine's `main` branch into `PRAETOR_REF` |
| OSV-Scanner | `.github/workflows/osv-scan.yml` | the release tag in `OSV_SCANNER_VERSION` and the amd64 binary's checksum in `OSV_SCANNER_SHA256` |

Not read: the files the Praetor engine writes (`.devcontainer/` among them)
and the machine of a job.

`make requirements` recompiles the tool pins by hand with the same command.
An OSV-Scanner update fails `tests/test_osv_claims.py` until the upstream files
that `tools/osv_*.py` cites are read again
([ADR-0136](adr/0136-a-scanner-update-waits-for-the-cited-facts.md)).
Keep the header and the comment above the image line: `tests/test_update_bot.py`
fails when the bot could no longer read one of them.
`.github/workflows/image-age.yml` bounds the licence tool's image age weekly
against Docker Hub ([ADR-0035](adr/0035-a-weekly-job-bounds-the-licence-tool-image-age.md)).
`.github/workflows/codeql.yml` runs CodeQL on the workflows and the Python tools
and reports to the forge's code scanning ([ADR-0043](adr/0043-codeql-reports-to-code-scanning.md)).

### The preset other repositories extend

`default.json` holds what is the same in every repository
([ADR-0020](adr/0020-shared-update-bot-values-as-a-preset.md)):

| Value | Setting |
| :--- | :--- |
| base | `config:recommended` |
| commits of the bot | carry the sign-off line (`:gitSignOff`) |
| waiting time after a release | three days; none for a fix of a known vulnerability, own releases ([except where pnpm or Yarn holds them](#own-npm-packages-with-pnpm-or-yarn)), the Praetor engine pin or container image digest updates; forks of outside projects keep three days |
| lock file maintenance | Renovate passes the three-day cutoff to supported package managers. It clears the wait only when the manager enforces the cutoff. |
| update batching | non-major updates share one batch per manager and are proposed at any time; pin and digest updates have a batch of their own per manager, and so do digests of outside container images; a repository rule that names its own group keeps its own branch; a rule with a templated group name such as `{{manager}} tooling` sets its own `groupSlug`. A major update and an own release stay their own proposals; a vulnerability fix stays its own proposal (`batch_problems`, `schedule_problems`, `consumer_group_problems`, `templated_group_slug_problems`, `test_planted_batch_f_vulnerability_group_is_refused`, and `test_a_vulnerability_fix_skips_the_waiting_time` in `tests/test_update_bot.py`; [ADR-0099](adr/0099-non-major-updates-wait-for-a-weekly-batch-per-manager.md), [ADR-0127](adr/0127-non-major-batches-carry-no-schedule.md)). |
| merge by the bot | minor and patch updates, and pin and digest updates of own releases, once no check or status on the branch is pending or failed. Major updates, lock file refreshes, the Praetor engine pin, and all other pin and digest updates stay proposals; most of the latter carry no release date, so their waiting time never counts as over. The same holds for a version update without a known release date, such as an outside image on GHCR or Quay (`merge_problems` in `tests/test_update_bot.py`; [ADR-0140](adr/0140-the-bot-merges-non-major-updates-after-their-age.md)). |
| after a Go module update | `go mod tidy` (`gomodTidy`) |
| pull request body | Shared preset: `prHeader` adds a neutral description and checklist that names no command (`neutral_header_problems` in `tests/test_update_bot.py`; [ADR-0121](adr/0121-the-shared-update-header-names-no-command.md)). This repository sets its own `prHeader` in `renovate.json` so the header matches `.github/pull_request_template.md` (`pr_header_problems`). Every box stays unticked; every heading carries text beyond blanks and HTML comments. |
| Praetor engine pin | `PRAETOR_REF` or `PRAETOR_COMMIT` in `.github/workflows/` follows the engine's `main` branch as its own proposal, which the bot does not merge ([below](#the-praetor-engine-pin)) |
| other engine packages, and `.devcontainer/devcontainer.json` and `.devcontainer/Dockerfile.praetor` | not proposed; the engine ships them |
| the machine a job runs on | not proposed |
| images under a registry name reserved for examples, such as `registry.example.com` | not looked up |

Own releases skip the waiting time; forks of outside projects keep three days
([ADR-0054](adr/0054-own-releases-skip-the-waiting-time.md)). The Praetor
engine pin on the `git-refs` datasource skips the waiting time as well, because
`git-refs` supplies no release timestamp
([ADR-0132](adr/0132-the-engine-pin-skips-the-waiting-time.md)). Other
`git-refs` packages keep the three-day hold. A digest
update of a container image skips the waiting time too, because a re-pushed tag
restarts it; version updates of outside images keep three days, and the last
package rule keeps fork image digests at three days
([ADR-0078](adr/0078-docker-digest-updates-wait-for-no-release-age.md)).
Version updates of outside images on GHCR, Quay, ECR, or other registries
other than Docker Hub carry no release timestamp in Renovate; they stay pending
under the default `timestamp-required` behaviour until a person requests them
on the Dependency Dashboard. The request opens the pull request, but its waiting
time never counts as over, so the bot does not merge it
([ADR-0117](adr/0117-undated-images-outside-docker-hub-keep-the-waiting-time.md)).
Fork image digests still keep three days through the last package rule.
The digest rule adds a `prBodyNotes` explanation to the proposal.

The weekly refresh of a `pip-compile` lock file skips Renovate's waiting time
through `lock-cutoff.json`, not `default.json`, for a repository whose
`uv pip compile` command leaves out releases younger than three days and whose
required gate runs [`actions/lock-cutoff`](actions.md#lock-cutoff)
([ADR-0139](adr/0139-the-lock-refresh-waits-by-its-own-command.md),
[ADR-0146](adr/0146-the-lock-refresh-waiver-is-a-preset-of-its-own.md);
[below](#the-preset-for-a-lock-file-with-its-own-cutoff)). This repository
extends `lock-cutoff.json` and runs the same check in `tests/test_update_bot.py`.

#### Vulnerability fixes

A fix of a known vulnerability skips the waiting time
([ADR-0050](adr/0050-a-vulnerability-fix-skips-the-waiting-time.md)) and is
rebased as soon as it falls behind its base branch, so it also lands where the
default branch demands linear history
([ADR-0061](adr/0061-a-vulnerability-fix-is-rebased-when-behind.md)).
Renovate learns of the vulnerability from the OSV database
(`osvVulnerabilityAlerts`) and, where the repository has Dependabot alerts on,
from the forge (`vulnerabilityAlerts`). For the Go standard library it reads the
`toolchain` line of `go.mod`, not the `go` line: a Go repository without a
`toolchain` line receives a standard-library fix only after the waiting time.
For a Go module a fix found in the OSV database may move the required version
itself (`gomod` `vulnerabilityAlerts.rangeStrategy` `auto`), since `go.mod`
holds no locked version and the default `update-lockfile` drops a fix of a
pseudo-version requirement
([ADR-0120](adr/0120-a-go-vulnerability-fix-may-move-the-required-version.md)).
A fix from the forge's Dependabot alerts is built from the top-level block:
the Go setting does not reach it, and it keeps `update-lockfile`. Renovate's
validator warns about the Go setting; the preset check below takes it out
first.

After a Go module update Renovate runs `go mod tidy` (`postUpdateOptions`,
[ADR-0051](adr/0051-a-go-module-update-is-tidied.md)), so the proposal
carries every module hash the build needs.

#### Own npm packages with pnpm or Yarn

With `minimumReleaseAgePackageManagerSync`, Renovate passes the three-day age to
pnpm. From version 11.1.3 on, pnpm also checks every package that
`pnpm-lock.yaml` already holds. An own release merged before it
was three days old is still too young when the next update runs, so that update
fails with
`ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION` until the release is three days old.

pnpm 11 also has an age of its own, one day by default. The preset cannot turn it
off, so an own release can wait that day before Renovate proposes it.

A repository that locks own packages lists them by scope in
`pnpm-workspace.yaml`, which lifts both. Scope patterns need pnpm 10.17 or later:

```yaml
minimumReleaseAgeExclude:
  - '@plurano/*'
```

Use the scopes that the repository installs. Every other package keeps the
three-day age. A fix of a known vulnerability that was merged early can fail the
next update in the same way. Add that one version to the list, such as
`semver@7.7.3`, and remove it after three days.

Yarn 4.15 and later also have an age of one day by default, and Renovate applies
it when it looks up updates. An own release therefore waits that day in a Yarn
repository too. To lift it, list the scopes under `npmPreapprovedPackages` in
`.yarnrc.yml`. The price is that Renovate then waits for release dates again when
it refreshes the whole `yarn.lock`, so that refresh can stay pending.

An age that a repository sets in its own package manager also counts: Renovate
takes the larger value.

Renovate describes the check in
[Minimum Release Age](https://docs.renovatebot.com/key-concepts/minimum-release-age/#pnpm)
and for [Yarn](https://docs.renovatebot.com/key-concepts/minimum-release-age/#yarn),
pnpm the list in
[minimumReleaseAgeExclude](https://pnpm.io/settings/dependency-resolution#minimumreleaseageexclude)
and the check of locked packages in its
[11.1.3 release notes](https://github.com/pnpm/pnpm/releases/tag/v11.1.3).

#### Stop a merge by the bot

Before a merge the bot looks at the checks of its pull request, not at the hold
labels of the merge train. A label such as `do-not-merge` holds the train, but
not the bot.

- To stop one update, turn its pull request into a draft or give it the label
  `stop-updating`. With that label the bot leaves the pull request alone, unless
  you tick its rebase box or select that update on the Dependency Dashboard
  ([stopUpdatingLabel](https://docs.renovatebot.com/configuration-options/#stopupdatinglabel)).
- To make the bot wait for an approval or another status, require that status in
  the branch rules of the repository. The `required_status` input of the merge
  train binds only the train.
- To leave all merges to the train or a person, set `automerge` to `false` in a
  last package rule of your `renovate.json` (for a single package see
  [Merges by the bot](#merges-by-the-bot)):

```json
{
  "packageRules": [{ "matchPackageNames": ["*"], "automerge": false }]
}
```

#### The Praetor engine pin

A workflow that pins the Praetor engine by commit needs no manager of its own
([ADR-0142](adr/0142-the-preset-reads-the-engine-pin.md)). The preset reads
these two forms, with or without quotes and with a comment behind them:

```yaml
env:
  PRAETOR_REF: "0123456789abcdef0123456789abcdef01234567"
  PRAETOR_COMMIT: 0123456789abcdef0123456789abcdef01234567
```

`PRAETOR_COMMIT` needs all 40 hex digits, `PRAETOR_REF` 7 to 40. Letters in
`PRAETOR_COMMIT` must be lowercase: the bot does not read one with uppercase
letters.

The bot does not merge this update. Run the engine's adoption with the new
commit before you merge it: the pin alone does not renew the files the engine
writes, and green checks do not always show the difference.

- Remove a manager of your own that reads the same line. Under another name it
  leads to a second proposal for that line.
- If your repository restricts `enabledManagers`, include `custom.regex`.
- If you maintain `.devcontainer/devcontainer.json` yourself, turn its
  proposals on again in your `renovate.json`:

```json
{
  "packageRules": [
    { "matchFileNames": [".devcontainer/devcontainer.json"], "enabled": true }
  ]
}
```

#### Archive pins

The preset also reads archive pins for `CARGO_DENY`, `CARGO_SEMVER_CHECKS`,
`GITLEAKS`, `GOLANGCI_LINT`, `TRIVY` and `CARGO_MUTANTS` in
`.github/workflows/*.yml`, `.github/workflows/*.yaml` and any
`tool-versions.env` ([ADR-0131](adr/0131-the-preset-reads-tool-pins-with-digests.md)).
Use a numeric `X.Y.Z` without a leading `v`. The next line after any
full-line `#` comments must give the same tool's SHA-256 checksum as 64 hex
digits. Both `:` and `=` work, with or without quotes. Either line can end
with a comment. Leave a space or tab before `#`.

Use `<TOOL>_SHA256`, `<TOOL>_SHA256_<PLATFORM>` or `<TOOL>_<PLATFORM>_SHA256`.
Start the platform name with `LINUX`, `MACOS`, `DARWIN` or `WINDOWS`.
You can append `X64`, `X86_64`, `AMD64`, `ARM64`, `AARCH64`, `GNU`, `MUSL`
or `MSVC`. Separate each part with an underscore.

```text
  CARGO_DENY_VERSION: "0.20.2"
  CARGO_DENY_SHA256_LINUX: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

GITLEAKS_VERSION=8.20.0
# Linux archive
GITLEAKS_LINUX_X64_SHA256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

Renovate updates every occurrence of the version in the matched lines.
This keeps a URL in a `# sha256-of:` comment in sync with the pin.
It also rewrites any other comment there that contains the version, so keep
version history out of these lines.
If one file pins the same tool twice, put a blank line or a comment line
between the two pairs. Without it Renovate reads only the first pair.
Your repository's regenerate workflow must recompute the archive digests
for every platform on the proposal.
Without that workflow the old digests remain and the checksum check fails.
An image digest such as `TRIVY_IMAGE_SHA256` does not qualify.

If you set `enabledManagers`, include `custom.regex`. Renovate appends your
`customManagers` to the preset's list, so remove any local manager that
reads the same line. Keep managers for other formats, such as the
`v`-prefixed tags in this repository's workflows.

#### Merges by the bot

Keep `platformAutomerge` at the preset's `false`. With `true` the forge merges
as soon as the required checks pass, and the waiting time is not one of them:
an update that a person requests on the dashboard before its three days are over
can then merge at that moment.

To keep an update as a proposal, set `"automerge": false` in a package rule of
your own. Renovate merges a batch only when every update in it may merge, so
give that rule its own `groupName` as well.

#### Extending the preset

A repository extends the preset by reference and keeps its own settings
in `renovate.json`.

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["github><owner>/<this repository>"]
}
```

Without a file name Renovate reads `default.json` of the named repository;
in this family the reference is `github>plurano/horistes`. This
repository's own `renovate.json` extends the preset the same way and repeats
none of its values.

- As the repository is public, any repository can extend the preset
  ([ADR-0024](adr/0024-public-before-the-first-release.md)).
- From the first release on, a consumer names the release
  (`github><owner>/<this repository>#<release tag>`) and adds
  `renovate-config` to its `enabledManagers`: Renovate then proposes the
  next release of the preset like any other update. A reference without a
  release follows the default branch.
- A repository that lints with REUSE names the configuration in its
  `REUSE.toml`, because JSON carries no comment for a header:

  ```toml
  [[annotations]]
  path = ["renovate.json"]
  precedence = "aggregate"
  SPDX-FileCopyrightText = "<year> <holder>"
  SPDX-License-Identifier = "<licence of the repository>"
  ```

  If the repository already has an `aggregate` table for files without a
  header, add `"renovate.json"` to its `path` list instead.

### The preset for a repository under settings sync

`settings-sync.json` is for a repository that holds its Rust toolchain file
equal to a source in another repository and compares it in its gate
([ADR-0021](adr/0021-settings-sync-preset-switches-the-toolchain-manager-off.md)).
There a toolchain proposal of the bot changes the copy and can never pass, so
the preset switches the manager `rust-toolchain` off and does nothing else.
Such a repository names both presets:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": [
    "github><owner>/<this repository>",
    "github><owner>/<this repository>:settings-sync"
  ]
}
```

- A repository that cannot extend the preset yet (see above) writes the one
  key into its own file, in the same form as the preset holds it:
  `"rust-toolchain": { "enabled": false }`.
- A repository that names its managers in `enabledManagers` and leaves
  `rust-toolchain` out needs neither.
- A repository that owns its toolchain file does not extend this preset: it
  would receive no toolchain proposal, and nothing reports that.

### The preset for a lock file with its own cutoff

`lock-cutoff.json` is for a repository whose `uv pip compile` lock command
leaves out releases younger than three days (`--exclude-newer=P3D` or longer)
and whose required gate runs [`actions/lock-cutoff`](actions.md#lock-cutoff)
([ADR-0146](adr/0146-the-lock-refresh-waiver-is-a-preset-of-its-own.md)).
A `pip-compile` lock refresh (`lockFileMaintenance`) has no single release
date, so `default.json` keeps it pending forever. This preset sets
`minimumReleaseAge` to `null` for `lockFileMaintenance` of `pip-compile` and
does nothing else.

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": [
    "github>plurano/horistes",
    "github>plurano/horistes:lock-cutoff"
  ]
}
```

- Run [`actions/lock-cutoff`](actions.md#lock-cutoff) after checkout in the
  repository's required gate. It checks the lock files named by
  `pip-compile.managerFilePatterns`, tracked `uv.toml` and `pyproject.toml`,
  and `env` in the Renovate configuration. It accepts a small set of
  [pattern forms](actions.md#lock-cutoff) and refuses every other one.
- The action accepts only the exact top-level entry
  `github>plurano/horistes:lock-cutoff` and refuses any other `lock-cutoff`
  reference and any `{{` template in an `extends` list at any depth.
- The cutoff covers packages from a package index only. Git, URL and
  `--find-links` sources
  [have none](actions.md#lock-cutoff), and the action does not look for them.
- If a lock file has no cutoff yet, add `--exclude-newer=P3D` to its
  `uv pip compile` command and compile again before extending this preset.

### The preset for a repository on a shared Go module

Each generated preset under [`hub/`](../hub) (`hub/golusoris.json` for
`github.com/golusoris/golusoris` and `hub/golusoris-core.json` for
`github.com/golusoris/golusoris/core`) switches off direct `gomod` updates on
the `go` datasource for external packages that the shared module already
requires directly
([ADR-0149](adr/0149-shared-modules-carry-their-dependencies.md);
`test_write_generates_expected_presets_and_excludes_own_orgs` in
[`tests/test_hub_presets.py`](../tests/test_hub_presets.py)). Those updates
arrive when the repository updates the shared module. `hub/golusoris.json`
also carries the direct requirements of `golusoris/core` at the version that
the root `go.mod` requires, leaves out Go modules of the family's own
organisations read from `default.json`, and leaves the `go` and `toolchain`
directives untouched (`test_write_generates_expected_presets_and_excludes_own_orgs`,
`test_missing_or_changed_default_json_rule_exits_3`, and
`test_generated_rule_leaves_go_and_toolchain_untouched` in
[`tests/test_hub_presets.py`](../tests/test_hub_presets.py)).

```json
{ "extends": ["github>plurano/horistes", "github>plurano/horistes//hub/golusoris"] }
```

Use `github>plurano/horistes//hub/golusoris-core` when the repository requires
only `github.com/golusoris/golusoris/core`. The repository that publishes a
shared module must not extend that module's preset: it would switch off the
updates that every other repository waits for.

Run [`actions/hub-pins`](actions.md#hub-pins) in pull requests to check the
preset and new pins against the shared release. A pin unchanged since the
base is reported and passes (`test_root_includes_core`, `test_standing_pin`
and `test_planted_new_pin_with_committed_hub` in
[`tests/test_hub_pins.py`](../tests/test_hub_pins.py)).

The preset sets `vulnerabilityAlerts` to `{"enabled": true}`
(`test_write_generates_expected_presets_and_excludes_own_orgs`). Without
`enabled: true`, Renovate opens no update when an advisory hits a package that
a rule disables. With `enabled: true`, an OSV or Dependabot advisory reopens
the direct update while the advisory applies; this also reopens security
updates for packages that `default.json` switches off
(`test_planted_switch_in_a_vulnerability_block_is_refused` in
[`tests/test_update_bot.py`](../tests/test_update_bot.py)).

- Renovate cannot express "direct only while no fixed shared release exists",
  so both the direct vulnerability proposal and the shared module release
  proposal can be open for a while
  ([ADR-0149](adr/0149-shared-modules-carry-their-dependencies.md)).
- The list holds exact module names. A companion module that the shared module
  does not require itself, such as `github.com/redis/rueidis/mock` beside
  `github.com/redis/rueidis`, still gets its own proposal, and `go mod tidy`
  can raise the carried package with it.
- `renovate.json` moves the pins in [`hub/modules.toml`](../hub/modules.toml)
  (`test_hub_module_manager_reads_every_pin` in
  [`tests/test_update_bot.py`](../tests/test_update_bot.py)). A moved pin turns
  both `tools/hub_presets.py check --offline` in the gate and
  `tools/hub_presets.py check` in
  [`.github/workflows/renovate-defaults.yml`](../.github/workflows/renovate-defaults.yml)
  red until `python3 -B tools/hub_presets.py write` runs
  (`test_offline_check_refuses_moved_pin_missing_and_noncanonical` and
  `test_stale_and_unknown_files_refused_with_repair_command` in
  [`tests/test_hub_presets.py`](../tests/test_hub_presets.py)).

#### Validating a changed preset

Check a changed preset before it is merged, with the validator that ships in
the Renovate image. The validator warns about the Go block of `default.json`
that Renovate applies
([ADR-0120](adr/0120-a-go-vulnerability-fix-may-move-the-required-version.md)),
and any warning makes it exit 1. The check therefore takes the block out when
it holds exactly the reviewed value, which `tests/test_update_bot.py` pins,
and validates the rest:

```sh
d=$(mktemp -d) && chmod 755 "$d" &&
  jq 'if .gomod.vulnerabilityAlerts == {"rangeStrategy": "auto"}
      then del(.gomod.vulnerabilityAlerts) else . end' \
    default.json >"$d/default.json" &&
  cp -r hub lock-cutoff.json settings-sync.json renovate.json "$d/" &&
  docker run --rm --network=none -v "$d:/data:ro" -w /data \
    --entrypoint renovate-config-validator renovate/renovate:<release> \
    --strict --no-global default.json lock-cutoff.json settings-sync.json renovate.json \
    hub/golusoris.json hub/golusoris-core.json
```

`--no-global` makes it read the files as repository configuration. Each step
runs only when the one before succeeded: `jq` writes the first document of a
file before it fails on trailing text, and the check must not validate that
part alone. A Go block with any other value reaches the validator and fails
the check. The planted
files `tests/fixtures/update-bot/planted-preset.json` and
`tests/fixtures/update-bot/planted-settings-sync.json` must each fail the
same command in place of the file they plant.
