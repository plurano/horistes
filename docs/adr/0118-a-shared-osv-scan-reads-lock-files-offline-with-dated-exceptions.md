<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0118: A shared OSV scan reads lock files offline with dated exceptions

- **Status**: Accepted
- **Date**: 2026-11-23
- **Authors**: Lusoris

## Context

The [OSV workflow](../../.github/workflows/osv-scan.yml) scans pinned Python
requirements only. Other lock formats in the repository are not scanned.
A successful scanner exit can hide a skipped file, and a package in the
inventory can still miss a matching advisory.

## Decision

The caller lists every tracked `*requirements*.txt` and every tracked
`.txt` under a `requirements/` directory, including vendored paths. The
[tool](../../tools/osv_scan.py), reading lock files in
[osv_locks](../../tools/osv_locks.py) and the database in
[osv_db](../../tools/osv_db.py), reports omissions by path. The only override,
`requirements.txt:path`, selects a custom requirements filename and fails
on known lock names. Require UTF-8 without a byte order mark, LF and exact
public pins. Reject local labels, coding declarations on either of the
first two lines, includes and other syntax that could change what the
extractor reads. Reject a backslash at the end of a line with an inline
comment: pip joins the next line into the comment, the extractor does not.

With `outside_hosts` enabled, the workflow downloads the SHA-256-pinned
scanner and the full PyPI database. It requires the CRC32C value of the
`x-goog-hash` header, which the
[object resource](https://cloud.google.com/storage/docs/json_api/v1/objects)
lists for every object not encrypted with a customer key; an MD5 value,
which composite objects lack, is checked for its form only. It validates
every archive member and the package fields that select an
advisory. The rest of the pinned schema is checked on each advisory that
names a pinned package, because the [offline loader](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/zip.go#L209-L211)
drops a record it cannot read without a message. A new field in an
unrelated advisory therefore stops no caller. All matching happens offline.
A disabled download fails the check. The archive is
staged beside the cache and replaces it only after validation. The download
deadline ends before the replacement, and nothing that can fail runs
after it.

### Prepare a temporary database

Keep every advisory naming a pinned PyPI distribution. Normalize the pin
and matching package name per [PEP 503](https://peps.python.org/pep-0503/#normalized-names)
because the [offline matcher](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L155-L167)
compares PyPI names literally. Leave the verified cache intact. An empty
selection still goes through the scanner and inventory check.

- The [pinned matcher](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L98-L108)
  stops at the first range that is neither an ecosystem nor a SemVer range,
  so a Git or unspecified range can hide a package range after it. Keep only
  the package ranges of an affected record that has one. Issue 316 tracks
  the Git part, fixed in [Scalibr](https://github.com/google/osv-scalibr/commit/348577b7ef16).
- The [pinned matcher](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L50-L60)
  orders SemVer range events with the PyPI comparator. A SemVer range in a
  record of a pinned name fails the scan with its advisory ID.
- An advisory naming the PyPI wildcard package `*` fails the scan with its
  ID: it concerns every pin, and the matcher would compare the name
  literally and drop it. The PyPI feed of 2026-12-18 held no SemVer range,
  no wildcard and no other range type before a package range.
- The [pinned matcher](https://github.com/google/osv-scalibr/blob/c80efcc25cd9e87731e9e82bf29509bc6ce0a855/enricher/vulnmatch/osvlocal/internal/vulns/vulnerability.go#L77-L90)
  ignores `limit` events, so it would report versions at or above the limit.
  An affected record of a pinned name with such an event in a package range
  fails the scan with its advisory ID, whatever version is pinned. No caller
  exception covers it; a corrected workflow revision does. The PyPI feed of
  2026-12-18 held none.
- The scanner can miss equivalent listed versions. Compare both spellings
  using [PyPA normalization](https://packaging.python.org/en/latest/specifications/version-specifiers/#normalization)
  and zero padding of release segments. Append the pin’s exact spelling
  when equal. Keep unrecognized strings literal.

### Check the scanner and the caller

Planted certifi scans use a database that holds one synthetic advisory for
the vulnerable release; they do not read the downloaded feed. They must find
it on the vulnerable release and find nothing on the newer release and under
a dated exception. No advisory added to the feed or removed from it can fail
the self-test or hide a missed finding. The checker must reject an undated
exception.

For each pinned name and release, prepare two synthetic advisories
through the same path; equal spellings of one release share them. One lists
an equivalent spelling. The other starts with a Git and an unspecified range
followed by an ecosystem range containing the pin. With an empty config,
require both IDs on every spelling in every file declaring it.

Scan again with the prepared PyPI data. Both reports must agree with the
independently parsed pins and PyPI ecosystem in each file. Empty files,
duplicates, scanner errors, inconsistent exit codes and unexcepted findings
fail the check. The [tests](../../tests/test_osv_scan.py) exercise both
match paths. They cannot establish upstream data completeness or the
correctness of the scanner’s comparisons inside a range.

Pass the validated TOML explicitly, using an empty file when absent. Each
`[[IgnoredVulns]]` entry needs a unique advisory ID, a MEL category and
reason as defined in [ADR-0073](0073-suppressions-name-a-mel-category.md),
and a future first inactive day within that category’s limit.
An exception may cover an advisory’s aliases.

## Consequences

The [repository caller](../../.github/workflows/osv-scan-check.yml) and
[template](../../templates/callers/osv-scan.yml.tmpl) report the required
check on merge groups too. Repositories with other lock formats need
separate coverage until issue 315 adds support.
