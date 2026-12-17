<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0118: A shared OSV scan reads lock files offline with dated exceptions

- **Status**: Accepted
- **Date**: 2026-11-23
- **Authors**: Lusoris

## Context

Callers need a failed check when a pinned dependency has a known vulnerability.
The lock files to scan are explicit because discovery can miss custom names
such as `requirements/tools.txt`. A scanner exit of zero can also accompany a
partial result when a populated file and an empty file are passed together.
The workflow follows the shared secret scan's pattern of testing detection
before trusting the caller's inputs.
[ADR-0055](0055-a-shared-secret-scan-keeps-dated-exceptions.md)

## Decision

- The [reusable workflow](../../.github/workflows/osv-scan.yml) fetches the
  SHA-256-pinned OSV-Scanner release binary, then downloads complete OSV
  archives over HTTPS for the selected ecosystems. PyPI is always included
  for the planted test. The download requests name only ecosystems. The
  `outside_hosts` input defaults to false and produces a failed check with
  a reason in the job summary.
  [ADR-0026](0026-a-call-that-analyses-nothing-fails.md)
- [The scan tool](../../tools/osv_scan.py) checks that the pinned scanner
  reports the certifi advisory for `2026.7.22` and passes `2026.10.19`. It
  also checks that a dated exception clears the advisory and that the
  checker refuses an undated entry.
- The caller can provide an OSV-Scanner TOML file containing
  `[[IgnoredVulns]]` entries. Each entry names one advisory ID, the first
  inactive day as a TOML local date, and a reason prefixed with a MEL category.
  The checker enforces the category's expiry limit and refuses duplicate IDs. The tool
  supplies the validated TOML explicitly so that a config beside a lock
  file cannot take precedence. An absent config produces an empty TOML.
  [ADR-0010](0010-one-longest-time-for-every-exception.md)
- The tool compares `lockfiles` with the Git index, including vendored
  files. It recognizes `*requirements*.txt`, any `.txt` under `requirements/`
  and the lock names below. Only `requirements.txt:path` may select a
  parser explicitly. It cannot override another known lock filename.
- All files use UTF-8 with LF line breaks. Before decoding requirements,
  reject UTF-16 and UTF-32 byte order marks and any coding declaration
  on line one or two, including UTF-8. A decoder such as `unicode_escape`
  can expose a pin inside what the scanner reads as a comment. The byte
  pattern and line selection follow pip 26.2.2,
  `pip/_internal/req/req_file.py` lines 98 and 596–606.
- Require canonical public versions in handwritten requirements, using
  the [PyPA version specifiers appendix](https://packaging.python.org/en/latest/specifications/version-specifiers/#appendix-parsing-version-strings-with-regular-expressions).
  Keep nonzero epochs in the match. Reject local versions such as `1.0+cpu`
  by name. pip 26.2.2 keeps an explicitly requested local label and compares
  release segments with zero padding (`pip/_vendor/packaging/specifiers.py`
  lines 965–972 and `version.py` lines 1198–1207). Scalibr
  [retains the spelling](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/extractor/filesystem/language/python/requirements/requirements.go#L322-L349)
  and [compares listed versions literally except for a leading v](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L137-L148).
  A synthetic advisory repeats the pin's spelling. Read the cached PyPI
  archive under the fetch validation bounds and reject different spellings
  equal after dropping trailing zero release segments. Keep the epoch and
  pre-release, post-release and development suffixes intact.

### Prove each release matches before scanning for findings

A package can appear in the inventory while the
[offline matcher skips it](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/matcher.go#L63-L70).
For example, the npm extractor classifies a `file:` archive as local.
Run the same pinned binary with `--offline --all-packages` and all caller
files in one pass against a temporary database. Give each distinct
ecosystem, normalized name and exact version its own synthetic advisory
with one `versions` entry and no ranges. Supply an empty config and keep
the proof report and database separate from caller findings and exceptions.

1. Compare the inventory with independent declarations per file. Require
   at least one package per file, the expected ecosystem for every entry,
   and exact agreement on names and versions. Reject duplicate requirements
   pins. Structured locks compare sets of installed releases.
2. Require each release's own advisory ID on that release in every file
   declaring it. Only the two local project shapes below are exempt.
3. Scan the same files against the real cache with the checked exceptions.
   Repeat the inventory check and fail on unexcepted findings, scanner
   errors or disagreement between exit status and findings.

### Structured lock coverage

Dependency requests alone do not declare installed releases. Unknown
top-level fields fail. The [offline tests](../../tests/test_osv_scan.py)
exercise the five formats and the distinction between listing and matching.

- [npm](https://docs.npmjs.com/cli/v11/configuring-npm/package-lock-json/#file-format)
  v1 uses nested `dependencies`, v3 uses `packages` and v2 requires both
  release sets to agree. Count aliases by target name. Only a
  [workspace target](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/extractor/filesystem/language/javascript/packagelockjson/packagelockjson.go#L289-L292)
  outside `node_modules`, without `resolved` and referenced by `link: true`,
  needs inventory coverage alone. A second nonlocal install of the same
  release still needs a match.
- [NuGet](https://github.com/NuGet/NuGet.Client/blob/7a84dac70389380433c19c244f6c26fc2df55688/src/NuGet.Core/NuGet.ProjectModel/ProjectLockFile/PackagesLockFileFormat.cs#L201-L230)
  v1 and v2 use `dependencies` by target. Only a `Project` with no fields
  beyond its type and optional dependencies can have an
  [empty report version](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/extractor/filesystem/language/dotnet/packageslockjson/packageslockjson.go#L149)
  and skip the match.
- [Cargo](https://github.com/rust-lang/cargo/blob/4260226109e0479cb88e1cb655cd19dded940c9f/crates/cargo-util-schemas/src/lockfile.rs#L15-L83)
  includes all packages, even source-less workspace members. For
  [uv](https://github.com/astral-sh/uv/blob/48b0225da22099b4dbe9fe0fe09cfcdad14f9245/crates/uv-lock/src/lock/mod.rs#L7074-L7100)
  v1, count every package except the
  [local virtual dot root](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/extractor/filesystem/language/python/uvlock/uvlock.go#L119-L138).
  Git, archive and registry sources always require a release match.

A name and version match cannot establish that a fork or private build
contains the same code as the public release.

## Consequences

The [repository caller](../../.github/workflows/osv-scan-check.yml) scans
both pinned Python requirements files on pull requests, pushes to main,
a daily schedule, and manual dispatch. Consumers can render the
[caller template](../../templates/callers/osv-scan.yml.tmpl) and supply their
own lock files and ecosystem list. Both callers also run on `merge_group`
and report the required `OSV scan` status through the result job.

Discovery covers locks and inventories of installed or resolved packages.
Project manifests that specify build inputs
([`go.mod`](https://go.dev/ref/mod#go-mod-file) and
[`pom.xml`](https://maven.apache.org/guides/introduction/introduction-to-the-pom.html))
are outside discovery. Neither can be listed or overridden. Supported files
are requirements, `uv.lock`, `Cargo.lock`, `package-lock.json` and
`packages.lock.json`. All remaining known names block the caller. Report
omissions by tracked path and listed files by path and unsupported format.

- `Pipfile.lock`, `poetry.lock`, `pdm.lock`, `pylock.toml`, `pylock.*.toml`,
  `composer.lock` and `npm-shrinkwrap.json` await issue 315.
- `apk-installed`, `dpkg-status`, `pubspec.lock`, `package_config.json`,
  `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, `buildscript-gradle.lockfile`,
  `gradle.lockfile`, `verification-metadata.xml`, `mix.lock`, `renv.lock`,
  `deps.json`, `packages.config`, `conan.lock`, `Gemfile.lock`, `gems.locked`,
  `cabal.project.freeze` and `stack.yaml.lock` also lack independent parsers.

Advisory completeness remains an upstream data responsibility. The tool
checks the ID and the names and types of supplied fields. For example, the
[OSV schema](https://ossf.github.io/osv-schema/#modified-field) requires
`modified`. In OSV-Scanner v2.7.1, the pinned Scalibr reader returns early
at [`enricher/vulnmatch/osvlocal/zip.go` lines 208–211](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/zip.go#L208-L211)
only if `protojson.Unmarshal` fails. Proto3 has no required fields, so an
otherwise valid record without `modified` loads and can still match. The
offline scanner fixture in [the tests](../../tests/test_osv_scan.py)
exercises this case.

An OSV exception can cover the whole advisory alias group. An expired
exception fails before the caller's scan and must be removed or renewed
within its MEL limit. A missing database or a change to the planted
expectations fails the run and requires investigation before consumers can
trust the scan.
