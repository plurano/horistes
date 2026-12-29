---
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
hide:
  - navigation
  - toc
---

<div class="vx-hero" markdown>

<div class="vx-hero__intro" markdown>

# Horistes

Reusable GitHub Actions workflows, actions and Renovate presets for repository owners who want one maintained copy of their checks.
Your repository calls each check at a pinned commit, so a new version arrives only with a commit that moves that pin.

[Add your first check](adoption.md){ .md-button .md-button--primary }
[See the workflows](workflows.md){ .md-button }

</div>

<div class="vx-hero__command" markdown>

Render a caller

```sh
make tools
.venv/bin/python tools/render.py render \
  --template templates/callers/licence.yml.tmpl \
  --context context.toml > licence-check.yml
```

The command reads `context.toml`; [write that file first](adoption.md#caller-templates).

</div>

</div>

## Start here

<div class="vx-steps" markdown>

1. [Render a caller](adoption.md#caller-templates) from `templates/callers/` with a full Horistes commit and your licence header. Start with the licence check: it needs no secrets. It reads the repository, its checks and its workflow runs, and writes one commit status, `required-checks`, or `required-checks (push)` for a push.
2. [Compare verdicts](adoption.md#switching-a-consumer) side by side on a passing change and a planted failure before retiring your old workflow.
3. [Extend the Renovate preset](renovate.md#extending-the-preset) in `renovate.json` so Renovate opens a pull request for the next pinned commit. It merges minor, patch and digest updates of Horistes by itself once the checks are green; [turn that off](renovate.md#stop-a-merge-by-the-bot) to decide on each one.
4. [Upgrade a pinned caller](adoption.md#upgrading-a-pinned-caller) by hand by checking the release notes and moving the commit pin in a pull request.

</div>

## How a call works

<figure class="vx-figure" markdown>

![How a pinned workflow call works: your repository runs a caller with a pinned commit, Horistes runs the shared workflow and reports the check result on your pull request, and Renovate proposes the next pin.](assets/call-flow.light.svg#only-light){ width="880" height="230" }
![How a pinned workflow call works: your repository runs a caller with a pinned commit, Horistes runs the shared workflow and reports the check result on your pull request, and Renovate proposes the next pin.](assets/call-flow.dark.svg#only-dark){ width="880" height="230" }

<figcaption markdown>Your repository keeps a thin caller pinned to a full Horistes commit. The Horistes workflow runs the check and reports its status on your pull request; with the shared preset, Renovate opens a pull request that moves the pin.</figcaption>

</figure>

## Guides and reference

<div class="grid cards" markdown>

- **[Workflows](workflows.md)**

    ---

    What each reusable workflow does, from licence checks and secret scans to releases, with details on permissions, the merge train and links to all inputs.

- **[Actions](actions.md)**

    ---

    What each composite action does, with worked examples for release pull requests and file regeneration and links to all inputs.

- **[Renovate preset](renovate.md)**

    ---

    Shared update rules, release waiting times, vulnerability fast paths, archive and engine pins, batching and settings-sync overrides.

- **[Pins](pins.md)**

    ---

    Commit pins with release comments for outside actions and called workflows, plus refusal of floating hosted runner labels.

- **[Status](status.md)**

    ---

    What works today, draft notes for the first release, known gaps and the milestone tracker.

- **[Decision records](adr/README.md)**

    ---

    Architectural decision records covering workflow boundaries, declared hosts, pinning, release read-back and the merge train.

</div>

## Status and name

Horistes is below version 1.0, and the first release has not been published yet. Minor versions can break a caller until 1.0; read [Status and roadmap](status.md) and the draft [0.1.0 release notes](releases/0.1.0.md).

Horistes (pronounced ho-RIS-tees) comes from the Greek *horistes*, a boundary commissioner who fixes limits ([ADR-0023](adr/0023-the-name-is-horistes.md)).
