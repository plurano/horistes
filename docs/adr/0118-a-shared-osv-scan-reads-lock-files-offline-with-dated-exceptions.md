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
- Before scanning, the tool compares `lockfiles` with the Git index and
  fails with the paths of any omitted supported locks or pinned requirements,
  including vendored files.
- The scan runs with `--offline` and checks the scanner's JSON to verify
  that every requested file contributed at least one package. Unexcepted
  vulnerabilities, missing results, and scanner errors fail the check.
  The [scanner tests](../../tests/test_osv_scan.py) replay these cases.

## Consequences

The [repository caller](../../.github/workflows/osv-scan-check.yml) scans
both pinned Python requirements files on pull requests, pushes to main,
a daily schedule, and manual dispatch. Consumers can render the
[caller template](../../templates/callers/osv-scan.yml.tmpl) and supply their
own lock files and ecosystem list. Both callers also run on `merge_group`
and report the required `OSV scan` status through the result job.

An OSV exception can cover the whole advisory alias group. An expired
exception fails before the caller's scan and must be removed or renewed
within its MEL limit. A missing database or a change to the planted
expectations fails the run and requires investigation before consumers can
trust the scan.
