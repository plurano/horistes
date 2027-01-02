<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0160: Maintainer replies count on contributor pull requests

- **Status**: Accepted (supersedes in part [ADR-0077](0077-maintainer-answers-count-on-bot-pull-requests.md))
- **Date**: 2026-12-31
- **Authors**: Lusoris

## Context

[ADR-0077](0077-maintainer-answers-count-on-bot-pull-requests.md) lets a
maintainer answer the review-body findings of a bot only on pull requests of
apps. On a pull request of a person, only the words of that person and the
commit messages counted. An outside contributor often does not know the wording
the train looks for. A maintainer who checked the finding and queued the pull
request could not say so either, and `review_body_hold` in
[tools/merge_train.py](../../tools/merge_train.py) had the entry taken out again.

## Decision

- An outside contributor is a person without write or admin right on the
  repository. On their pull requests the train also counts the reply of another
  person who has that right (`_contributor_unanswered`,
  `test_contributor_pull_stays_queued_after_a_maintainer_reply`).
- The right of the author is read first, and only when a reply of another person
  names a review and the head. Then the replying accounts follow as ADR-0077
  describes: the same `collaborator_right` read, the same order and at most five
  of them (`test_contributor_rights_are_read_at_most_six_times`). Replies of a bot or of
  an account without the right do not count
  (`test_contributor_pull_ignores_a_bot_reply`,
  `test_contributor_pull_holds_on_a_reply_without_write_right`).
- One comment or review body must name the bot's review, as
  `pullrequestreview-<id>` or `review <id>`, and all 40 digits of the current head
  commit. The reply counts only while a commit it names is the head
  (`test_contributor_pull_holds_on_a_reply_that_misses_review_or_head`).
- Only the own words of the reply count. Above the line of the first mark
  that ends the reply, a paragraph is read only if each of its lines starts like plain text, a
  plain heading or a plain list item. `_PLAIN_LINE` lists what may start a line,
  so a quotation, a footnote, a table row or a line indented like code takes its
  paragraph out
  (`test_contributor_pull_holds_on_a_reply_that_misses_review_or_head`,
  `test_marks_outside_complete_code_still_end_a_reply`,
  `test_contributor_pull_takes_a_reply_below_a_quotation`). Nothing is read from
  the line of the first HTML tag, code fence or strike mark (`~`) on, because such
  a block can hold several paragraphs of somebody else
  (`test_text_in_a_block_does_not_answer`), and such a line can be the head of a
  table (`test_contributor_pull_holds_on_a_reply_that_misses_review_or_head`).
  Lines above it count (`test_own_words_above_a_block_answer`). A mark in a web
  address between `<` and `>` or in simple code between two single backticks
  does not end the reply
  (`test_marks_that_are_plain_text_do_not_spoil_a_reply`). Where the text around
  it leaves a doubt the mark does end it, because a link can take a backtick into
  its address or title, and a table can end code at a `|`
  (`test_marks_outside_complete_code_still_end_a_reply`). `_mark_start` holds the
  exact conditions.
- The address and the title of an inline link, `[text](address "title")`, belong
  to the own words, so a reply that names the review and the head only there
  counts. The forge shows a title only on hover, so such an answer is easy to
  miss. That is accepted: the person whose right is checked typed it. A link
  definition, `[r]: address "title"`, is not part of the own words
  (`test_link_title_and_address_answer`). The author answers without this rule
  when a reply holds `pullrequestreview-<id>` or `review <id>`: the train reads
  these two forms in the whole text
  (`test_author_answers_in_a_link_definition`).
- `review ID <id>` counts too, because the train writes this form in its notice
  and people copy it (`test_review_id_with_the_head_answers`). It counts for the
  author, for a maintainer and on pull requests of apps, but only in the own words
  of a person that also name the current head. A quotation, a copy of the notice
  or an older head does not answer
  (`test_review_id_holds_outside_a_reply_at_the_head`), and neither do the words
  of a bot (`test_review_id_of_a_bot_does_not_answer`,
  `test_queue_comment_cannot_answer_or_clear_a_formal_review`).
- A reply answers only the reviews it names
  (`test_contributor_pull_holds_on_another_open_finding`).
- A reply never lifts the change request of a person. It stands until that person
  approves or the request is dismissed
  (`test_contributor_pull_holds_on_a_change_request`). Open review threads still
  hold through the merge state, as in ADR-0077: whether an open thread stops a
  merge is a setting of the repository.
- On every pull request whose reviews the train reads, a change request holds
  without a finding of a bot too. That covers the pull request of a person and of
  an app, inside the merge queue
  (`test_a_change_request_takes_every_entry_out`) and outside it. A push does not
  lift it (`test_a_change_request_on_an_older_head_holds_outside_the_queue`). Which
  dependency updates land without a read of their reviews stays as
  [ADR-0093](0093-a-person-commit-ends-the-dependency-exemption.md) decides
  (`test_adr93_dependency_paused_train`).
- It also holds when the author or a commit message answers the finding, in every
  form (`test_reply_of_the_author_keeps_a_change_request`,
  `test_answer_in_a_commit_message_keeps_a_change_request`).
- If the right of a replying account or of the author cannot be read, the pull
  request is held and the reason names the account
  (`test_contributor_pull_holds_when_a_right_is_unread`). An answer without one of
  the forge's four permission values is unread too
  (`test_contributor_pull_holds_on_a_right_of_unknown_form`).
- Right before it lands a pull request the train reads the replies and the rights
  again (`test_contributor_reply_is_read_again_just_before_landing`). The forge
  takes only the head commit as a condition of the merge, so a reply deleted
  between that read and the merge is not seen.
- If the time for reads ends at the right of the author, a finding without a
  fitting reply still holds, and so does one that only accounts beyond the five
  answered (`test_contributor_right_out_of_time_counts_only_the_accounts_it_would_read`).
  Without such a finding the train has not reached the pull
  request in this run, the same as when the time ends at a replying account
  (`test_contributor_right_out_of_time_keeps_the_certain_finding`).
- An author who has write or admin right still answers alone. If another
  person answers there and a finding is still open, a check costs one read, that
  of the author's right (`test_a_writer_answers_findings_on_the_own_pull`).
- On pull requests of apps the forms of ADR-0077 count as before, without a head
  (`test_maintainer_write_answer_lands_bot_pull_request`). The
  form `review ID <id>` with the head is new there
  (`test_review_id_answers_on_the_pull_of_an_app`).

## Consequences

A maintainer can keep the pull request of an outside contributor in the merge
queue with one reply for each finding. The full commit makes the reply longer to
write, but it counts for no commit it does not name
(`test_contributor_pull_holds_on_a_reply_that_misses_review_or_head`). The train
looks for the review and the head and does not judge the meaning of the words
around them. A reply that names a commit before its push therefore counts once
that commit is the head, so a maintainer should name only the commit they
checked (`test_a_reply_can_name_the_next_head_before_its_push`).

The train still does not queue or land pull requests from forks by itself. A
person adds them to the queue. A pull request of the same kind from a branch of
the repository can land
(`test_contributor_pull_from_the_repository_lands_after_a_reply`). The
settle rule of [ADR-0067](0067-the-train-settles-reviews-before-landing.md) is
unchanged. Where it waits for the author, the reply of a maintainer does not
stand in for the author
(`test_contributor_pull_waits_for_its_author_after_a_review_of_the_head`).

Each check of such a pull request with a counted reply costs one more permission
read than on a pull request of an app
(`test_contributor_rights_are_read_at_most_six_times`). Without a fitting reply
there is no read at all.

The tests are in
[tests/test_merge_train.py](../../tests/test_merge_train.py).
