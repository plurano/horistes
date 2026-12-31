<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0148: The train lifts only holds it set

- **Status**: Accepted (amends [ADR-0062](0062-dependency-updates-wait-while-a-security-update-is-open.md), [ADR-0079](0079-dependency-updates-wait-while-a-session-pull-request-lands.md) and [ADR-0155](0155-the-session-hold-asks-whether-the-base-demands-freshness.md))
- **Date**: 2026-12-26
- **Authors**: Lusoris

## Context

[ADR-0062](0062-dependency-updates-wait-while-a-security-update-is-open.md) and
[ADR-0079](0079-dependency-updates-wait-while-a-session-pull-request-lands.md) hold
open dependency updates by converting them to drafts and adding the security
hold label or the session hold label of the train. When no security fix
or qualifying session pull request remained, `security_hold` in
[merge-train.yml](../../.github/workflows/merge-train.yml) and `session_hold` in
[merge_train.py](../../tools/merge_train.py) put every open pull request carrying
the corresponding label into the release list, without checking who applied the
label or who converted the pull request to a draft.

A person applied the session hold label to their own draft session pull
request while review fixes were still pending. On the next sweep, the train
treated that label as a hold to release: it marked the draft ready for review and
removed the label, allowing the pull request to merge before the fixes landed.

## Decision

The train removes a managed label, or makes an update a draft again for that
label, only when the label is its own. The other hold can still draft the
update. The train marks a draft ready only when, beside that, it made the draft
itself. Both checks read the events of the pull request
through one helper, `own_hold` in
[train_holds.py](../../tools/train_holds.py). An error in that helper can
therefore affect both.

The module holds the rules that judge these events;
[merge_train.py](../../tools/merge_train.py) reads the older ones. It is checked out beside
the train, because with them the step that writes the train rules would pass the
limit of fields for one run script
([ADR-0094](0094-the-review-settle-rule-leaves-the-rules-step.md)). The rules of
the step and [merge_train.py](../../tools/merge_train.py) import it; it imports
neither.

- **Label ownership barrier**: The pull query selects a `managed` timeline
  connection of recent `LABELED_EVENT` and `CONVERT_TO_DRAFT_EVENT` items with
  the type and login of the actor, the time and, on label events, the name of
  the label, while keeping the `holds` connection unchanged for the
  session-hold duration bound. A hold label belongs to the train only when the
  head branch starts with a configured dependency prefix, is not from another
  repository, and the newest
  `LabeledEvent` for that label has an actor with `__typename` `"Bot"` and a
  login matching the app's own identity from `bot_identity` (accepting only the
  app slug or `<slug>[bot]`, case-insensitively). Missing, null, malformed or
  absent event data, or an unknown own identity, fails closed as not owned by
  the train without raising. `security_hold` and `session_hold` include only
  train-owned holds in their release lists (including the security-update
  exemption and the session time bound), and `dependency_hold_target` never adds
  or redrafts a pull request for a label someone else set or adds a label to
  a draft unless its own other label and its own conversion to a draft are
  proven (`test_an_open_fix_does_not_take_over_a_draft_a_person_holds`).
  `verdict` still holds a non-draft pull request with either label and reports
  `labelled <name>` unless an earlier reason applies, and
  [ADR-0122](0122-the-train-disarms-an-armed-pull-request-a-hold-label-covers.md)
  continues to disarm auto-merge on them.
- **Draft conversion barrier**: Beside `mark_ready` in `apply_hold_removals`
  ([merge_train.py](../../tools/merge_train.py)), the train marks a draft ready
  only when `own_hold` confirms that the newest `CONVERT_TO_DRAFT_EVENT` on that
  dependency update has the train app as its actor. A pull request
  that has been a draft since it was opened has no such event, and the train does
  not mark it ready. When this barrier refuses, both the draft state and the hold label
  remain, and the summary says that the hold is kept because it is not proven
  that the train made this a draft.

The train sets a hold by the same rule it lifts one: `dependency_hold_target`
uses the check of branch and repository (`own_target`) that `own_hold` uses.
The account that opened the update does not count: an update bot that runs with
a personal token opens its pull requests as a person. The two events prove whose
hold it is (`test_every_hold_the_train_sets_it_also_lifts`).

For a hold label that is not proven to be the train's, the repository summary
says that the hold is kept, without an extra write, also when a refused write
ends the sweep (`test_a_refused_write_elsewhere_keeps_the_notes_on_kept_holds`). This covers
the up to 100 pull requests the train reads of a repository. A sweep that an
invalid lander lease stops plans no holds and records none of them.

The page of open pull requests carries the newest 50 label and draft events of
each. Before looking further back, the train takes pull requests out of the
queue, turns off auto-merge and drafts updates wherever the list already calls
for those steps ([ADR-0138](0138-a-review-section-without-a-thread-holds-the-train.md)).
If older events prove that more updates need a hold, the train applies those
holds next. It tries each hold only once, even if the forge refuses it. The
train then reads reviews before releasing any holds.

Label changes of another tool can push the train's own events off that
page, and the hold would then never be lifted. For a held update whose page is
full and lacks a needed event, `complete_hold_events` reads up to 500 events
back, 100 at a time (`test_a_hold_behind_later_label_changes_is_lifted`). It does
so for at most 20 pull requests of a repository in one sweep.
An event the train cannot read ends the search, and so does a failed read or a
spent sweep budget. The train then treats every hold of that update as not
proven, also the ones the pull query proved: the read may have shown that a
person set a label again. All of its holds stay in this sweep, and the summary
notes the failed read
(`test_a_failed_older_read_drops_the_proof_of_the_pull_query`). The 20 are the first ones in the order the
forge lists the pull requests, so updates that can never be proven may keep later
ones from being read
(`test_older_hold_events_are_read_for_a_bounded_number_of_updates`).

## Alternatives

- **Check only the pull request author or branch prefix**: A person can still put
  a managed hold label on a dependency pull request to pause it, or convert a
  dependency pull request to a draft by hand. Checking only the pull request
  author would still lift a person's hold on a bot pull request and mark a
  person-created draft ready.
- **Reserve a separate hold label for persons**: Callers already configure
  `hold_labels` for manual holds, yet both `merge-train:` labels remain visible
  in the repository label picker and can still be applied by hand. A separate
  label would not stop a misapplied `merge-train:` label from readying a draft.

- **Require a bot as the author as well**: This was the first form. In a
  repository whose update bot runs with a personal token, no update would be
  held any more, and those the train holds would wait for a person. Revisit when
  every update bot runs as an app.

## Consequences

- As far as the events read show it, the train does not remove a security or
  session hold label that a person set, and that label makes it neither draft
  the pull request nor mark it ready; a person lifts a person's label
  (`test_person_hold_label_on_bot_update_stays_across_every_path`).
- An update can carry one label set by a person and one set by the train. The
  train then removes only its own label and leaves the draft. The person who
  later removes the other label also marks the update ready
  (`test_release_of_the_train_label_leaves_the_label_of_a_person_and_the_draft`).
- Queued runs on a held dependency draft are still cancelled, whoever set the
  label. That changes neither the label nor the draft.
  The train reads the status and the attempt of a run again directly before it
  cancels it, and leaves a later attempt alone. The forge cancels by run and not
  by attempt. If the first attempt ends and a person starts it again between
  that read and the cancel, the later attempt is cancelled too. This is the
  window of one request that
  [ADR-0106](0106-the-train-cancels-queued-runs-on-a-held-draft.md) names.
- Removing the label-ownership check alone leaves the draft-conversion check
  beside `mark_ready` blocking readiness whenever the train was not the newest
  actor to convert the pull request to a draft
  (`test_apply_hold_removals_draft_barrier_refuses_without_train_draft_event`).
- A train-held update keeps its hold while the proof is missing: its event is
  older than the 500 read, an entry on a page read for it cannot be read, the
  read failed, or the update was not among the 20 looked up. A sweep that tries
  the release says in its summary that the hold was kept. The next sweep tries
  again; where the proof stays missing, a person lifts the hold
  (`test_a_hold_older_than_the_pages_read_stays`).
- The pull query of [merge-train.yml](../../.github/workflows/merge-train.yml)
  reads the events at the start of the sweep. A label a person sets again
  between that read and the write of the train is not seen in that sweep, unless
  the train reads older events of that update afterwards. The first page of that
  read holds the 100 newest events, and the train judges every hold label and the
  draft again by it, not only the entry it was missing
  (`test_a_hold_a_person_sets_again_is_seen_by_the_older_read`). An entry that is
  not on that page is looked up on the older ones, and an entry not found among
  the 500 is not proven, whatever the pull query showed
  (`test_a_label_a_person_sets_again_is_found_on_any_page_read`). If any page of
  that read fails, the train lifts no hold of that update in that sweep.

## Verification

[test_merge_train.py](../../tests/test_merge_train.py) verifies both barriers and
fail-closed handling:

- `test_person_hold_label_on_session_draft_stays_untouched` covers a person's
  session and security hold labels on a draft session pull request.
- `test_train_own_hold_on_train_drafted_bot_update_is_released` covers releasing
  the train's own session and security holds across the accepted app login forms.
- `test_every_hold_the_train_sets_it_also_lifts` runs a sweep that may hold an
  update and one that may lift the hold, for each kind of author.
- `test_a_hold_on_an_update_a_person_opened_stays_when_it_is_not_the_trains`
  covers a person's label, a person's draft and a fork branch with the same
  prefix.
- `test_person_hold_label_on_bot_update_stays_across_every_path` covers a
  person's label on a dependency update when no session or fix waits, past
  the session bound, on a security update, and without redrafting a ready pull
  request.
- `test_train_hold_with_non_train_or_missing_draft_event_keeps_draft_and_label`
  and `test_apply_hold_removals_draft_barrier_refuses_without_train_draft_event`
  cover the second barrier in full sweeps and directly on `apply_hold_removals`.
- `test_unreadable_hold_events_keep_hold_without_exception` and
  `test_own_hold_rejects_unknown_identity_and_ineligible_pull_shapes` cover
  missing, null, malformed and absent timeline events and ineligible pull shapes.
- `test_a_failed_read_is_noted_when_only_the_draft_event_is_missing` and
  `test_a_refused_write_elsewhere_keeps_the_notes_on_kept_holds` cover the notes
  on a failed read and on kept holds.
- `test_no_older_event_is_read_for_a_pull_request_the_train_cannot_hold` covers
  the choice of the updates that are looked up.
- `test_armed_update_is_held_once_before_older_events` and
  `test_refused_hold_is_not_retried_after_older_events` check when the train
  sends each hold and how often it tries a refused write.
- `test_older_events_prove_a_ready_update_needs_a_redraft` and
  `test_buried_hold_is_released_after_reviews` check when the train acts on
  proof it finds in older events.
- `test_dry_run_reads_older_hold_events_without_writing` checks that the train
  still looks up ownership when switched off.
- `test_newest_hold_label_event_decides_ownership` covers label events of a
  person and of the train that follow each other, in both orders.
- `test_older_hold_events_are_read_for_a_bounded_number_of_updates` covers the
  limit of 20 updates in one sweep.
- `test_a_hold_behind_later_label_changes_is_lifted` and
  `test_a_persons_hold_behind_later_label_changes_stays` cover the read of older
  events and its page limits; `test_a_hold_older_than_the_pages_read_stays`,
  `test_an_unreadable_older_event_keeps_the_hold` and
  `test_a_malformed_older_page_keeps_the_hold` cover its refusals.
- `test_hold_query_selects_managed_timeline_events_with_actor` checks the
  `managed` selection in `QUERY` and `STATUS_QUERY`.
