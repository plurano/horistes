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

- A compare base has to exist in the repository as a tag, a branch or a commit.
  The other end is not looked up, because its tag is made with the release, but
  it has to be there:
  `test_compare_base_has_to_exist`. A base in another repository, written with
  a colon, is printed as `not checked`.
- The public page of the forge has the last word. Before an address counts as
  dead, the tool opens it without a token. When the page answers, the address is
  live: the forge leads an old branch name to the new one, for example, while the
  look-up of a file by the old name finds nothing.
  `test_address_that_opens_for_anyone_is_not_dead` shows it. A login page, a host
  that is neither the one asked nor the one for files, and every failure prove
  nothing, and the finding stays. A picture has to open as a file, not as a page:
  `test_picture_that_opens_has_to_be_a_file`. The page does not save an old
  repository name, a relative step or a path behind `.git`.
- A repository has to exist under the name written, apart from upper and lower
  case: `test_repository_has_to_carry_its_present_name`.
- A `raw` address, and an image in a repository that is none of the pictures
  named in the next rule, have to name a file. On
  github.com the raw address of a folder passes as a link, because its page
  opens, but not as an image: `test_folder_opens_as_a_link_and_not_as_a_picture`. A `blob`
  address shows a picture only with `raw=` in its query; without it the forge
  answers with a page. A link to a file page may also name a folder or, as a
  `tree` page, a branch or tag alone: `test_image_has_to_exist`.
- Badges, attachments, release files and wiki images under the address of a
  repository are no files in it. Only the repository is judged, so an unknown or
  old one is a finding: `test_only_the_repository_of_other_files_is_judged`.
  Attachments under `user-attachments` and wiki images on the host for raw files
  name no repository in the usual place and are not judged:
  `test_text_and_other_hosts_are_no_links`.
- The tag of the release is not made yet. The compare address of the repository
  names it, and a file at that tag is looked up on the default branch:
  `test_file_at_the_tag_of_the_release_is_read_on_the_default_branch`. In notes
  without that compare address such a file counts as gone:
  `test_only_the_own_compare_address_names_the_tag_of_the_release`.
- A branch or tag name may hold up to five parts between slashes, and
  `refs/heads/` or `refs/tags/` may stand before it. A file under a longer name
  counts as gone unless its page opens, as `test_image_has_to_exist` shows. Git
  also finds `heads/main`, `pull/1/head` or the text of a commit, which a file
  page does not serve. In the address of a file page such a name counts only as
  a branch of that name.
  The host for raw files does serve `heads/` and `tags/`:
  `test_reference_is_read_as_the_forge_serves_it`.
- The forge reads repeated slashes before the kind of a page as one, and
  `%72aw` as `raw`. The tool does the same:
  `test_address_is_read_as_the_forge_reads_it`.
- The forge takes `.git` behind a repository only when nothing follows:
  `test_nothing_is_served_behind_dot_git`.
- The first part of a path can be a page of the forge and no owner.
  `FORGE_PAGES` in [release_links.py](../../tools/release_links.py) lists the
  ones that are not judged. A page that the forge adds later passes when it opens
  without a login. Else it counts as an unknown repository until the list names
  it. An address with one part names a
  page or an account and is not judged,
  `test_text_and_other_hosts_are_no_links`, unless it holds a character that no
  account has; then it is printed as `not checked`.
- The forge is known by its host as a browser reads it. A port, `www.`, a
  missing scheme, backslashes, wide letters or characters that a
  browser leaves out of a host change nothing:
  `test_other_spellings_of_the_forge_are_judged`. Renovate writes
  `redirect.github.com` for `github.com`, so that host is the forge as well.
  Behind `https:` with one slash a browser reads a path on the forge, not a host:
  `test_one_slash_behind_the_own_scheme_names_no_host`.
- An address of the forge in a form that the tool does not know is printed as
  `not checked`, so a limit shows in the output of the job:
  `test_address_in_no_known_form_is_printed`. That holds for a compare address
  without a range and for a `tree` or `blob` page with one name behind it.
  Of an address of a commit, pull request, issue, discussion, milestone or
  release, and of a list of these, only the repository is judged:
  `test_address_in_a_known_form_is_not_printed`.
- Signer identities, text that is no link and other hosts are left alone. So is
  a link without a leading slash, such as `docs/x.md`:
  `test_text_and_other_hosts_are_no_links`.
- A finding on a merged pull request fails the job. On an open one it is a
  warning, so the bot can still refresh it: `test_open_pull_only_warns`.
- An answer that cannot be read fails the job for a merged pull request:
  `test_failed_read_is_no_pass`. That holds for a connection that ends without
  an answer, `test_dropped_connection_is_a_named_finding`, and for an answer
  that does not name the tag, `test_answer_that_does_not_name_the_tag_is_no_pass`.
  So does an answer that Python cannot hold, such as a broken redirect address:
  `test_answer_python_cannot_hold_is_a_named_error`.
  The one exception is the page opened without a token: when that fails, the
  finding stays, as above.
  A `null` answer is not taken for a missing tag:
  `test_null_answer_is_no_missing_tag`.
  A pull request list of another shape fails it as well, whatever the state:
  `test_malformed_pull_list_is_a_named_finding`.
- Text in the notes cannot lead a request with the token to another place. A
  name with a colon, with `..` or with an empty or `.` part never gets into the
  path of a tag look-up, `test_name_that_git_refuses_is_never_requested`, so no
  address leads out of the tag folder: `test_coming_tag_cannot_leave_the_tag_folder`. A redirect to
  another host gets no token:
  `test_redirect_to_another_host_gets_no_token`. A page is opened on the forge or
  on its host for files, never on the host as the notes spell it:
  `test_only_a_dead_address_is_opened_on_its_own_host`.

One run makes at most 100 look-ups and starts none after 240 seconds. The two
requests that read the default branch and the list of pull requests come before
them and are not counted. Each
request waits at most 30 seconds for the forge to go on.
`test_lookups_are_bounded` checks the two limits of the run. An opened page is a
look-up as well: `test_opened_page_counts_as_a_look_up`. A look-up that
fails counts too and is not started again:
`test_failed_lookup_counts_and_is_not_repeated`. Inside one look-up an answer that
is cut or is no JSON is read up to `READ_ATTEMPTS` times, as `call` in
[release_labels.py](../../tools/release_labels.py) does for every read. So is one without an HTTP
status, such as a lost connection:
`test_failure_without_a_status_is_not_repeated`.

## Consequences

Some dead addresses still pass. An address in no known form passes with a line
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

[The tests](../../tests/test_release_links.py) run the check against a stand-in
forge with good and planted descriptions.
