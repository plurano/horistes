<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0129: The pull-request range judges credit

- **Status**: Accepted (amends [ADR-0095](0095-pull-requests-check-the-full-sign-off-ident.md))
- **Date**: 2026-12-21
- **Authors**: Lusoris

## Context

This record amends [ADR-0095](0095-pull-requests-check-the-full-sign-off-ident.md).
The shared [Sign-off workflow](../../.github/workflows/sign-off.yml) accepted
a commit that credited a tool if the author signed off correctly. The commit
hook and repository gate already refused the same message. Consumers that
relied on the workflow alone could therefore merge it.

## Decision

For each pull-request commit, `range_refused` in
[tools/commit_message.py](../../tools/commit_message.py) calls `judged` once.
It checks the message length first. For messages within the limit, it reports
both sign-off and credit findings so the author can fix them together.

The range passes the author's name and email to match the full sign-off
identity. The hook and gate continue to compare email alone because a forge
squash can use a different author name. The bot and clean merge exceptions
apply only to sign-offs.

## Consequences

For consumers of `Sign-off`, a pull request now fails if git reads a trailer
key other than `Signed-off-by` or `Migration` in a commit message, or if any
line starts with `Generated with` or `Co-authored-by:`. This includes a
co-author line that names a person. The workflow
reports the commit ID and each finding. A valid sign-off and a `Migration`
trailer can still share a trailer block.

Commits already on the base branch stay outside the range. The workflow
uses the checked-out merge's first parent as the base and its second parent
as the head, even when the event records an older base.
`test_cli_merge_stale_base_excludes_credit` and
`test_range_reports_wrong_ident_and_credit` in
[tests/test_commit_message_tool.py](../../tests/test_commit_message_tool.py)
cover the range boundary and the combined findings.

## Revisit trigger

Revisit the shared check if the upstream commit message checker enforces
the same credit rules on every pull-request commit.
