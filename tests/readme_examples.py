# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Example README and adoption text used by the presentation tests."""

from __future__ import annotations

import re

MAX_LINES = 4096
MAX_NODE_LINE_CHARS = 35
GFM_NEWLINE = re.compile(r"\r\n|\r|\n")
FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})([^\n]*)$")
Fence = tuple[int, str, list[str]]
BADGE_LINE = re.compile(r"^\[!\[[^\]]*\]\(([^)\s]+)\)\]\(([^)\s]+)\)$")
WORKFLOW_STATUS_URL = re.compile(
    r"^https://img\.shields\.io/github/actions/workflow/status/"
    r"([^/]+/[^/]+)/([^/?#]+)(?:\?.*)?$"
)
WORKFLOW_LINK_URL = re.compile(r"^https://github\.com/([^/]+/[^/]+)/actions/workflows/([^/?#]+)$")
NODE_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NODE_LABEL = re.compile(
    rf"\b({NODE_ID.pattern})"
    r"(?:"
    r'\(\["([^"]+)"\]\)'
    r"|\(\[([^\]\"\n]+)\]\)"
    r'|[\[>]"([^"]+)"\]'
    r"|[\[>]([^\]\"\n]+)\]"
    r'|\("([^"]+)"\)'
    r"|\(([^)\"\n]+)\)"
    r")"
    r"(?::::([A-Za-z_][A-Za-z0-9_]*))?"
)
SOLID_ARROW = "-->"
NODE_EDGE = re.compile(re.escape(SOLID_ARROW) + r'(?:\|[^|\n]+\|)?|-\.(?:\s+"[^"]+"\s+\.)?->')
NODE_OR_EDGE = re.compile(rf"{NODE_LABEL.pattern}|{NODE_EDGE.pattern}")
HEREDOC_OPEN = re.compile(r"^cat[ \t]*>[ \t]*context\.toml[ \t]*<<('?)([A-Za-z0-9_]+)\1$")
COMMIT_PLACEHOLDER = "<full commit id>"
CONTEXT_STEP = "write context.toml"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
LICENCE_TEMPLATE = "templates/callers/licence.yml.tmpl"
PROJECT_REPO = "plurano/horistes"

BADGE_GROUPS: dict[int, str] = {
    1: "release/version",
    2: "CI/build",
    3: "security/scorecard",
    4: "standards",
    5: "licence",
    6: "support",
}
MERMAID_INIT = (
    "%%{init: {'theme': 'base', 'themeVariables': {"
    "'fontFamily': 'ui-sans-serif, Segoe UI, Helvetica, Arial, sans-serif', "
    "'fontSize': '15px', 'primaryColor': '#111a35', 'primaryTextColor': '#e2e8f0', "
    "'primaryBorderColor': '#3b82f6', 'lineColor': '#3b82f6', "
    "'edgeLabelBackground': '#111a35', 'tertiaryColor': '#0b1020'}}}%%"
)
REQUIRED_CLASSDEFS: tuple[str, ...] = (
    "classDef input fill:#0b1020,stroke:#06b6d4,stroke-width:2px,color:#e2e8f0",
    "classDef step fill:#111a35,stroke:#3b82f6,stroke-width:2px,color:#e2e8f0",
    "classDef decide fill:#111a35,stroke:#8b5cf6,stroke-width:2px,color:#e2e8f0",
)
WHAT_TERMS: tuple[str, ...] = ("workflow", "caller", "renovate", "action")
WHOM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\byour repositor(?:y|ies)\b", re.IGNORECASE),
    re.compile(r"\bfor\s+(?:the\s+)?(?:plurano|github|repositories|projects)\b", re.IGNORECASE),
    re.compile(r"\bshared\s+by\s+(?:plurano|github|repositories)\b", re.IGNORECASE),
)
GOVERNANCE_START = "<!-- praetor:readme-governance:start -->"

RENDER_COMMAND = (
    ".venv/bin/python tools/render.py render \\\n"
    "  --template templates/callers/licence.yml.tmpl \\\n"
    "  --context context.toml > licence-check.yml"
)
TITLE = "# Horistes"
# docs/adoption.md fills Shared.Version with the reviewed checkout's ref before a release.
CHECKOUT_REF = "main"
CHECKOUT_GUIDANCE = f"From a reviewed checkout of Horistes `{CHECKOUT_REF}`, write `context.toml`"
VERSION_SETTING = f'Version = "{CHECKOUT_REF}"'
COMMIT_LEAD = f"Replace `{COMMIT_PLACEHOLDER}` with the output of "
COMMIT_COMMAND = "git rev-parse HEAD"
COMMIT_GUIDANCE = f"{COMMIT_LEAD}`{COMMIT_COMMAND}`."
COMMIT_MARKER = f"\0{COMMIT_COMMAND}\0"
ADOPTION_LINK = "docs/adoption.md#caller-templates"
ADOPTION_MARKER = f"\0{ADOPTION_LINK}\0"
TOOLS_GUIDANCE = f"Use Python 3.12. See the [adoption guide]({ADOPTION_LINK})."
ACTIONLINT_LICENCE = (
    "If you create `.github/actionlint.yaml`, add your SPDX licence header or\n"
    "cover the file with a `REUSE.toml` annotation."
)
OPENING = "Reuse GitHub Actions workflows and Renovate presets in your repository."
ENTRY_LINKS = (
    "**[Documentation](https://plurano.github.io/horistes/)** · [Adopt](docs/adoption.md) · "
    "[Workflows](#workflows) · [Actions](#actions) · [Updates](#updates) · "
    "[Contribute](CONTRIBUTING.md)"
)

GOOD_README = f"""\
<div align="center">

  {TITLE}

  {OPENING}

  <!-- 1 release/version -->
  [![Release](https://img.shields.io/github/v/release/plurano/horistes?style=for-the-badge&labelColor=111a35&color=3b82f6&label=release)](https://github.com/plurano/horistes/releases)
  <!-- 2 CI/build -->
  [![Verification gate](https://img.shields.io/github/actions/workflow/status/plurano/horistes/ci.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Verification%20gate)](https://github.com/plurano/horistes/actions/workflows/ci.yml)
  <!-- 5 licence -->
  [![Licence](https://img.shields.io/badge/Licence-EUPL--1.2-3b82f6?style=for-the-badge&labelColor=111a35)](LICENSE)

</div>

{ENTRY_LINKS}

## How it works

```mermaid
{MERMAID_INIT}
flowchart TD
  {REQUIRED_CLASSDEFS[0]}
  {REQUIRED_CLASSDEFS[1]}
  {REQUIRED_CLASSDEFS[2]}

  repo["Your repository<br/>push or pull request"]:::input
  caller["Caller at a pinned commit<br/>thin workflow in .github/workflows"]:::step
  shared["Horistes workflow<br/>reusable job"]:::decide
  check["Check on the pull request<br/>reported status"]:::step
  renovate["Renovate<br/>proposes the next pin"]:::decide

  repo --> caller --> shared --> check
  renovate -. "pull request" .-> caller
```

## Use a workflow

{CHECKOUT_GUIDANCE}.

```sh
cat > context.toml <<'EOF'
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "<full commit id>"
{VERSION_SETTING}

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"

[RequiredChecks]
Required = '["Licence"]'
NotOwed = "[]"
Apps = "{{}}"
EOF
```

Before rendering, edit `context.toml`.
{COMMIT_GUIDANCE}
Keep `{VERSION_SETTING}` for this checkout.
Set `DefaultBranch` to your default branch so pushes trigger the check. Fill in `[Licence]`.
For the shared workflow check, add `ubuntu-26.04` to `self-hosted-runner.labels`
in `.github/actionlint.yaml`.
{ACTIONLINT_LICENCE}

{TOOLS_GUIDANCE}

```sh
make tools
{RENDER_COMMAND}
```

## Status

<div align="center">

  <!-- 2 CI/build -->
  [![Licence check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/licence-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35)](https://github.com/plurano/horistes/actions/workflows/licence-check.yml)
  <!-- 3 security/scorecard -->
  [![Code scanning](https://img.shields.io/github/actions/workflow/status/plurano/horistes/codeql.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Code%20scanning)](https://github.com/plurano/horistes/actions/workflows/codeql.yml)
  [![OSV scan check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/osv-scan-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=OSV%20scan%20check)](https://github.com/plurano/horistes/actions/workflows/osv-scan-check.yml)
  [![Scorecard check](https://img.shields.io/github/actions/workflow/status/plurano/horistes/scorecard-check.yml?branch=main&event=push&style=for-the-badge&labelColor=111a35&label=Scorecard%20check)](https://github.com/plurano/horistes/actions/workflows/scorecard-check.yml)
  [![OpenSSF Scorecard](https://img.shields.io/ossf-scorecard/github.com/plurano/horistes?style=for-the-badge&labelColor=111a35&label=OpenSSF%20Scorecard)](https://scorecard.dev/viewer/?uri=github.com/plurano/horistes)
  [![OpenSSF Best Practices](https://img.shields.io/cii/level/16453?style=for-the-badge&labelColor=111a35&label=OpenSSF%20Best%20Practices)](https://www.bestpractices.dev/projects/16453)
  [![Codacy](https://img.shields.io/badge/Analysis-Codacy-8b5cf6?style=for-the-badge&logo=codacy&logoColor=white&labelColor=111a35)](https://app.codacy.com/gh/plurano/horistes/dashboard)
  [![CodeRabbit](https://img.shields.io/badge/Reviews-CodeRabbit-8b5cf6?style=for-the-badge&logo=coderabbit&logoColor=white&labelColor=111a35)](https://coderabbit.ai)
  <!-- 4 standards -->
  [![HISS-21](https://img.shields.io/badge/Standards-HISS--21-06b6d4?style=for-the-badge&labelColor=111a35)](AGENTS.md)
  [![Power of 10](https://img.shields.io/badge/NASA_JPL-Power_of_10-3b82f6?style=for-the-badge&logo=nasa&labelColor=111a35)](CONTRIBUTING.md#modernized-nasa-jpl-power-of-10-rules)
  [![Conventional Commits](https://img.shields.io/badge/Commits-Conventional-8b5cf6?style=for-the-badge&logo=conventionalcommits&logoColor=white&labelColor=111a35)](CONTRIBUTING.md#commit-messages)
  [![REUSE](https://img.shields.io/badge/REUSE-compliant-06b6d4?style=for-the-badge&labelColor=111a35)](REUSE.toml)
  <!-- 6 support -->
  [![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-8b5cf6?style=for-the-badge&labelColor=111a35)](https://github.com/sponsors/lusoris)
  [![Ko-fi](https://img.shields.io/badge/Support-Ko--fi-8b5cf6?style=for-the-badge&labelColor=111a35)](https://ko-fi.com/lusoris)
  [![Discord](https://img.shields.io/badge/Discord-join-8b5cf6?style=for-the-badge&labelColor=111a35)](https://discord.gg/xrNmh56vb7)

</div>

{GOVERNANCE_START}
"""

GOOD_ADOPTION = f"""\
# Adopting shared workflows

## Caller templates

```sh
make tools
{RENDER_COMMAND}
```

```toml
RunnerTag = "ubuntu-26.04"
DefaultBranch = "main"

[Shared]
Repository = "plurano/horistes"
Commit = "<full id>"
Version = "<tag>"

[Licence]
CopyrightText = "2026 Owner <owner@example.org>"
Identifier = "EUPL-1.2"

[RequiredChecks]
Required = '["Licence"]'
NotOwed = "[]"
Apps = "{{}}"
```
"""
