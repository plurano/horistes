<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Status and roadmap

Horistes is below version 1.0, and no release has been published yet. Until the first release is published on the [releases page](https://github.com/plurano/horistes/releases), callers pin a full commit on `main` ([ADR-0024](adr/0024-public-before-the-first-release.md)). Below version 1.0, a minor version update can break a caller ([ADR-0069](adr/0069-the-first-release-is-0-1-0-from-release-please.md)).

Draft release notes for the initial release are kept in [Horistes 0.1.0](releases/0.1.0.md) ([ADR-0069](adr/0069-the-first-release-is-0-1-0-from-release-please.md)).

## What works today

- **Pull-request and repository checks:** reusable workflows for REUSE licence verification, Gitleaks secret scanning across Git history with expiring fingerprint exceptions, offline OSV vulnerability scans of pinned Python requirements, commit sign-off and credit verification, workflow linting and action pin verification (`actionlint` and `zizmor`), commit-msg hook copy verification, and OpenSSF Scorecard reporting for public repositories ([Workflow behaviour and permissions](workflows.md)).
- **Release and merge automation:** reusable workflows for `release-please` release pull requests, draft releases from tag artifacts, and a GitHub App merge train with a separate release fan-out workflow ([Workflow behaviour and permissions](workflows.md)).
- **Composite actions:** digest-verified HTTPS downloads with GitHub API fallback, Gitleaks binary installation, Rust mutation runs on changed lines, Docker Hub pull-through mirror setup, release pull-request CI approval, declared generated-file packaging, and a release cutoff check of `uv pip compile` lock files ([Using composite actions](actions.md)).
- **Adoption and verification tooling:** caller template rendering, side-by-side verdict checks before retiring an existing job, stranger release read-back without credentials, and action pin and floating runner-label checks ([Adopting shared workflows](adoption.md), [Keeping actions and runners current](pins.md)).
- **Renovate presets:** `default.json` for shared release waiting rules, vulnerability fast paths, batching, tool-archive and engine pins, and bot merges of aged non-major updates, alongside `settings-sync.json` for repositories with synced Rust toolchains and `lock-cutoff.json` for repositories whose lock command carries its own release cutoff ([Renovate presets](renovate.md)).

## Known gaps

These limits come from the draft [0.1.0 release notes](releases/0.1.0.md) and the guides in this tree:

- **Unsigned release files.** Files published by the release workflows do not yet carry signatures or provenance attestations ([issue 133](https://github.com/plurano/horistes/issues/133)).
- **Docker Hub in the licence check.** The licence workflow pulls its REUSE container image from Docker Hub by digest under a dated host exception and fails when Docker Hub cannot be reached ([issue 104](https://github.com/plurano/horistes/issues/104)).
- **PyPI in the workflow check.** The shared workflow check installs hash-pinned `zizmor` and `PyYAML` wheels from PyPI under a dated host exception ([ADR-0057](adr/0057-a-shared-workflow-check.md)).
- **Python requirements only in OSV scans.** The OSV workflow reads pinned Python requirements files only; other lock formats are not scanned ([issue 315](https://github.com/plurano/horistes/issues/315), [Python dependency scans](workflows.md#python-dependency-scans)).
- **Merge train and malformed forge answers.** A malformed answer from GitHub outside download handling can stop a sweep instead of skipping the affected pull request ([issue 319](https://github.com/plurano/horistes/issues/319)).
- **Merge train and upstream history syncs.** Squashing a pull request that brings in upstream history drops the link to upstream commits; hold such pull requests with a `hold` label and merge them manually ([issue 199](https://github.com/plurano/horistes/issues/199)).
- **Runner label `ubuntu-26.04` in the workflow check.** `actionlint` rejects `ubuntu-26.04` until the consuming repository declares the label in `.github/actionlint.yaml` ([issue 365](https://github.com/plurano/horistes/issues/365), [Caller templates](adoption.md#caller-templates)).
- **Default branch in caller templates.** Only the licence template takes `DefaultBranch` from the render context; other push-triggered templates write `main` and need a manual edit for another branch name ([Caller templates](adoption.md#caller-templates)).
- **Caller rendering and external pin checks from a checkout.** Caller templates are rendered locally with `tools/render.py` until the engine renders them directly, and other repositories run `make list-pins`, `make check-pins` and `make pin` from a checkout of Horistes ([Caller templates](adoption.md#caller-templates), [Action pins](pins.md#action-pins)).

## Roadmap

Open work is organised on the [milestones page](https://github.com/plurano/horistes/milestones) and in the [issue tracker](https://github.com/plurano/horistes/issues). No release dates are promised.
