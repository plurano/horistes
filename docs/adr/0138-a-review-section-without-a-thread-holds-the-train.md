<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0138: A review section without a thread holds the train

- **Status**: Accepted (amends [ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md), [ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md) and [ADR-0137](0137-queued-runs-without-jobs-leave-the-release-count.md))
- **Date**: 2026-12-24
- Amended by [ADR-0144](0144-a-hold-label-takes-an-entry-out-of-the-queue.md): a hold label also takes an entry out of the queue.
- **Authors**: Lusoris

## Context

[ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md) holds a pull
request while a bot's review body has an unanswered finding. For CodeRabbit it
reads the counts of the older body layout, and takes a body with a
`Review info` block as clean.

In the newer layout every body ends with that block. Findings without a review
thread are in sections and groups that the rule did not know. A replay of 280
CodeRabbit review bodies of this repository, read on 2026-12-25, shows 50 that
the earlier rule calls clean and the decision below holds. 35 of the 50 have an
`Architecture Findings` section, and pull request 312 landed with such a finding
unanswered. The other 15 have for example a group titled `Minor comments` or
labelled `Additional comments`.

## Decision

The [train](../../tools/merge_train.py) reads the headings of a CodeRabbit body
and the label and title of each group. It knows which of them are harmless:

- The headings `Review comments`, `Actionable comments` and `Inline Comments`
  announce findings that have their own threads. The forge already blocks the
  merge while a thread is open, where its rules require resolved threads.
- The group labels `Critical`, `Major`, `Minor`, `Trivial` and `Failed` are
  severities of such findings, or failed pre-merge checks. An empty label
  belongs to a decorative image.
- The group titles in `_CODERABBIT_GROUPS`, such as `Review info`, `Commits` and
  `Prompt to fix all issues`, describe the review itself. A group can also have
  only a count.

Any other heading, label or title is a finding, so the pull request waits until
an answer names the review. This includes `Architecture Findings`,
`Outside the diff`, `Outside diff`, `Nitpick`, `Additional comments` and
`Minor comments`.

Text inside a closed code fence does not count, because CodeRabbit repeats its
findings there as a prompt. That is also so for a count, a caution mark and a
mark of a clean review, so an example can neither hold nor clear a body. A
fence that never closes makes the body a finding.
The rule reads the body with its HTML comments. All 2,094 comments in the 280
bodies have one line, and none has a heading, a `<summary>` or a fence. A body
that has only comments is read by the same rule. It is clean when they hide
nothing.

The checks of [ADR-0070](0070-the-train-holds-on-unanswered-review-bodies.md)
stay in place, and so does its way to answer a review.

One run read the reviews of at most `REVIEW_READS` (10) pull requests in a
repository. More held pull requests would now use up these reads in every run, and
a later one would never be read. So when more than ten wait, only the first
`REVIEW_FIRST` (5) go in serving order, security updates and the oldest first.
Every other pull request that waits in the merge queue or has auto-merge on is
read as well. Unread, it stays so, and the forge can merge it before the train
finds a reason to hold it. The exemption of dependency updates in
[ADR-0093](0093-a-person-commit-ends-the-dependency-exemption.md) does not change.
The rest of the ten reads, and at least one, go to those that the forge cannot
merge by itself. The number and the attempt of the workflow run pick among them, a
new draw each time.

The first one drawn is read before the other queued and armed pull requests.
Behind them it could stay unread in every run, when they use up the time below.
The other drawn ones follow at the end.

A hold must reach the forge soon, because the forge can merge a queued or armed
pull request at any time. So the train writes first what the list of pull requests
already shows. It turns auto-merge off where a label, an incomplete list of
labels, a required status that is missing or not successful, or failed code
scanning holds the pull request, and where the train itself must check a
dependency release. It takes an entry out of the queue only for a required status
that is missing or not successful, or for a dependency release that is too young
or whose age it cannot read. For another reason on the list, such as a hold label,
the entry stays in the queue; this record does not change that. The train also
makes a draft of each update that waits for a security update or a session. Only
then it reads reviews, which can take minutes. An update that this run made a
draft needs no read. With an invalid lander lease the train makes no draft and
releases none, as [ADR-0065](0065-the-train-yields-to-a-lander-lease.md) says. A
hold from a review takes the pull request out of the queue and turns auto-merge
off before the next review is read. A held update is released only after all reads.

The train checks what the forge answers when it makes a draft, turns auto-merge
off, takes an entry out of the queue or marks a held update ready again. An answer
that does not report that new state counts as a refusal, and so does an answer to
one of these four writes that is not usable JSON.

When the forge refuses one of the writes that hold a pull request, the train still
tries the others. A refused label also skips the draft that goes with it. An update
whose draft is refused in this way is read like any other. After a first refusal,
the writes for what the list shows stop when the time given below is over, and so
do the drafts. Each of these two steps has that time for itself. After such a
refusal the train releases no draft.

The releases come after all holds, one after the other, and the first refusal ends
them. A draft that was released before it stays released. The drafts after it keep
their hold.

After a refusal in either step, the run in this repository still cancels the runs
on held drafts that have not started, as
[ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md) says, because
that step ends no hold and moves no branch. This includes a draft whose hold would
have ended in this run, because it stays held. After it the run ends with the first
refusal. It updates no branch and lands nothing. The summary then names the refusal
and also shows the table of this repository, with what was noted for each pull
request until the run ended. A note there names a write only when the forge
confirmed it: a hold whose draft was refused does not read as held, and a pull
request whose branch the forge did not move does not read as updated. What the
forge confirmed before that, such as a label, an arm or a disarm, stays in the note.
No later step takes it out again, in a run without a refusal either: the train
records a confirmed write apart from its verdict on the pull request, and a new
verdict replaces only the verdict before it. The runs that it cancelled on a
held draft before a refusal are counted there too. Two label writes stand elsewhere:
the refusal names a refresh label whose removal was not confirmed, and the request
that the update bot builds its branch again is the verdict itself. In the row of the
account, a repository whose run ended without a refusal counts as updated when a
write to a pull request was confirmed. Three writes do not count there: a landing,
which has a column of its own, a cancelled run, and the request to the update bot. A
pull request that was only due to land shows that no landing was confirmed.

An answer in another shape than the train expects, such as a list instead of an
object, counts as a refusal as well. It used to end the whole sweep, and the report of
every write before it was lost. Now it ends the run of that repository, the report
stays, and the next repository is served. The refusal names the last function, file and
line outside the Python library, because an error in the train itself ends in the same
place. An answer that is not valid JSON is refused where the request is read, and the
refusal names the request. A token revocation whose answer is unreadable stays a
warning. An issue that the run closed before a refusal is still listed.

The list can shift while the train reads it, so it can show a pull request on two
pages, in two states. The train then uses only the row that it read last, because
an older row can say that auto-merge is off, or that the pull request is a draft,
when that is no longer true. For the word that another pull request replaces it,
both rows count, as
[ADR-0126](0126-an-unread-repository-leaves-the-sweep-green.md) says.

These reads end for one repository after `REVIEW_READ_SECONDS` (300), or with the
sweep when that is earlier. The cancels of waiting runs on held drafts come after
them. When the repository has held drafts of the train, or open pull requests that
the list did not show, and the installation has the right to cancel runs, the reads
therefore end at the latest `CANCEL_RESERVE_SECONDS` (300) before the sweep does.
When less than twice that time is left, the reads get half of it and the cancels
the other half. A fixed reserve would start no read at all in the last five
minutes. A repository that is only reached that late would then never read the
security fix that its held drafts wait for.

When no cancels can come, nothing waits for that time, and the reads can use it. The
writes of known holds keep no reserve: a hold on a landing matters more than a
waiting run. The end of the reads also applies to an answer that is still
arriving, and to the lookups of rights. Every wait for a part of an answer, from
the status line and the headers to the last piece of the body, is at most as long
as the time that is left. Only the start of a request, before the answer, can
take longer. The name lookup has no limit here, and connecting to each address of
the host, the TLS handshake and sending the request each get the time that was
left at the start. A pull request whose read was cut, or failed with too little
time left for a repeat, counts as not reached. Only the failures that the train
repeats count here: a gateway error, a dropped connection, a timeout and a cut
body. Every other refusal is a hold at any time, such as HTTP 403, an error in a
complete GraphQL answer, or a complete answer that is not usable JSON. A complete
answer is also a hold when any value in it is missing, is not of the kind that
the query asks for, or is null where a rule needs a value. The check walks the
query itself, so it covers every field the query names. The rules skip what they
do not know, so such a value could otherwise hide a finding. For an HTTP error
the status line is enough, also when the time ends in the headers or the text
after it. When the time ends in the lookup of a right, a finding that no open
lookup could clear still holds the pull request. What was not reached is held for
this run and stays queued or armed, as in a repository that the sweep did not
reach. The one read just before a landing is separate and has no such limit.

## Consequences

- More pull requests wait for an answer. Of the 280 bodies above, the new rule
  holds 114: the 50, and the 64 that the old rule held.
- A section or group that CodeRabbit adds later holds pull requests until
  someone adds it to the list. That costs an answer, not a missed finding.
- With more than ten waiting pull requests, the sixth and later ones in serving
  order can stay unread for some runs. None of them has to wait for an older one
  to be answered. There is no fixed longest wait: a counter that moves with each
  run would skip the same ones again where runs are cancelled in a steady rhythm.
- No pull request loses auto-merge or its place in the queue because it was not
  read. A run with many of them reads more than ten, up to the `PULL_LIMIT` pull
  requests it lists, while the time lasts. A forge that answers slowly can delay
  the hold of one that was not reached until a later run. Its required checks and
  thread rules still apply.
- The limit of one repository does not keep time for the next one. When several
  repositories use up their share, the sweep can end before the last ones, and
  their holds wait for a later run. The summary names each repository that was not
  reached.
- A repository that has held drafts and that a run reaches only in the last minutes
  of the sweep reads reviews for at most half of the time that is left. A pull
  request that the reads did not reach, or whose read was cut off, is held until a
  later run. The summary says that the time to read reviews was over.
- The reads of queued runs in
  [ADR-0137](0137-queued-runs-without-jobs-leave-the-release-count.md) use the same
  request, so they now end at their deadline too. The description there of a slow
  part that overruns it no longer applies.
- When the forge refuses to turn auto-merge off or to take an entry out of the
  queue, the train still tries the other holds the list shows, then makes the
  drafts and then reads the reviews. Each of the three parts has the time above
  for itself. After the cancels on held drafts the pass over that repository ends
  and is reported as refused, as after every refused write: a train that cannot
  take back a permission to merge should not move the default branch.
- The rule reads Markdown headings that start with `#`, and closed `<summary>`
  elements, also with attributes or in capitals. What can hide a section holds
  the pull request: a comment of several lines, a `<summary>` tag without its
  partner, a comment or a code fence in a `<summary>`, and a tag in or of a
  `<summary>` with `<` or `>` in an attribute. Before the title of a `<summary>`
  only tags, blanks, emoji and other signs outside ASCII are allowed. An ASCII
  sign can open a comment, code or a link that hides the end of the `<summary>`.
- Lines of three backticks or tildes count as a fence everywhere, also in raw
  HTML, where Markdown would show the text between them. A fence that opens
  behind a list or quote mark is not seen, and neither is a code block that is
  only indented.
- The rule does not see a section that is named only in bold, in a quote or in
  an HTML heading.
- Failed pre-merge checks do not hold a pull request through the review body.

## Alternatives

- A list of the sections with findings would miss the next new section in the
  same way.
- A higher limit of reads would only move the point at which held pull requests
  use all of them. Not counting held ones would leave the reads of a run without
  a limit.
- Holding on every CodeRabbit body would also ask for an answer to reviews
  whose findings all have threads.

## Verification

[The merge train tests](../../tests/test_merge_train.py) check both directions:

- `test_coderabbit_section_without_thread_is_a_finding` checks each section,
  label and title above, unknown ones, tag forms, code fences and Windows line
  endings.
- `test_planted_coderabbit_architecture_body_held_until_answered` checks that
  the pull request stays open until the author's answer names the review.
- `test_held_pull_requests_do_not_keep_a_later_one_unread` holds every pull
  request and checks that each one is read in some run, ten in each.
- `test_no_clean_pull_request_loses_auto_merge_unread` checks that a run with
  more than ten armed pull requests reads each and turns none off.
- `test_a_known_hold_leaves_auto_merge_before_any_review_is_read` and
  `test_a_review_hold_takes_auto_merge_off_before_the_next_read` check the order
  of the writes and the reads.
- `test_updates_are_drafts_before_any_review_is_read` checks that in a whole run,
  and `test_an_update_drafted_in_this_run_is_not_read` that a refused draft is
  still read.
- `test_the_row_read_last_decides_what_a_review_hold_writes`,
  `test_an_update_that_left_draft_between_two_pages_is_drafted_again`,
  `test_a_supersession_in_either_row_ends_the_session_hold` and
  `test_a_supersession_in_either_row_keeps_the_replaced_one_open` check a pull
  request on two pages.
- `test_a_draft_the_forge_does_not_confirm_is_read_and_refused` and
  `test_an_update_the_list_calls_a_draft_is_still_read` check that only a draft
  the forge confirmed in this run spares the read.
- `test_every_queued_pull_request_is_read_like_an_armed_one`,
  `test_a_review_hold_takes_a_queued_one_out_before_the_next_read` and
  `test_a_review_hold_on_a_queued_and_armed_one_ends_both` check queued ones.
- `test_bad_lease_description_with_security_hold_writes_nothing` checks that an
  invalid lease stops the drafts.
- `test_a_dry_run_leaves_a_held_entry_in_the_queue` and
  `test_a_dry_run_drafts_no_held_update` check that a dry run writes nothing.
- `test_armed_pull_requests_do_not_keep_the_others_unread` ends the time after
  six reads in every run and checks that each other one still gets its turn.
- `test_a_finding_without_an_open_answer_holds_when_the_time_ends` and
  `test_a_refusal_with_a_late_text_is_still_a_hold` check what is certain although
  the time ended.
- `test_a_coderabbit_body_of_comments_is_read_like_any_other` checks bodies that
  show nothing.
- `test_reads_end_with_their_time_and_the_unread_stay_held_and_armed` and
  `test_review_reads_of_one_repository_end_with_their_share_or_the_sweep` check
  the time limit. `test_a_reserve_ends_the_review_reads_before_the_sweep`,
  `test_review_reads_leave_time_for_the_cancels_only_when_some_can_come` and
  `test_a_draft_made_in_this_run_keeps_time_for_its_cancels` check the time that
  is kept for the cancels. `test_a_held_draft_does_not_keep_its_security_fix_unread`
  checks that the reads have time in the last minutes too.
- `test_a_refused_disarm_does_not_keep_the_other_holds_from_the_forge` and
  `test_a_refused_known_hold_does_not_stop_the_review_reads` check that the holds
  after a refusal are still tried, and
  `test_a_refused_review_hold_still_cancels_the_runs_of_held_drafts` that the
  cancel step still runs. `test_a_refused_release_still_cancels_the_runs_of_held_drafts`
  checks the same for the releases, and
  `test_a_refusal_in_the_cancel_step_does_not_hide_the_first` that the first refusal
  stays in the report. `test_a_hold_set_before_a_refusal_stays_in_the_report` checks
  the table after a refusal, `test_a_refused_update_is_not_reported_as_done`,
  `test_no_new_commits_is_no_error`,
  `test_a_refused_label_or_draft_leaves_the_confirmed_half_in_the_table`,
  `test_a_refused_label_removal_does_not_read_as_a_release` and
  `test_a_refused_landing_does_not_read_as_a_landing` that it claims no refused
  write, `test_a_refused_re_arm_reads_as_disarmed`,
  `test_a_hold_note_keeps_a_confirmed_disarm`,
  `test_the_write_before_an_update_stays_in_the_report`,
  `test_two_confirmed_writes_are_both_in_the_report` and
  `test_no_later_note_takes_a_confirmed_write_out` that it keeps a confirmed one, and
  `test_a_repository_that_was_not_listed_has_no_report_of_a_refusal` that a refused
  list gives none. The tests named `still_drafts`,
  `releases_no_held`, `other_drafts` and `drafts_after` check how such a run ends.
- `test_a_write_the_forge_does_not_confirm_is_refused`,
  `test_an_unreadable_answer_to_a_write_is_a_refusal` and
  `test_a_write_the_forge_confirms_changes_the_listed_state` check the answers to
  the writes, and
  `test_a_disarm_the_forge_does_not_confirm_fails_the_run_and_lands_nothing` how a
  run with such an answer ends.
- `test_a_value_of_another_kind_inside_the_answer_is_a_hold` puts wrong values into
  the answer, and `test_every_value_the_query_asks_for_is_checked` one into each
  field of the query.
- `test_a_clean_mark_in_an_example_does_not_clear_a_review` checks each mark
  inside and outside a fence and a comment.
