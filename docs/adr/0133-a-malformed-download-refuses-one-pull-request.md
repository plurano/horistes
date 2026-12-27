<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0133: A malformed download refuses one pull request

- **Status**: Accepted
- **Date**: 2026-12-22
- **Authors**: Lusoris

## Context

The merge train downloads generated files as an artifact. Some malformed
answers raised errors that the train did not turn into a refusal. One such
answer ended the sweep, so later repositories were not processed.

[ADR-0130](0130-the-train-checks-the-artifact-producer.md) accepts any
download address with a host and the API scheme. The train sends its token
with the first download request, so a listed address on another host would
have received the token.

## Decision

The [train](../../tools/merge_train.py) sends its token only to a download
address on the origin of `GITHUB_API_URL`: same scheme, host and port. The host
comparison ignores case, and a missing port means the default of the scheme.
An address with a user part, whitespace, a control character or a non-ASCII
character is malformed. The `expired` field of a listed entry must be true,
false, null or absent. An entry that breaks one of these rules refuses the
list, as in ADR-0130.

The storage address in the redirect may name any host, because the forge
chooses it and the train sends no token there. It must be readable and use the
API scheme.

These failures refuse the generated files of one pull request, and the sweep
goes on:

- the first answer is not a redirect or cannot be read
- the storage address cannot be read or requested
- a file member of the archive cannot be read

## Consequences

The note on the pull request names the reason, also when the same sweep then
lands or updates it. A download refusal names the artifact id and no address: a
storage address is signed, and a long address would push the reason out of the
note.

A forge that lists artifact downloads on an origin other than its API gets its
lists refused. The [train tests](../../tests/test_merge_train.py) cover each
case and check that the next repository is still processed.
