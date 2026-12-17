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
- With `--offline --all-packages`, each listed file must yield at least
  one package. Independently compare every name and exact version with
  the report for that file. Require PyPI for requirements and `uv.lock`,
  npm for `package-lock.json`, crates.io for `Cargo.lock` and NuGet for
  `packages.lock.json`. Missing or wrong ecosystems, missing or extra
  releases, duplicate requirements pins, unexcepted findings and scanner
  errors fail the check. The [tests](../../tests/test_osv_scan.py) include
  offline extraction.

### Structured lock coverage

Compare sets of normalized names and exact versions per file. A release
installed twice has the same advisories. Check every reported ecosystem
before collapsing duplicates. Dependency requests can differ from installed
versions after overrides, or have no installation for an optional peer.
Only resolved package records declare releases. Unknown top-level keys fail.

- [npm](https://docs.npmjs.com/cli/v11/configuring-npm/package-lock-json/#file-format)
  v1 uses nested `dependencies`, v3 uses `packages` and v2 requires both
  sets to agree. Scalibr prefers `packages`, so checking only its output
  would miss a conflicting legacy pin. Count aliases by target name.
  Count workspace targets, skip the local root and require each `link: true`
  to point to a local target in the map. In v2, match legacy `file:`
  links to these targets. Workspace patterns, bundled names, accepted
  ranges and peer requests add no installations.
- [Cargo](https://github.com/rust-lang/cargo/blob/4260226109e0479cb88e1cb655cd19dded940c9f/crates/cargo-util-schemas/src/lockfile.rs#L15-L83)
  uses every `[[package]]`, including source-less members, Git checkouts
  and alternate registries. Legacy `metadata` checksums describe those
  records. Refuse `replace`, legacy `root` and `patch.unused`.
- [uv](https://github.com/astral-sh/uv/blob/48b0225da22099b4dbe9fe0fe09cfcdad14f9245/crates/uv-lock/src/lock/mod.rs#L7074-L7100)
  v1 uses `[[package]]`. The
  [resolver manifest](https://github.com/astral-sh/uv/blob/48b0225da22099b4dbe9fe0fe09cfcdad14f9245/crates/uv-lock/src/lock/mod.rs#L6881-L6919)
  supplies workspace members, groups, constraints, overrides, exclusions,
  requirements, build constraints and static metadata. These are inputs
  to resolution. Require versions for editable, directory and virtual
  members. The [extractor](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/extractor/filesystem/language/python/uvlock/uvlock.go#L119-L138)
  skips only the local `virtual = "."` root, even when versioned. Refuse
  distribution artifacts on that root and the legacy `distribution` table.
- [NuGet](https://github.com/NuGet/NuGet.Client/blob/7a84dac70389380433c19c244f6c26fc2df55688/src/NuGet.Core/NuGet.ProjectModel/ProjectLockFile/PackagesLockFileFormat.cs#L201-L230)
  v1 and v2 use `dependencies` by target. Read every `resolved` version.
  The extractor emits a local `Project` reference with an empty version.
  Require that exact entry when the record contains only its type and
  optional dependencies. Refuse v3 target aliases, which the extractor misses.

For Git, URL, archive and alternate registry sources, require the same
ecosystem and exact release as for the default registry. A fork or private
build is matched by name and version only. Its code can differ from the
public release. A commit alone cannot cover a release. For example, the
[npm extractor](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/extractor/filesystem/language/javascript/packagelockjson/packagelockjson.go#L422-L441)
can classify a commit as `GIT`, which cannot establish npm coverage.

## Consequences

The [repository caller](../../.github/workflows/osv-scan-check.yml) scans
both pinned Python requirements files on pull requests, pushes to main,
a daily schedule, and manual dispatch. Consumers can render the
[caller template](../../templates/callers/osv-scan.yml.tmpl) and supply their
own lock files and ecosystem list. Both callers also run on `merge_group`
and report the required `OSV scan` status through the result job.

A tracked `Pipfile.lock`, `poetry.lock`, `pdm.lock`, `pylock.toml`,
`pylock.*.toml`, `composer.lock` or `npm-shrinkwrap.json` blocks the caller.
Omission fails with the tracked path. Listing fails with the path and
unsupported format. Support waits for issue 315 and independent coverage
of all dependency sections and ecosystems. For example, both readers
previously missed pins in custom Pipenv categories such as `docs`.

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
