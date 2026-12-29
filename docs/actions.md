<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Using composite actions

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

## Overview

Inputs, outputs and hosts of each action are in the
[action table of the README](../README.md#actions).

| Action | What it does |
| :--- | :--- |
| `verified-download` | downloads a release file over HTTPS and checks its digest ([ADR-0058](adr/0058-shared-installer-actions.md)) |
| `install-gitleaks` | installs the pinned Gitleaks binary on Linux x86_64 ([ADR-0058](adr/0058-shared-installer-actions.md)) |
| `rust-mutation` | runs the installed `cargo-mutants` on changed Rust lines |
| `docker-hub-mirror` | adds a pull-through mirror for Docker Hub to the Docker daemon of the runner |
| `release-pr-ci` | approves waiting runs on release pull requests ([details](#release-pull-requests)) |
| `regenerate` | runs generators and hands their changes to the merge train ([details](#regenerating-files)) |

## Release pull requests

Pin each action to a full commit. Until the first release, pin a commit of
`main` and leave the version comment out
([ADR-0024](adr/0024-public-before-the-first-release.md)); afterwards pin
the release commit and record the tag in the comment.
After the `release-please` job, run this step in a dependent job with
`actions: write`, `pull-requests: read` and the GitHub CLI available.

```yaml
- uses: plurano/horistes/actions/release-pr-ci@<sha> # vX.Y.Z
  with:
    expected: ${{ needs.release-please.outputs.prs_created == 'true' }}
```

With `expected: true`, any eligible PR satisfies the wait. To wait for specific
PRs, pass up to 30 whitespace-separated `release-please--` branch names in
`expected-branches`. If any names are still missing after `tries`, the action
processes the listed PRs first, then fails and lists the missing names even
when `expected` is false.

The [reusable workflow](../.github/workflows/release-please.yml) exposes only
`prs_created`. If your job calls release-please directly with step ID `release`,
forward `steps.release.outputs.prs` as the job output `prs` and add this input
under `with` (an absent output means no PRs).

```yaml
expected-branches: ${{ join(fromJSON(needs.release-please.outputs.prs || '[]').*.headBranchName, ' ') }}
```

For a single PR, a job that forwards `steps.release.outputs.pr` as `pr` can
use `${{ fromJSON(needs.release-please.outputs.pr || '{}').headBranchName }}`
instead.

On Bash 3.2 and newer, the action matches the commit and branch exactly
and ignores case only in the repository owner and name.
It polls each PR and approves only matching runs that need approval.
If a run lookup exhausts its retries or an approval fails, the action reports
the branch and commit, finishes the remaining runs and PRs, and exits with status 1.
If a later PR listing fails, the action stops waiting, processes the last
successful list, reports any missing branches and exits with status 1.
A missing run produces a notice after the last attempt. The action warns once
when the list reaches 30 labeled PRs and once per head that reaches 100 runs.

## Regenerating files

For regeneration, check out the dependency branch at the push SHA with
`persist-credentials: false` in a separate `contents: read` job. The action
stops before running generators if `HEAD` differs from `GITHUB_SHA` or Git
ignore rules exclude a declared output. The `check` command also checks ignore
rules, and `write` checks them again after generation. Install the consumer
toolchain and Python 3.12 or newer, then run this step.

```yaml
- uses: plurano/horistes/actions/regenerate@<sha> # vX.Y.Z
```

List one repository-relative output path per line in `.github/generated-files`
on the default branch and in the checkout. A `#` starts a comment. Configure
the commands in `.github/regenerate.json`. This example runs Go module tidying.

```json
{
  "schema": "horistes.regenerate.v1",
  "passes": 3,
  "commands": [{"argv": ["go", "mod", "tidy"], "timeout": 300}]
}
```

The action runs 1–64 commands in order from the repository root without a
shell. Each timeout is 1–3600 seconds. On POSIX the action stops the generator's
process group on exit or timeout, while platforms without process groups can
stop only the direct child on timeout. There the action refuses a list that
holds both `argv` and built-in commands, because a process left by an `argv`
command could rewrite a pin after its check.
A single pass is the default. With 2–8 passes, the whole list repeats until
a pass leaves the files unchanged.
Failure to settle, a deletion or an undeclared change fails the step. So does
a command that changes the set of paths in `.github/generated-files`.
Because the train commits only file contents, existing outputs must keep
their executable status from `HEAD` and new outputs must be non-executable.
On filesystems that cannot represent executable bits, the action fails closed
and rejects changes to outputs tracked as executable (`100755`).
The manifest and files must fit the 16 MiB download limit
with room for ZIP headers, names and compression overhead.
An unchanged checkout produces no artifact. Set `upload: 'false'` to keep
the manifest and files on the runner only.

### Correcting pinned tool archive digests

When Renovate updates `<TOOL>_VERSION` in a workflow or `tool-versions.env`
([ADR-0131](adr/0131-the-preset-reads-tool-pins-with-digests.md)), add the
built-in `tool-digests` command to `.github/regenerate.json` and list each file
holding pins in `.github/generated-files`
([ADR-0145](adr/0145-one-generator-corrects-tool-digests.md)). Each command item
sets either `argv` or `builtin` (`"tool-digests"`), with `timeout` in seconds.
The composite step passes `TOOL_DIGESTS_TOKEN` from `github.token` only to the
built-in generator (`python3 -I -B .../tool_digests.py`); consumer `argv`
commands receive an environment copy without `TOOL_DIGESTS_TOKEN`. For `ZIZMOR`,
install the GitHub CLI (`gh`) on the runner so provenance verification can run.
That check also asks `tuf-repo-cdn.sigstore.dev` and `tuf-repo.github.com` for
its trusted roots, so an egress allow-list has to name both.
A repository whose own Renovate managers already move version and digest together
does not need the command for those pins; ADR-0145 names the tools for which that
works.

The command corrects digests and moves no version. The preset has managers for
the version lines of `CARGO_DENY`, `CARGO_MUTANTS`, `CARGO_SEMVER_CHECKS`,
`GITLEAKS`, `GOLANGCI_LINT` and `TRIVY`. For `ACTIONLINT`, `LEFTHOOK`,
`OSV_SCANNER` and `ZIZMOR` the repository needs a Renovate manager of its own.

`.github/generated-files`:

```text
tool-versions.env
.github/workflows/ci.yml
go.mod
go.sum
```

`.github/regenerate.json`:

```json
{
  "schema": "horistes.regenerate.v1",
  "commands": [
    {"argv": ["go", "mod", "tidy"], "timeout": 300},
    {"builtin": "tool-digests", "timeout": 300}
  ]
}
```

Built-in commands come after every `argv` command. The last write to a pin is
then the one that was compared with the publisher, and an `argv` command after
a built-in is a configuration error. A process that an `argv` command moves
into a session of its own is outside this rule: the action cannot stop it, so do
not start one.

In the first pass every `argv` command sees the old digests next to the new
version. This has two results for a command that reads the digests:

- A command that verifies an archive against them, such as an installer, fails
  there and ends the run before the built-in corrects anything. More passes do
  not help. Install such a tool in a workflow step outside `regenerate.json`, or
  keep a digest script of your own in front of the reader.
- A command that only copies the digests into its output needs `passes` set to 3
  or more: the second pass gives it the corrected digests, and the third shows
  that nothing changes any more. With one pass its output keeps the old digests,
  and the action reports no error.

#### Pin forms

A pin consists of `<TOOL>_VERSION` (`X.Y.Z` or `vX.Y.Z`) followed by one or
more SHA-256 digest assignments for the same `<TOOL>`, separated only by `#`
comment lines. Each line accepts optional indentation, `:` or `=`, optional
matching single or double quotes, an optional trailing ` # comment`, and `LF` or
`CRLF` endings. Digest variable names take one of three forms:

- `<TOOL>_SHA256` (defaults to `linux/x64`)
- `<TOOL>_SHA256_<PLATFORM>`
- `<TOOL>_<PLATFORM>_SHA256`

`<PLATFORM>` begins with `LINUX`, `MACOS`, `DARWIN`, or `WINDOWS`, optionally
followed by an architecture token (`X64`, `X86_64`, `AMD64`, `ARM64`,
`AARCH64`; default `x64`) and a C runtime token (`GNU`, `MUSL`, `MSVC`).
`MACOS` normalizes to `darwin`, `X64`/`X86_64`/`AMD64` normalize to `x64`, and
`ARM64`/`AARCH64` normalize to `arm64`. Only the 64 hexadecimal digest
characters change, always to lowercase; quotes, comments, line endings, and file permissions stay
intact.

A digest must belong to the archive that the table names. Where a publisher
ships the tool in several packings, a digest of another packing is replaced by
the digest of the named one, so run the generator once on current pins when you
adopt it: it must change nothing.

#### Covered tools

| Tool prefix | Publisher | Tag | Platforms and archive names | Verification source |
| :--- | :--- | :--- | :--- | :--- |
| `GITLEAKS` | `gitleaks/gitleaks` | `vX` | `linux` (`x64`, `arm64`), `darwin` (`x64`, `arm64`): `gitleaks_X_<os>_<arch>.tar.gz`; `windows` (`x64`, `arm64`): `gitleaks_X_windows_<arch>.zip` | `gitleaks_X_checksums.txt` |
| `TRIVY` | `aquasecurity/trivy` | `vX` | `linux` (`Linux-64bit`, `Linux-ARM64`), `darwin` (`macOS-64bit`, `macOS-ARM64`): `trivy_X_<plat>.tar.gz`; `windows` (`x64`): `trivy_X_windows-64bit.zip` | `trivy_X_checksums.txt` |
| `CARGO_DENY` | `EmbarkStudios/cargo-deny` | `X` | `linux` (`x86_64`, `aarch64` `musl`): `cargo-deny-X-<arch>-unknown-linux-musl.tar.gz`; `darwin` (`arm64`): `cargo-deny-X-aarch64-apple-darwin.tar.gz`; `windows` (`x64` `msvc`): `cargo-deny-X-x86_64-pc-windows-msvc.tar.gz` | `<asset>.sha256` (bare 64-hex digest) |
| `GOLANGCI_LINT` | `golangci/golangci-lint` | `vX` | `linux`, `darwin` (`amd64`, `arm64`): `golangci-lint-X-<os>-<arch>.tar.gz`; `windows` (`amd64`, `arm64`): `golangci-lint-X-windows-<arch>.zip` | `golangci-lint-X-checksums.txt` |
| `OSV_SCANNER` | `google/osv-scanner` | `vX` | `linux`, `darwin` (`amd64`, `arm64`): `osv-scanner_<os>_<arch>`; `windows` (`amd64`, `arm64`): `osv-scanner_windows_<arch>.exe` | `osv-scanner_SHA256SUMS` |
| `ACTIONLINT` | `rhysd/actionlint` | `vX` | `linux`, `darwin` (`amd64`, `arm64`): `actionlint_X_<os>_<arch>.tar.gz`; `windows` (`amd64`, `arm64`): `actionlint_X_windows_<arch>.zip` | `actionlint_X_checksums.txt` |
| `LEFTHOOK` | `evilmartians/lefthook` | `vX` | `linux` (`x86_64`, `arm64`), `darwin` (`MacOS_x86_64`, `MacOS_arm64`), `windows` (`Windows_x86_64`, `Windows_arm64`): the bare binary `lefthook_X_<Os>_<arch>`, on Windows with `.exe`, not the `.gz` | `lefthook_checksums.txt` |
| `CARGO_MUTANTS` | `sourcefrog/cargo-mutants` | `vX` | `linux` (`x64` `gnu`): `cargo-mutants-x86_64-unknown-linux-gnu.tar.gz`; `darwin` (`x64`): `cargo-mutants-x86_64-apple-darwin.tar.gz`; `windows` (`x64` `msvc`): `cargo-mutants-x86_64-pc-windows-msvc.zip` | Forge release `digest` field, marked at `27.1.0` |
| `CARGO_SEMVER_CHECKS` | `obi1kenobi/cargo-semver-checks` | `vX` | `linux` (`x86_64`, `aarch64` `gnu` and `musl`): `cargo-semver-checks-<arch>-unknown-linux-<libc>.tar.gz`; `darwin` (`x86_64`, `aarch64`): `cargo-semver-checks-<arch>-apple-darwin.tar.gz`; `windows` (`x86_64`, `aarch64` `msvc`): `cargo-semver-checks-<arch>-pc-windows-msvc.zip` | Forge release `digest` field, marked at `0.52.0` |
| `ZIZMOR` | `zizmorcore/zizmor` | `vX` | `linux` (`x86_64`, `aarch64` `gnu`): `zizmor-<arch>-unknown-linux-gnu.tar.gz`; `darwin` (`x86_64`, `aarch64`): `zizmor-<arch>-apple-darwin.tar.gz`; `windows` (`x64` `msvc`): `zizmor-x86_64-pc-windows-msvc.zip` | `gh attestation verify` bound to `refs/tags/vX`, marked at `1.33.1` |

#### Failure cases

The generator writes no file unless every pin across all declared files
resolves cleanly. A failure while a pin is resolved names the file, line, tool,
and reason. A failure to read, parse or write a declared file names that file,
and a wrong command item is named by its place in the list:

- A command item sets both `argv` and `builtin`, sets neither, or names an
  unknown `builtin`.
- An `argv` command follows a built-in command.
- Declared files contain no covered tool pin. Pairs of an `X.Y.Z` version
  and a digest that belong to a tool outside the table are reported on standard
  error as not covered and left unchanged. So is every other line that holds a 64-digit digest and contains the name of
  a covered tool, in any case and with `-`, `_` or nothing between its words,
  such as `TRIVY_CHECKSUM`, `trivySha256`, a line that starts with `export`, or a
  comment. A digest on another line than the name is not noticed. A value that starts with `$` only forwards a pin and is passed
  over. A declared file that does not exist is named on standard error as well.
- A covered tool pin uses an unknown or unsupported platform token, omits `GNU`
  or `MUSL` where the publisher ships both for that platform (such as
  `CARGO_SEMVER_CHECKS` on Linux), places a digest line without its
  `<TOOL>_VERSION` line directly before it, or pins conflicting versions of the
  same tool in a single file.
- An unmarked tool's checksum asset is missing, lacks an entry for the exact
  archive name, duplicates the entry, holds a non-hexadecimal digest, or
  disagrees with the streamed archive's SHA-256 hash; the generator never falls
  back to the forge release record.
- A marked tool's release now publishes a checksum asset (`checksum`,
  `shasum`, or `sha` directly followed by a digit, with an optional `-` or `_`
  between, in any case), indicating that the mark has lost its reason.
- A marked forge-record tool lacks a `sha256:<hex>` `digest` field on the
  release asset or disagrees with the downloaded archive, or `ZIZMOR` fails
  `gh attestation verify` (including when `gh` is absent or times out).
- Any URL or redirect uses a scheme other than `https`, exceeds its streaming
  size cap (1 MiB checksum file, 4 MiB API response, 512 MiB archive) or time
  limit after at most a single retry on transport errors, timeouts,
  or HTTP 5xx responses, or alters any byte outside 64-hex digest spans.
