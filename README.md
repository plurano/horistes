<div align="center">

  # Horistes

  Reuse GitHub Actions workflows and Renovate presets in your repository.

  <!-- 1 release/version -->
  [![Release](https://img.shields.io/badge/Release-first_one_in_preparation-3b82f6?style=for-the-badge&labelColor=111a35)](https://github.com/plurano/horistes/releases)
  <!-- 2 CI/build -->
  [![Verification gate](https://img.shields.io/github/actions/workflow/status/plurano/horistes/ci.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Verification%20gate)](https://github.com/plurano/horistes/actions/workflows/ci.yml)
  <!-- 5 licence -->
  [![Licence](https://img.shields.io/badge/Licence-EUPL--1.2-3b82f6?style=for-the-badge&labelColor=111a35)](LICENSE)

</div>

**[Documentation](https://plurano.github.io/horistes/)** · [Adopt](docs/adoption.md) · [Workflows](#workflows) · [Actions](#actions) · [Updates](#updates) · [Contribute](CONTRIBUTING.md)

## How it works

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'ui-sans-serif, Segoe UI, Helvetica, Arial, sans-serif', 'fontSize': '15px', 'primaryColor': '#111a35', 'primaryTextColor': '#e2e8f0', 'primaryBorderColor': '#3b82f6', 'lineColor': '#3b82f6', 'edgeLabelBackground': '#111a35', 'tertiaryColor': '#0b1020'}}}%%
flowchart TD
  classDef input fill:#0b1020,stroke:#06b6d4,stroke-width:2px,color:#e2e8f0
  classDef step fill:#111a35,stroke:#3b82f6,stroke-width:2px,color:#e2e8f0
  classDef decide fill:#111a35,stroke:#8b5cf6,stroke-width:2px,color:#e2e8f0

  repo["Your repository<br/>push or pull request"]:::input
  caller["Caller at a pinned commit<br/>thin workflow in .github/workflows"]:::step
  shared["Horistes workflow<br/>plurano/horistes @ full commit SHA"]:::decide
  check["Check on the pull request<br/>same code until the pin moves"]:::step
  renovate["Renovate<br/>opens the update to the next pin"]:::decide

  repo --> caller --> shared --> check
  renovate -. "pull request" .-> caller
```

## Use a workflow

Start with the [licence check](templates/callers/licence.yml.tmpl). It needs no
secrets. Its `licence` job only reads the repository (`contents: read`). Its
`required-checks` job also reads checks and workflow runs (`checks: read`,
`actions: read`) and writes one commit status (`statuses: write`). A check
rooted at `.` covers the whole repository.

1. From a reviewed checkout of Horistes `main`, write `context.toml` for the [caller template](templates/callers).

```sh
cat > context.toml <<'EOF'
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "<full commit id>"
Version = "main"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"

[RequiredChecks]
Required = '["Licence"]'
NotOwed = "[]"
Apps = "{}"
EOF
```

2. Before rendering, edit `context.toml`. Replace `<full commit id>` with the output of `git rev-parse HEAD`. Keep `Version = "main"` for this checkout. Set `DefaultBranch` to your default branch so pushes trigger the check. Fill in `[Licence]` for your repository. List in `Required` the check names your branch rules require.

3. Check that `python3` runs Python 3.12. Install the pinned tools into `.venv` and render the caller from the same checkout as shown in the [adoption guide](docs/adoption.md#caller-templates). To use a release instead, [check out the release commit and regenerate the caller](docs/adoption.md#upgrading-a-pinned-caller).

```sh
make tools
.venv/bin/python tools/render.py render \
  --template templates/callers/licence.yml.tmpl \
  --context context.toml > licence-check.yml
```

The command prints nothing and writes `licence-check.yml` with your SPDX
licence header, a `licence` job pinned to
`plurano/horistes/.github/workflows/licence.yml@<commit> # main`, a `result`
job named `Licence` and a `required-checks` job pinned to
`plurano/horistes/.github/workflows/required-checks.yml@<commit> # main`. Copy
the file to your repository's `.github/workflows/`
and keep the named licence in `LICENSES/`. For the shared workflow check
(actionlint 1.7.12), add `ubuntu-26.04` to `self-hosted-runner.labels` in
`.github/actionlint.yaml` as shown in [Caller templates](docs/adoption.md#caller-templates).
If you create `.github/actionlint.yaml`, add your SPDX licence header or
cover the file with a `REUSE.toml` annotation.

On a ready pull request you see three checks: `Licence / REUSE lint`, `Licence`
and `Required checks / Required checks`. The last one reads the checks in
`Required` once, right after `Licence`, and sets the commit status
`required-checks` when all have passed or one has failed. It does not wait: if
one is missing or still runs, the status stays unset or goes back to pending.
When `Required` names more than `Licence`, or pull requests come from forks,
where this job is skipped, also render
`templates/callers/required-checks.yml.tmpl`. That caller looks again twice an
hour and sets the status then.

On a draft, the `licence` and `required-checks` jobs are skipped and `Licence`
fails with `Gate not run on a draft`.

Run the new check alongside the existing one. [Compare their verdicts](docs/adoption.md#switching-a-consumer)
on a passing change and a planted failure before retiring the old job.

To move a caller to a newer version, follow [Upgrading a pinned caller](docs/adoption.md#upgrading-a-pinned-caller).

## Workflows

[Workflow behaviour and permissions](docs/workflows.md) covers licence checks,
secret scanning, dependency scans, releases and the merge train.

<details>
<summary>Workflow inputs, secrets, check names and external hosts</summary>

| File | Purpose | Inputs | Check | Hosts beyond the forge |
| :--- | :--- | :--- | :--- | :--- |
| `.github/workflows/licence.yml` | every file carries its licence information (`reuse lint`) | `runner` (Linux label, default `ubuntu-26.04`, the newest working image; the lint step is a container action and fails on a non-Linux runner); `root` (directory checked as the project root, default `.`) | `<calling job> / REUSE lint`; with another `root`, `<calling job> / REUSE lint (<root>)` ([ADR-0027](docs/adr/0027-a-narrowed-licence-run-is-named-for-its-folder.md)) | `docker.io` until 2027-01-31 ([ADR-0005](docs/adr/0005-host-exception-with-an-end.md)); the image is named by digest ([ADR-0008](docs/adr/0008-licence-tool-image-by-digest.md)) |
| `.github/workflows/secret-scan.yml` | scan of the caller's full history with Gitleaks on fingerprint-scoped exceptions that expire (`.gitleaksignore`), self-tested on planted keys first ([ADR-0055](docs/adr/0055-a-shared-secret-scan-keeps-dated-exceptions.md)) | `runner` (label, default `ubuntu-26.04`, the newest working image) | `<calling job> / Secret scan` | none |
| `.github/workflows/osv-scan.yml` | offline scan of pinned Python requirements only. Other lock formats are outside the scan ([ADR-0118](docs/adr/0118-a-shared-osv-scan-reads-lock-files-offline-with-dated-exceptions.md)) | `lockfiles` (required JSON array of paths, with `requirements.txt:` as the only parser prefix), `config` (default `osv-scanner.toml`), `outside_hosts` (boolean, default false, which fails the run), `runner` (Linux amd64 label, default `ubuntu-26.04`) | `<calling job> / OSV scan` | with `outside_hosts`, `osv-vulnerabilities.storage.googleapis.com` |
| `.github/workflows/sign-off.yml` | checks each pull-request commit for tool credit and matches sign-offs to the author's name and email. Bot and clean merge exemptions apply only to sign-offs ([ADR-0095](docs/adr/0095-pull-requests-check-the-full-sign-off-ident.md), [ADR-0129](docs/adr/0129-the-pull-request-range-judges-credit.md)) | `runner` (label, default `ubuntu-26.04`) | `<calling job> / Sign-off` | none |
| `.github/workflows/required-checks.yml` | one-shot tail: judges every owed check run and commit status on the head commit and posts the `required-checks` status once after the gate `result` job ([ADR-0108](docs/adr/0108-a-reusable-workflow-judges-the-required-checks.md)) | `runner` (label, default `ubuntu-26.04`); `required` (JSON list, required); `pull-request-only`, `not-owed` (JSON lists, default `[]`); `apps` (JSON object, default `{}`) | `<calling job> / Required checks` | commit status context `required-checks`; write scope `statuses` |
| `.github/workflows/required-checks-sweep.yml` | scheduled sweep: judges open pull heads and the default branch head when a gating tail did not run (forks, untailed producers) ([ADR-0108](docs/adr/0108-a-reusable-workflow-judges-the-required-checks.md)) | `runner` (label, default `ubuntu-26.04`); `required` (JSON list, required); `pull-request-only`, `not-owed` (JSON lists, default `[]`); `apps` (JSON object, default `{}`); the same inputs as the tail workflow | `Required checks / Required checks` from [required-checks-caller.yml](.github/workflows/required-checks-caller.yml) | commit status context `required-checks`; write scope `statuses` |
| `.github/workflows/workflow-check.yml` | lint of the caller's workflows with actionlint and pin check of outside actions and called workflows with zizmor ([ADR-0057](docs/adr/0057-a-shared-workflow-check.md)) | `runner` (label, default `ubuntu-26.04`, the newest working image) | `<calling job> / Workflow check` | `pypi.org`, `files.pythonhosted.org` until 2027-01-20 ([ADR-0005](docs/adr/0005-host-exception-with-an-end.md), [ADR-0057](docs/adr/0057-a-shared-workflow-check.md)); the zizmor and PyYAML wheels are hash-pinned |
| `.github/workflows/scorecard.yml` | the supply-chain checks of the OpenSSF Scorecard action, reported to code scanning and kept as the artifact `scorecard-result` | `outside_hosts` (boolean, default false: the run fails, [ADR-0026](docs/adr/0026-a-call-that-analyses-nothing-fails.md)); `publish` (boolean, default false). The repository's own caller and the consumer template enable both inputs for public repositories, publishing the result under the caller's name ([ADR-0115](docs/adr/0115-scorecard-callers-publish-by-visibility.md)) | `<calling job> / Public repository`, `<calling job> / Analysis`; with `outside_hosts` false, `Analysis` is the failed refusal and the analysis job reports as `Analysis (not started)` | with `outside_hosts`: `www.bestpractices.dev`, `api.deps.dev`, `api.osv.dev`, `oss-fuzz-build-logs.storage.googleapis.com`; with `publish`: `api.scorecard.dev`, `fulcio.sigstore.dev`, `rekor.sigstore.dev`, `tuf-repo-cdn.sigstore.dev` ([ADR-0013](docs/adr/0013-scorecard-behind-a-switch.md)) |
| `.github/workflows/draft-release.yml` | creates a draft release for a pushed tag from an artifact holding the release files | `runner` (label, default `ubuntu-26.04`); `artifact` (name of the artifact holding the files, default `release-files`) | `<calling job> / Store the files in a draft release` | none |
| `.github/workflows/release-please.yml` | proposes release pull requests and creates forge releases from Conventional Commits through a GitHub App token ([ADR-0056](docs/adr/0056-release-please-and-the-commit-hook-are-shared.md)); the release commit is written by the app, so the caller's config sets a top-level `signoff` to the app bot's commit address (`<app-slug>[bot] <<user id>+<app-slug>[bot]@users.noreply.github.com>`), else a commit-message check that requires `Signed-off-by` refuses the release pull request; the workflow output `prs_created` is "true" when a release pull request was opened or updated | `runner` (label, default `ubuntu-26.04`); `app_client_id` (required); `config_file` (default `release-please-config.json`); `manifest_file` (default `.release-please-manifest.json`); `issues_permission` (default `write`; an empty string asks for no issues scope, for a release app installed without it, [ADR-0123](docs/adr/0123-a-release-please-caller-sets-the-issues-scope-and-reads-prs-created.md)); secret `app_private_key` (required) | `<calling job> / Release please`, never a check of a pull request | none |
| `.github/workflows/hook-copy.yml` | verifies that the caller's copy of the commit-msg hook files matches the repository source at the pinned commit and passes its test suite ([ADR-0056](docs/adr/0056-release-please-and-the-commit-hook-are-shared.md)) | `runner` (label, default `ubuntu-26.04`); `hooks_path` (default `.config/hooks`) | `<calling job> / Hook copy` | none |
| `.github/workflows/merge-train.yml` | in every repository the merge-train app is installed on, lands one clean pull request (through the merge queue where the default branch has one) or updates the next one by merge ([ADR-0029](docs/adr/0029-a-forge-app-drives-the-merge-train.md), [ADR-0034](docs/adr/0034-the-merge-train-queues-where-the-branch-has-a-merge-queue.md), [ADR-0037](docs/adr/0037-the-merge-train-writes-the-squash-message.md), [ADR-0039](docs/adr/0039-the-merge-train-closes-the-issues-its-merges-name.md), [ADR-0040](docs/adr/0040-the-merge-train-leaves-a-release-to-its-writer.md), [ADR-0041](docs/adr/0041-the-merge-train-refreshes-a-draft-stopped-pull-request.md), [ADR-0062](docs/adr/0062-dependency-updates-wait-while-a-security-update-is-open.md), [ADR-0067](docs/adr/0067-the-train-settles-reviews-before-landing.md), [ADR-0068](docs/adr/0068-the-train-holds-on-failed-code-scanning.md), [ADR-0070](docs/adr/0070-the-train-holds-on-unanswered-review-bodies.md), [ADR-0076](docs/adr/0076-train-holds-on-a-required-status.md), [ADR-0079](docs/adr/0079-dependency-updates-wait-while-a-session-pull-request-lands.md), [ADR-0080](docs/adr/0080-the-train-outlasts-transient-forge-errors.md), [ADR-0090](docs/adr/0090-the-train-holds-on-an-incomplete-review.md), [ADR-0092](docs/adr/0092-the-train-requires-a-completed-review-on-the-head.md), [ADR-0093](docs/adr/0093-a-person-commit-ends-the-dependency-exemption.md), [ADR-0094](docs/adr/0094-the-review-settle-rule-leaves-the-rules-step.md), [ADR-0096](docs/adr/0096-the-release-labels-module-leaves-the-release-step.md)) | `app_client_id` (required); `runner` (required, needs python3 and openssl); `switch` (default `on`); `merge_method` (default `SQUASH`); `accept_states` (default empty); `min_age_days` (default 3); `release_age_repositories` (default empty); `hold_labels` (default `hold,do-not-merge,planted`, one line of at most 4096 characters); `dependency_branches` (default `renovate/ dependabot/`); `regenerate_label` (default `rebase`, empty turns the recreate request off); `regenerate_workflows` (up to 10 space-separated producer paths, default `.github/workflows/regenerate.yml .github/workflows/generated-files.yml`, empty accepts none, [ADR-0130](docs/adr/0130-the-train-checks-the-artifact-producer.md)); `onboarding_branches` (default `renovate/configure`, exact head names; an unsigned head of these is never asked to be recreated); `person_branches` (default `release-please--`); `ready_batch` (default 1, whole number 1–100, held drafts marked ready per sweep); `release_off` (default empty); `release_workflow` (default `merge-train-release.yml`); `security_labels` (default `security`); `required_status`, `review_bots`, `session_authors` (default empty); `session_hold_hours` (default 4, whole hours 1–48); secret `app_private_key` | `<calling job> / Merge train`, never a check of a pull request | none |
| `.github/workflows/merge-train-release.yml` | release fan-out in a separate run dispatched by the train job after uploading a nonempty release list, while the train run may still be in progress ([ADR-0098](docs/adr/0098-the-release-fan-out-runs-in-its-own-workflow-run.md)) | `train_run_id`, `runner` and `app_client_id` (required); `train_workflow` (default `merge-train.yml`); `artifact_id` (default empty, set by the train); `release_max_parallel` (default 3, whole number 1–3); secret `app_private_key` | `<calling job> / Release pull request and release`, never a check of a pull request | none |

</details>

## Actions

[Composite action examples](docs/actions.md) cover verified downloads,
Gitleaks, Rust mutation testing, Docker mirrors and release automation.

<details>
<summary>Action inputs, outputs and external hosts</summary>

| File | Purpose | Inputs | Outputs | Hosts beyond the forge |
| :--- | :--- | :--- | :--- | :--- |
| `actions/verified-download/action.yml` | bounded, digest-verified release download over HTTPS; a failed `github.com` release download falls back to `gh release download` ([ADR-0058](docs/adr/0058-shared-installer-actions.md), [ADR-0071](docs/adr/0071-a-failed-release-download-falls-back-to-the-forge-api.md)) | `url` (required); `sha256` (required); `output` (required); `max-bytes` (default `33554432`); `timeout-seconds` (default `120`) | `lib` (absolute path of `verified-download.sh`) | host of `url` (HTTPS only); `api.github.com` on the fallback |
| `actions/install-gitleaks/action.yml` | installs pinned Gitleaks release binary after SHA-256 verification on Linux/x86_64 ([ADR-0058](docs/adr/0058-shared-installer-actions.md), [ADR-0071](docs/adr/0071-a-failed-release-download-falls-back-to-the-forge-api.md)) | `version` (required, no leading `v`); `sha256` (required); `install-dir` (required) | `path` (absolute path of installed `gitleaks` binary) | `github.com`; `api.github.com` on the fallback |
| `actions/rust-mutation/action.yml` | runs the installed `cargo-mutants` on changed Rust lines and writes the counts and missed mutants to the step summary | `base-sha` and `head-sha` (required; both commits and their merge base must be available in the checkout) | none | Cargo dependency sources used by the consumer build |
| `actions/docker-hub-mirror/action.yml` | merges a pull-through mirror into `/etc/docker/daemon.json` and restarts Docker so `docker.io` pulls go through the mirror, preserving existing daemon settings | `mirror` (default empty: the script's default `https://mirror.gcr.io`) | none | host of `mirror` and the runner's Docker daemon (`sudo`, Linux only; skips on other runners or without `docker`) |
| `actions/release-pr-ci/action.yml` | approves waiting CI runs on release PR heads ([ADR-0128](docs/adr/0128-shared-release-pr-ci-and-regenerate-actions.md)) | `repository` (current repository), `token` (job token), `expected` (`false`), `expected-branches` (empty), `tries` (`18`), `wait` (`10` seconds), `list-backoff` (`2` seconds) | none | none |
| `actions/regenerate/action.yml` | runs consumer generators and packages declared changes for the merge train ([ADR-0128](docs/adr/0128-shared-release-pr-ci-and-regenerate-actions.md)) | `config` (`.github/regenerate.json`), `out` (`${{ runner.temp }}/regenerated`), `upload` (`true`), `retention-days` (`7`) | `regenerated` (`true` or `false`), `manifest` (path or empty) | artifact storage and hosts used by consumer commands |

</details>

## Updates

### The preset other repositories extend

Add the [shared preset](default.json) to `renovate.json`. Keep local overrides
in the consuming repository.

```json
{
  "extends": ["github>plurano/horistes"]
}
```

[Read the update rules](docs/renovate.md#the-preset-other-repositories-extend)
for release ages, exceptions and package groups.

### The preset for a repository under settings sync

Use the [settings sync instructions](docs/renovate.md#the-preset-for-a-repository-under-settings-sync)
when a central service manages the repository settings.

## Maintenance

Repository layout, local gate prerequisites, release verification, dependency
pin tools and decision records are in [Maintaining Horistes](docs/maintenance.md).

## Status

<div align="center">

  <!-- 2 CI/build -->
  [![Licence check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/licence-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Licence%20check)](https://github.com/plurano/horistes/actions/workflows/licence-check.yml)
  <!-- 3 security/scorecard -->
  [![Code scanning](https://img.shields.io/github/actions/workflow/status/plurano/horistes/codeql.yml?branch=main&event=push&style=for-the-badge&logo=github&logoColor=white&labelColor=111a35&label=Code%20scanning)](https://github.com/plurano/horistes/actions/workflows/codeql.yml)
  [![OSV scan check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/osv-scan-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=OSV%20scan%20check)](https://github.com/plurano/horistes/actions/workflows/osv-scan-check.yml)
  [![Scorecard check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/scorecard-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Scorecard%20check)](https://github.com/plurano/horistes/actions/workflows/scorecard-check.yml)
  [![OpenSSF Scorecard](https://img.shields.io/ossf-scorecard/github.com/plurano/horistes?style=for-the-badge&labelColor=111a35&label=OpenSSF%20Scorecard)](https://scorecard.dev/viewer/?uri=github.com/plurano/horistes)
  [![OpenSSF Best Practices](https://img.shields.io/cii/level/16453?style=for-the-badge&labelColor=111a35&label=OpenSSF%20Best%20Practices)](https://www.bestpractices.dev/projects/16453)
  [![Codacy](https://img.shields.io/badge/Analysis-Codacy-8b5cf6?style=for-the-badge&logo=codacy&logoColor=white&labelColor=111a35)](https://app.codacy.com/gh/plurano/horistes/dashboard)
  [![CodeRabbit](https://img.shields.io/badge/Reviews-CodeRabbit-8b5cf6?style=for-the-badge&logo=coderabbit&logoColor=white&labelColor=111a35)](https://coderabbit.ai)
  <!-- 4 standards -->
  [![HISS-21](https://img.shields.io/badge/Standards-HISS--21-06b6d4?style=for-the-badge&logo=nasa&labelColor=111a35)](AGENTS.md)
  [![Power of 10](https://img.shields.io/badge/NASA_JPL-Power_of_10-3b82f6?style=for-the-badge&logo=nasa&labelColor=111a35)](CONTRIBUTING.md#modernized-nasa-jpl-power-of-10-rules)
  [![Conventional Commits](https://img.shields.io/badge/Commits-Conventional-8b5cf6?style=for-the-badge&logo=conventionalcommits&logoColor=white&labelColor=111a35)](CONTRIBUTING.md#commit-messages)
  [![REUSE](https://img.shields.io/badge/REUSE-compliant-06b6d4?style=for-the-badge&labelColor=111a35)](REUSE.toml)
  <!-- 6 support -->
  [![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-8b5cf6?style=for-the-badge&logo=githubsponsors&logoColor=white&labelColor=111a35)](https://github.com/sponsors/lusoris)
  [![Ko-fi](https://img.shields.io/badge/Support-Ko--fi-8b5cf6?style=for-the-badge&logo=kofi&logoColor=white&labelColor=111a35)](https://ko-fi.com/lusoris)
  [![Discord](https://img.shields.io/badge/Discord-join-8b5cf6?style=for-the-badge&labelColor=111a35&logo=discord&logoColor=white)](https://discord.gg/xrNmh56vb7)

</div>

Horistes is below version 1.0, so a minor version can break a caller. No
release is published yet; callers pin a full commit SHA on `main` until
`v0.1.0` appears on the [releases page](https://github.com/plurano/horistes/releases).
The [draft notes for 0.1.0](docs/releases/0.1.0.md) describe the first version
and its known gaps, and
[ADR-0069](docs/adr/0069-the-first-release-is-0-1-0-from-release-please.md)
describes the release process.

## Name

Horistes (pronounced ho-RIS-tees) comes from the Greek *horistes*, a boundary
commissioner who fixes limits. Earlier records use the working name
`shared-ci`. [ADR-0023](docs/adr/0023-the-name-is-horistes.md) explains the
name and why callers depend on its spelling.

## Licence

EUPL-1.2, see [LICENSE](LICENSE).

<!-- praetor:readme-governance:start -->
Praetor manages this repository's declared governance policy. This managed
block records adoption state; it is not a verification certificate.

**Verification**: `make verify-all` runs the repository's configured
verification cascade.

**HISS Audit**: `praetorctl audit` enforces policy, generated-surface
integrity, and the debt ratchet.

**Context Sync**: `praetorctl compile-context --verify` verifies every
generated agent context against `AGENTS.md`.

**Debt Baseline**: `.standards-baseline.json` anchors the debt ratchet at
0 recorded infractions; audit forbids growth.
<!-- praetor:readme-governance:end -->
