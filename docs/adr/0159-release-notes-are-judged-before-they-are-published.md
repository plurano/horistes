<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0159: Release notes are judged before they are published

- **Status**: Accepted (extends [ADR-0056](0056-release-please-and-the-commit-hook-are-shared.md) and [ADR-0098](0098-the-release-fan-out-runs-in-its-own-workflow-run.md))
- **Date**: 2026-12-31
- **Authors**: Lusoris

## Context

release-please turns the description of the merged release pull request into the
release. Its compare address can name a base tag that was never made, and an
address can name a repository that has moved. A reader of the release then
meets a dead link.

## Decision

[release_links.py](../../tools/release_links.py) reads the pull requests of the
default branch that carry the pending label and judges the forge addresses in
their descriptions. It asks for `bodyHTML`, the description as the forge has
rendered it, and takes the addresses of the links and images in it. The forge
decides what is a link and what is code; the tool reads no Markdown. Both
[release-please.yml](../../.github/workflows/release-please.yml) and
[merge-train-release.yml](../../.github/workflows/merge-train-release.yml) run
it before the step that creates releases, as
`test_both_workflows_check_before_the_release` checks.

This record holds the decisions, and each one names a test that shows it. How an
address is read and how the forge is asked is described in
[release_links.py](../../tools/release_links.py) only.

- **What has to exist.** A compare base has to be a tag, a branch or a commit of
  the repository: `test_compare_base_has_to_exist`. The other end only has to be
  written, because its tag is made with the release. A repository has to exist
  under the name written: `test_repository_has_to_carry_its_present_name`. The
  address of a file or folder has to name one, and an image in a repository has to
  show a file, apart from the pictures under "Repository only":
  `test_image_has_to_exist`.
- **The tag of the release.** It is not made yet, so a file at that tag is looked
  up on the default branch:
  `test_file_at_the_tag_of_the_release_is_read_on_the_default_branch`. The compare
  address of the repository names the tag:
  `test_only_the_own_compare_address_names_the_tag_of_the_release`.
- **Repository only.** Of badges, attachments, release files and wiki images under
  the address of a repository, only the repository is judged:
  `test_only_the_repository_of_other_files_is_judged`. The same holds for commits,
  pull requests, issues and releases:
  `test_address_in_a_known_form_is_not_printed`.
- **The page has the last word.** Before an address counts as dead, the tool opens
  it without a token. A page that opens for anyone makes it live, but never an old
  repository name, a relative step or a path behind `.git`:
  `test_address_that_opens_for_anyone_is_not_dead`. An image has to open as a
  file: `test_picture_that_opens_has_to_be_a_file`.
- **Spellings.** Another spelling of the host or the path is judged as the address
  it leads to. The spellings covered are the cases of
  `test_other_spellings_of_the_forge_are_judged` and
  `test_address_is_read_as_the_forge_reads_it`.
- **Left alone.** Signer identities, text that is no link, other hosts and links
  without a leading slash are not judged:
  `test_text_and_other_hosts_are_no_links`. Neither are accounts, wiki images on
  the host for raw files, and the pages of the forge that `FORGE_PAGES` in
  [release_links.py](../../tools/release_links.py) lists.
- **Unknown forms are visible.** A link to the forge in a form that the tool
  does not know, or a compare base in another repository, is printed as
  `not checked`. Only an unknown or renamed repository in it is a finding:
  `test_address_in_no_known_form_is_printed`.
- **Merged fails, open warns.** A finding on a merged pull request fails the job.
  On an open one it is a warning, so the bot can still refresh it:
  `test_open_pull_only_warns`.
- **A failed read is no pass.** An answer about a merged pull request that cannot
  be read fails the job: `test_failed_read_is_no_pass`. When the page opened
  without a token fails, the finding stays:
  `test_address_that_opens_for_anyone_is_not_dead`.
- **Notes cannot steer the token.** A name that leads out of the tag folder never
  gets into the path of a tag look-up:
  `test_coming_tag_cannot_leave_the_tag_folder`. A redirect to another host gets no token:
  `test_redirect_to_another_host_gets_no_token`.
- **Bounds.** The look-ups of one run are limited in number and time, and a run
  that reaches a limit fails for a merged pull request:
  `test_lookups_are_bounded`. The values are constants in
  [release_links.py](../../tools/release_links.py).

## Consequences

Some dead addresses still pass. A link in no known form passes with a line
in the output that names it as not checked, which
`test_address_in_no_known_form_is_printed` shows. Another rare spelling that the
tool misreads can pass without such a line. When a published description shows
one, it is a defect and gets a fix with a test.

A dead address stops the release until someone edits the description and runs
the job again. A private repository that the token of the run cannot read counts
as gone. In a private repository that it can read, an address under an old
branch name counts as gone too, because its page opens only after a login. The
check reads descriptions only, as `PULLS_QUERY` in
[release_links.py](../../tools/release_links.py) shows, and never reads the text
of a page it opens, as `page_opens` there shows.

A first version searched the Markdown source for addresses. It missed some
that the forge links and refused others that stand in code, because it had to
repeat the rules of the renderer. `Links` in
[release_links.py](../../tools/release_links.py) reads the rendered text instead.

## Verification

The tests of [the verdicts](../../tests/test_release_links.py) and of
[the reads](../../tests/test_release_link_reads.py) run the check against a
stand-in forge with good and planted descriptions.
