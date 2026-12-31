# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Which holds the merge train set itself, read from the events of a pull request.

The rules module that the workflow writes and tools/merge_train.py both import this
file; it imports neither (ADR-0148).
"""

from datetime import UTC, datetime

SECURITY_HOLD_LABEL = "merge-train: security hold"
SESSION_HOLD_LABEL = "merge-train: session hold"
MANAGED_EVENT_PAGE = 50
OLDER_EVENT_PAGE = 100


def label_names(pull):
    """The names of a pull request's labels."""
    return frozenset(label["name"] for label in pull["labels"]["nodes"])


def _own_logins(conf):
    """Casefolded slug and [bot] logins, or empty."""
    raw = conf.get("bot_login") if isinstance(conf, dict) else None
    slug = raw.casefold().removesuffix("[bot]") if isinstance(raw, str) else ""
    if not slug or slug != slug.strip() or "[bot]" in slug:
        return frozenset()
    return frozenset({slug, f"{slug}[bot]"})


def own_target(pull, conf):
    """Whether this is an update on a dependency branch of the repository itself."""
    dep = conf.get("dependency") if isinstance(conf, dict) else None
    if isinstance(dep, str):
        dep = (dep,) if dep else ()
    ok_dep = (
        isinstance(dep, tuple)
        and 1 <= len(dep) <= 100
        and all(isinstance(p, str) and p for p in dep[:100])
    )
    if not ok_dep or not isinstance(pull, dict):
        return False
    # Not the author: an update bot with a personal token opens them as a person.
    head = pull.get("headRefName")
    return isinstance(head, str) and head.startswith(dep) and pull.get("isCrossRepository") is False


def _managed_entry(node, label):
    """(valid, (utc_instant, actor) or None) for a managed node."""
    kind = node.get("__typename") if isinstance(node, dict) else None
    ok_kind = kind in ("LabeledEvent", "ConvertToDraftEvent")
    raw = node.get("createdAt") if ok_kind else None
    try:
        dt = datetime.fromisoformat(raw) if isinstance(raw, str) else None
        # An instant next to the first or last year can leave the range in UTC.
        when = dt.astimezone(UTC) if dt is not None and dt.tzinfo is not None else None
    except (ValueError, OverflowError):
        when = None
    if when is None:
        return False, None
    if kind == "ConvertToDraftEvent":
        return True, (when, node.get("actor")) if label is None else None
    tag = node.get("label")
    if not isinstance(tag, dict) or not isinstance(tag.get("name"), str):
        return False, None
    return True, (when, node.get("actor")) if tag["name"] == label else None


def newest_event(nodes, label):
    """(readable, newest event that set label, or that made a draft when label is None)."""
    if not isinstance(nodes, list) or len(nodes) > OLDER_EVENT_PAGE:
        return False, None
    hits = []
    for idx, node in enumerate(nodes[:OLDER_EVENT_PAGE]):
        ok, hit = _managed_entry(node, label)
        if not ok:
            return False, None
        if hit is not None:
            hits.append((hit[0], idx, node))
    return True, max(hits, key=lambda item: item[:2])[2] if hits else None


def _managed_nodes(pull):
    managed = pull.get("managed") if isinstance(pull, dict) else None
    return managed.get("nodes") if isinstance(managed, dict) else None


def hold_entries(pull):
    """The events a held update is judged by: each hold label it has, and None for its draft."""
    held = sorted(label_names(pull) & {SECURITY_HOLD_LABEL, SESSION_HOLD_LABEL})
    return [*held, None] if held and pull["isDraft"] else held


def older_events_wanted(pull, conf):
    """What a full first page of events leaves open on a held update; None is the draft event.

    A page that is not full holds the whole history, so an absent event was never written.
    """
    nodes = _managed_nodes(pull)
    if not isinstance(nodes, list) or len(nodes) < MANAGED_EVENT_PAGE:
        return []
    if not _own_logins(conf) or not own_target(pull, conf):
        return []
    return [label for label in hold_entries(pull) if newest_event(nodes, label) == (True, None)]


def own_hold(pull, conf, label=None):
    """Train ownership of label, or draft conversion when label is None."""
    logins = _own_logins(conf)
    nodes = _managed_nodes(pull) if logins and own_target(pull, conf) else None
    node = newest_event(nodes, label)[1]
    actor = node.get("actor") if node else None
    return (
        isinstance(actor, dict)
        and actor.get("__typename") == "Bot"
        and isinstance(actor.get("login"), str)
        and actor["login"].casefold() in logins
    )
