# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Review settling, bot dependency exemption, and incomplete-review evidence.

Started as an extract of the fleet planning gate reader; now diverges by ADR-0092.
This file holds the train's review-settle rules and canonical evidence reader.
Callers pass a GraphQL pullRequest node or its data/repository envelope.
"""

import re
from datetime import UTC, datetime
from typing import NamedTuple

MAX_COMMENTS = 100
MAX_COMMITS = 100
MAX_REVIEWS = 100
MAX_LINES = 2000
# GitHub comments nominally allow 65536 characters; enforce that ceiling locally
# for whole-body notice detection as well as bodies proving summary coverage.
MAX_SUMMARY_CHARS = 65536
# A markdown row needs only name, status, and explanation; bound hostile wide tables.
MAX_CELLS = 32
MAX_SNIPPET = 160
COMPLETED_STATES = frozenset({"COMMENTED", "APPROVED", "CHANGES_REQUESTED"})
# Existing review-state fixtures and train body classifiers name these reviewers.
REVIEWER_BOTS = frozenset({"coderabbitai", "copilot", "sourcery-ai", "codacy-production"})
LINE_END_RE = re.compile(r"\r\n|\r|\n")
# Measured fence lines in cr234, pr216-review-6051970050, pr257-review-6050460861,
# and pr264-review-6049769524. The cr1976 and pr3507 fixtures have no fence lines.
FENCE_OPENERS = ("```", "```mermaid")
FENCE_CLOSER = "```"
# Layouts from tests/fixtures/review-state: cr1976, cr234, and the pr216, pr257, pr264 reviews.
CR_GENERATED = "<!-- coderabbit-ai-generated:v1 -->"
SUMMARY_START = "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->"
LIMITED_START = "<!-- This is an auto-generated comment: rate limited by coderabbit.ai -->"
LIMITED_END = "<!-- end of auto-generated comment: rate limited by coderabbit.ai -->"
PAUSED_START = "<!-- This is an auto-generated comment: review paused by coderabbit.ai -->"
GENERATED_KIND_RE = re.compile(r"<!-- This is an auto-generated", re.IGNORECASE)
SUMMARY_KINDS = (
    SUMMARY_START,
    PAUSED_START,
    LIMITED_START,
    "<!-- This is an auto-generated comment: fix attribution related PRs by coderabbit.ai -->",
    "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->",
    "<!-- This is an auto-generated comment: all tool run failures by coderabbit.ai -->",
    "<!-- This is an auto-generated comment by CodeRabbit for review status -->",
)
PRE_TAG_RE = re.compile(r"<pre(?=[\s/>]|$)|</pre\s*>", re.IGNORECASE)
HTML_COMMENT_RE = re.compile(r"<!--.*?--!?>", re.DOTALL)
COUNT_WORDS = "actionable comments posted"
COUNT_LINE_RE = re.compile(r"\*\*Actionable comments posted: ([0-9]{1,9})\*\*")
STATUS_START = "<!-- recent_review_status_start -->"
STATUS_END = "<!-- recent_review_status_end -->"
NO_ACTION_SENTENCE = "No actionable comments were generated in the recent review."
NO_ACTION_WORDS = "no actionable comments were generated"
RANGE_WORDS = "reviewing files that changed from the base of the pr"
RANGE_LINE_RE = re.compile(
    r"Reviewing files that changed from the base of the PR and between "
    r"([0-9a-f]{40}) and ([0-9a-f]{40})\."
)
COMMITS_SUMMARY_RE = re.compile(
    r"<summary>(<strong>)?<picture>.*</picture> Commits(?(1)</strong>)</summary>"
)

COPILOT_QUOTA = (
    "Copilot was unable to review this pull request because the user "
    "who requested the review has insufficient remaining quota"
)
COPILOT_RETRY = "Try requesting a review at a lower effort level."
COPILOT_QUOTA_EXPLANATIONS = (
    COPILOT_RETRY,
    (
        "An organization owner can choose the repository organization as the billing source "
        "for reviews requested by members with a paid Copilot license. "
        "[Learn about Copilot code review billing]"
        "(https://docs.github.com/en/copilot/concepts/agents/code-review#code-review-usage)."
    ),
)

PRE_MERGE_MARKER = re.compile(r"pre[-_ ]merge[-_ ]checks", re.I)
STATUS_CELL_RE = re.compile(
    r"pre-merge-checks-(passed|warning|failed)\.svg|!\[(passed|warning|failed)\]",
    re.I,
)
LIMIT_NOTICE_RE = re.compile(
    # Notice lines only: walkthrough prose and table cells can discuss limits.
    r"(?im)^[ \t]*(?:>[ \t]*)?(?:#{1,6}[ \t]+(?:[^\w\s][ \t]*){0,4})?(?:\*\*)?"
    r"(?:(?:rate[- ]limit|review[- ]limit)[ \t]+(?:was[ \t]+)?(?:reached|exceeded|hit)"
    r"(?:[ \t]+for[ \t]+(?:this[ \t]+(?:repository|organization)"
    r"|commit[ \t]+[0-9a-f]{7,40}))?"
    r"|Sorry @(?P<budget>[^\s,]+, you've used your own review budget[^\r\n]*)"
    r"|(?P<paused>reviews[ \t]+paused)"
    r"|(?P<allowance>(?:Included review availability:[^\r\n]*;[ \t]*)?"
    r"0[ \t]+remain[ \t]+after[ \t]+this[ \t]+review)"
    rf"|(?P<quota>{re.escape(COPILOT_QUOTA)}))"
    r"(?:\*\*)?(?:[.!:](?:[ \t]|\r?$)|[ \t]*\r?$)"
)
REVIEW_IN_PROGRESS = re.compile(
    r"(?im)^[ \t]*(?:>[ \t]*)*(?:#{1,6}[ \t]+)?(?:\*\*)?reviews? in progress\b"
    r"|<!-- This is an auto-generated comment: review in progress by coderabbit\.ai -->"
)
PAUSED_END = "<!-- end of auto-generated comment: review paused by coderabbit.ai -->"
PAUSED_HEADING_RE = re.compile(
    r"^[ \t]*(?P<quote>>[ \t]*)?#{1,6}[ \t]+(?:\*\*)?reviews[ \t]+paused(?:\*\*)?[.!:]?[ \t]*$",
    re.IGNORECASE,
)
LAST_REVIEWED_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)?(?:-[ \t]+)?Last reviewed commit:[ \t]*(.*?)[ \t]*$",
    re.IGNORECASE,
)
MAX_HEAD_CHECK_SUITES = 5
MAX_HEAD_CHECK_RUNS = 5
CODERABBIT_APP_ID = 347564
CODERABBIT_SLUG = "coderabbitai"
CODERABBIT_RUN = "CodeRabbit"
CODERABBIT_SUCCESS_LINE = "Result: Success - Review completed"
SOURCERY_APP_ID = 48477
SOURCERY_SLUG = "sourcery-ai"
SOURCERY_RUN = "Sourcery review"


def _pr_node(pr: dict) -> dict:
    """Unwrap GraphQL data/repository/pullRequest envelope when present."""
    node = pr if isinstance(pr, dict) else {}
    for key in ("data", "repository", "pullRequest"):
        inner = node.get(key) if isinstance(node, dict) else None
        if isinstance(inner, dict):
            node = inner
    return node if isinstance(node, dict) else {}


def _login(node: dict) -> str:
    """Extract author login from a comment, review, or pullRequest dict."""
    if not isinstance(node, dict):
        return ""
    author = node.get("author")
    if isinstance(author, dict):
        return str(author.get("login") or "").strip()
    return str(author or "").strip()


def _nodes(conn, bound: int) -> list[dict]:
    """Bounded list of dict nodes from a GraphQL connection or list."""
    if isinstance(conn, dict):
        raw = conn.get("nodes") or []
    elif isinstance(conn, list):
        raw = conn
    else:
        raw = []
    return [x for x in raw[:bound] if isinstance(x, dict)] if isinstance(raw, list) else []


def _instant(value) -> datetime | None:
    """Parse an aware ISO timestamp as a UTC instant; malformed or naive is unknown."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _body_at(comment: dict) -> datetime | None:
    """Latest body edit; a supplied malformed timestamp cannot prove freshness."""
    original = comment.get("submittedAt") or comment.get("createdAt")
    created = _instant(original)
    if "updatedAt" not in comment:
        return created
    updated = _instant(comment["updatedAt"])
    return max(created, updated) if created is not None and updated is not None else None


def _last_commit_at(pr: dict) -> datetime | None:
    """Newest commit instant; an absent or unknown commit time makes the result unknown."""
    times = []
    for node in _nodes(pr.get("commits"), MAX_COMMITS)[:MAX_COMMITS]:
        commit = node.get("commit") if isinstance(node.get("commit"), dict) else node
        instant = _instant(commit.get("committedDate"))
        if instant is None:
            return None
        times.append(instant)
    return max(times) if times else None


def _notice_lines(body: str) -> list[str]:
    """Split at every str.splitlines() boundary so no separator hides a notice.

    These boundaries include all GFM line endings. Evidence readers use _lines.
    """
    return body.splitlines()


def _limit_notices(body: str) -> list[re.Match]:
    """Find limit notices at every line start; every whole-body reader uses this one."""
    return list(LIMIT_NOTICE_RE.finditer("\n".join(_notice_lines(body))))


def _lines(body: str) -> list[str]:
    """Split only at GFM line endings and retain an overflow item above the bound."""
    if not body:
        return []
    lines = LINE_END_RE.split(body, maxsplit=MAX_LINES)
    if lines[-1] == "":
        lines.pop()
    return lines


def pre_merge_rows(body: str) -> list[tuple[str, str, str]]:
    """[(check_name, status, explanation)] from a Pre-merge checks markdown table."""
    text = str(body or "")
    if not PRE_MERGE_MARKER.search(text):
        return []
    rows = []
    for raw in _lines(text)[:MAX_LINES]:
        line = raw.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")[:MAX_CELLS]]
        if len(cells) < 2 or not cells[0]:
            continue
        hit = STATUS_CELL_RE.search(cells[1])
        if not hit:
            continue
        status = (hit.group(1) or hit.group(2) or "").lower()
        explanation = " ".join((cells[2] if len(cells) >= 3 else "").split())[:MAX_SNIPPET]
        rows.append((cells[0], status, explanation))
    return rows


def _answerers(pr: dict, me: str) -> set[str]:
    """Author plus caller on another author's PR; own PRs retain one identity."""
    author = _login(pr).lower().removesuffix("[bot]")
    caller = str(me or "").strip().lower()
    return {login for login in (author, caller)[:2] if login}


def _all_comments(pr: dict) -> list[dict]:
    """Comments and all reviews, retaining state, commit, and body edit times."""
    return (_nodes(pr.get("comments"), MAX_COMMENTS) + _nodes(pr.get("reviews"), MAX_REVIEWS))[
        : MAX_COMMENTS + MAX_REVIEWS
    ]


def _marker_block(lines: list[str], notice_idx: int, markers: list) -> list[str]:
    """Only paired, alternating markers establish a pause block."""
    if len(markers) % 2 or any(
        marker != (PAUSED_START if idx % 2 == 0 else PAUSED_END).casefold()
        for idx, (_line_idx, marker) in enumerate(markers[:MAX_LINES])
    ):
        return []
    for idx in range(0, min(len(markers), MAX_LINES), 2):
        start, end = markers[idx][0], markers[idx + 1][0]
        if start < notice_idx < end:
            return lines[start + 1 : end][:MAX_LINES]
    return []


def _paused_block(lines: list[str], notice_idx: int) -> list[str]:
    """Bound a pause by paired markers, or by its heading's section and quote."""
    markers = [
        (idx, line.strip().casefold())
        for idx, line in enumerate(lines[:MAX_LINES])
        if line.strip().casefold() in (PAUSED_START.casefold(), PAUSED_END.casefold())
    ]
    if markers:
        return _marker_block(lines, notice_idx, markers)
    heading = PAUSED_HEADING_RE.fullmatch(lines[notice_idx])
    if not heading:
        return []
    end = min(len(lines), MAX_LINES)
    for idx in range(notice_idx + 1, end):
        line = lines[idx].lstrip(" \t")
        if heading.group("quote") and not line.startswith(">"):
            end = idx
            break
        content = line.removeprefix(">").lstrip(" \t")
        if re.match(r"#{1,6}[ \t]+|<!--", content):
            end = idx
            break
    return lines[notice_idx + 1 : end][:MAX_LINES]


def _pause_allowance_notices(body: str) -> tuple[list, bool, bool]:
    """Limit notices in body and whether the body is mixed pause plus allowance only."""
    lines = _notice_lines(body)
    if len(lines) > MAX_LINES:
        return [], False, False
    notices = [
        (idx, match)
        for idx, line in enumerate(lines[:MAX_LINES])
        if (match := LIMIT_NOTICE_RE.search(line))
    ]
    if not notices:
        return notices, False, False
    foreign = any(
        not match.group("paused") and not match.group("allowance")
        for _idx, match in notices[:MAX_LINES]
    )
    has_paused = any(match.group("paused") for _idx, match in notices[:MAX_LINES])
    has_allowance = any(match.group("allowance") for _idx, match in notices[:MAX_LINES])
    mixed = has_paused and has_allowance and not foreign
    return notices, mixed, foreign


def _is_full_head(head: str) -> bool:
    """A full lower-case 40-hex commit id; anything else is no head."""
    return isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head) is not None


def _paused_head_reviewed(body: str, head: str) -> bool:
    """Exempt only pause notices with unambiguous, block-local evidence for the full head."""
    if not _is_full_head(head):
        return False
    lines = _lines(body)
    if _notice_lines(body) != lines:
        return False
    notices, mixed, foreign = _pause_allowance_notices(body)
    if not notices or foreign:
        return False
    pause_notices = [(idx, match) for idx, match in notices[:MAX_LINES] if match.group("paused")]
    if not pause_notices:
        return False
    reviewed = {
        match.group(1).lower()
        for line in lines[:MAX_LINES]
        if (match := LAST_REVIEWED_RE.fullmatch(line))
    }
    if reviewed != {head}:
        return False
    pause_ok = all(
        any(LAST_REVIEWED_RE.fullmatch(line) for line in _paused_block(lines, idx)[:MAX_LINES])
        for idx, _match in pause_notices[:MAX_LINES]
    )
    if mixed:
        return pause_ok and _allowance_head_reviewed(body, head) and _zero_action_evidence(body)
    return pause_ok


class SummaryShape(NamedTuple):
    zero: bool
    range_end: str
    unmatched: tuple[str, ...]


def _fence_mask(lines: list[str]) -> tuple[tuple[bool, ...], str]:
    """Allow-list the measured CodeRabbit fence lines. Any other fence shape fails closed."""
    mask = []
    opened_at = None
    for i, line in enumerate(lines[:MAX_LINES], start=1):
        if opened_at is None and line in FENCE_OPENERS:
            opened_at = i
            mask.append(True)
            continue
        if opened_at is not None and line == FENCE_CLOSER:
            opened_at = None
            mask.append(True)
            continue
        if "```" in line or "~~~" in line:
            return (), f"fence line {i}"
        mask.append(opened_at is not None)
    if opened_at is not None:
        return (), f"unclosed fence from line {opened_at}"
    return tuple(mask), ""


def _summary_start(lines: list[str]) -> bool:
    """Accept only the first three lines of a summary or a counted review."""
    return (
        len(lines) >= 3
        and lines[:2] == [CR_GENERATED, ""]
        and (lines[2] == SUMMARY_START or COUNT_LINE_RE.fullmatch(lines[2]) is not None)
    )


def _summary_kinds(body: str) -> bool:
    """Find every generated marker regardless of case and require its exact spelling."""
    markers = list(GENERATED_KIND_RE.finditer(body))
    return all(body.startswith(SUMMARY_KINDS, m.start()) for m in markers[:MAX_SUMMARY_CHARS])


def _hidden_before(lines: list[str], start: int) -> bool:
    """Check the text before the block so its own markers cannot close an outer comment."""
    prefix = "\n".join(lines[:start])
    if prefix.rfind("<!--") > prefix.rfind("-->"):
        return True
    # A browser ignores a closing tag inside a comment, so read the tags both ways.
    return _pre_open(prefix) or _pre_open(HTML_COMMENT_RE.sub("", prefix))


def _pre_open(text: str) -> bool:
    """Whether an opening pre tag in the text has no closing tag after it."""
    depth = 0
    for tag in PRE_TAG_RE.findall(text)[:MAX_SUMMARY_CHARS]:
        depth = max(0, depth - 1) if tag.startswith("</") else depth + 1
    return depth > 0


def _summary_count(lines: list[str], lower: str) -> tuple[int | None, str]:
    """Read the unique count from the verified review start."""
    occurrences = lower.count(COUNT_WORDS)
    if occurrences == 0:
        return None, ""
    if occurrences != 1:
        return None, "count line count"
    if match := COUNT_LINE_RE.fullmatch(lines[2]):
        return int(match[1]), ""
    return None, "count line position"


def _summary_status(
    lines: list[str], body: str, lower: str, mask: tuple[bool, ...]
) -> tuple[bool, str]:
    markers = (body.count(STATUS_START), body.count(STATUS_END), lower.count(NO_ACTION_WORDS))
    if markers == (0, 0, 0):
        return False, ""
    if markers != (1, 1, 1):
        return False, "status block markers"
    block = [STATUS_START, "", NO_ACTION_SENTENCE, "", STATUS_END]
    for i, line in enumerate(lines[:MAX_LINES]):
        if (
            line == STATUS_START
            and lines[i : i + 5] == block
            and not any(mask[i : i + 5])
            and not _hidden_before(lines, i)
        ):
            return True, ""
    return False, "status block layout"


def _summary_range(lines: list[str], lower: str, mask: tuple[bool, ...]) -> tuple[str, str]:
    occurrences = lower.count(RANGE_WORDS)
    if occurrences == 0:
        return "", ""
    if occurrences != 1:
        return "", "range line count"
    for i, line in enumerate(lines[:MAX_LINES]):
        if (
            (match := RANGE_LINE_RE.fullmatch(line))
            and i >= 6
            and lines[i - 6] == "<details>"
            and COMMITS_SUMMARY_RE.fullmatch(lines[i - 5])
            and lines[i - 4 : i] == ["<dl>", "<dd>", "<br>", ""]
            and lines[i + 1 : i + 5] == ["", "</dd>", "</dl>", "</details>"]
            and not any(mask[i - 6 : i + 5])
            and not _hidden_before(lines, i - 6)
        ):
            return match[2], ""
    return "", "range block layout"


def _summary_shape(body: str) -> SummaryShape:
    """Read each evidence family independently at fixed CodeRabbit positions."""
    if len(body) > MAX_SUMMARY_CHARS:
        return SummaryShape(False, "", ())
    lines = _lines(body)
    if len(lines) > MAX_LINES:
        return SummaryShape(False, "", ())
    if not _summary_start(lines):
        return SummaryShape(False, "", ("summary start",))
    if not _summary_kinds(body):
        return SummaryShape(False, "", ("summary kind",))
    mask, fence_name = _fence_mask(lines)
    if fence_name:
        return SummaryShape(False, "", (fence_name,))
    lower = body.lower()
    count, count_name = _summary_count(lines, lower)
    status, status_name = _summary_status(lines, body, lower, mask)
    range_end, range_name = _summary_range(lines, lower, mask)
    zero = not count_name and not status_name and (count == 0 or (status and count in (None, 0)))
    return SummaryShape(zero, range_end, tuple(filter(None, (count_name, status_name, range_name))))


def _allowance_head_reviewed(body: str, head: str) -> bool:
    """Require a reviewed range ending at the full head at fixed CodeRabbit positions."""
    return _is_full_head(head) and _summary_shape(body).range_end == head


def _zero_action_evidence(body: str) -> bool:
    """Read zero-action evidence at fixed CodeRabbit positions."""
    return _summary_shape(body).zero


def _zero_action_summary(body: str, head: str) -> bool:
    """Require the head range and zero actions at fixed CodeRabbit positions."""
    if _non_allowance_notice(body) or not _allowance_head_reviewed(body, head):
        return False
    return _zero_action_evidence(body)


def _completed_summary_reviewers(pr: dict, head: str) -> set[str]:
    """Listed bots with one head range and unquoted, uncontradicted zero-action evidence."""
    reviewers = set()
    for comment in _all_comments(pr)[: MAX_COMMENTS + MAX_REVIEWS]:
        login = _login(comment).lower().removesuffix("[bot]")
        if login not in REVIEWER_BOTS or not _can_complete(comment):
            continue
        body = str(comment.get("body") or "")
        if _zero_action_summary(body, head):
            reviewers.add(login)
    return reviewers


def _bounded_connection(conn, bound: int) -> tuple[list[dict], bool]:
    """Read a bounded GraphQL connection when totalCount matches every returned node."""
    if not isinstance(conn, dict) or not isinstance(conn.get("nodes"), list):
        return [], False
    count = conn.get("totalCount")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return [], False
    nodes = conn["nodes"]
    if len(nodes) > bound or count > bound or count != len(nodes):
        return [], False
    if any(not isinstance(node, dict) for node in nodes[:bound]):
        return [], False
    return nodes[:bound], True


def _budget_notice_only(body: str) -> bool:
    """Every limit notice in the body is the Sourcery budget line."""
    notices = _limit_notices(body)[:MAX_LINES]
    return bool(notices) and all(match.group("budget") for match in notices[:MAX_LINES])


def _latest_commit_page(conn) -> dict | None:
    """Read the latest commit page when it returns exactly one commit node."""
    if not isinstance(conn, dict):
        return None
    nodes = conn.get("nodes")
    if not isinstance(nodes, list) or len(nodes) != 1 or not isinstance(nodes[0], dict):
        return None
    count = conn.get("totalCount")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        return None
    return nodes[0]


def _head_checks_commit(head_checks) -> dict | None:
    """The sole commit node under headChecks when it is fully readable."""
    node = _latest_commit_page(head_checks)
    if node is None:
        return None
    commit = node.get("commit")
    return commit if isinstance(commit, dict) else None


def _head_checks_on_head(node: dict, head: str) -> tuple[object, bool]:
    """Return headChecks when its sole commit oid equals the full head."""
    head_checks = node.get("headChecks") if isinstance(node, dict) else None
    commit = _head_checks_commit(head_checks)
    if commit is None:
        return head_checks, False
    oid = str(commit.get("oid") or "").strip()
    return head_checks, _is_full_head(head) and oid == head


def _suite_app_matches(suite: dict, database_id: int, slug: str) -> bool:
    """Whether a check suite names the expected forge app."""
    app = suite.get("app") if isinstance(suite, dict) else None
    return (
        isinstance(app, dict) and app.get("databaseId") == database_id and app.get("slug") == slug
    )


def _run_summary_first_line(summary) -> str:
    """First line of a check-run summary; an empty summary has no first line."""
    if not isinstance(summary, str):
        return ""
    lines = _lines(summary)
    return lines[0] if lines else ""


def _coderabbit_evidence_on_head(evidence: list) -> bool:
    """Whether review evidence records a timed CodeRabbit completion on the head."""
    for login, when, on_head in evidence[: MAX_COMMENTS + MAX_REVIEWS]:
        if login == CODERABBIT_SLUG and when is not None and on_head:
            return True
    return False


def _coderabbit_run_succeeded(run: dict) -> bool:
    """Whether a check run is a completed, successful CodeRabbit review."""
    return (
        run.get("name") == CODERABBIT_RUN
        and run.get("status") == "COMPLETED"
        and run.get("conclusion") == "SUCCESS"
        and _run_summary_first_line(run.get("summary")) == CODERABBIT_SUCCESS_LINE
    )


def _coderabbit_check_on_head(head_checks) -> bool:
    """Whether headChecks records a successful CodeRabbit check run on the head commit."""
    commit = _head_checks_commit(head_checks)
    if commit is None:
        return False
    suites, ok = _bounded_connection(commit.get("coderabbit"), MAX_HEAD_CHECK_SUITES)
    if not ok:
        return False
    found = False
    for suite in suites[:MAX_HEAD_CHECK_SUITES]:
        if not _suite_app_matches(suite, CODERABBIT_APP_ID, CODERABBIT_SLUG):
            continue
        runs, runs_ok = _bounded_connection(suite.get("checkRuns"), MAX_HEAD_CHECK_RUNS)
        if not runs_ok:
            return False
        for run in runs[:MAX_HEAD_CHECK_RUNS]:
            if _coderabbit_run_succeeded(run):
                found = True
    return found


def _sourcery_budget_skip_on_head(head_checks) -> bool:
    """Whether every Sourcery review run on the head is a skipped budget summary."""
    commit = _head_checks_commit(head_checks)
    if commit is None:
        return False
    suites, ok = _bounded_connection(commit.get("sourcery"), MAX_HEAD_CHECK_SUITES)
    if not ok:
        return False
    found = False
    for suite in suites[:MAX_HEAD_CHECK_SUITES]:
        if not _suite_app_matches(suite, SOURCERY_APP_ID, SOURCERY_SLUG):
            continue
        runs, runs_ok = _bounded_connection(suite.get("checkRuns"), MAX_HEAD_CHECK_RUNS)
        if not runs_ok:
            return False
        for run in runs[:MAX_HEAD_CHECK_RUNS]:
            if run.get("name") != SOURCERY_RUN:
                continue
            found = True
            first = _run_summary_first_line(run.get("summary"))
            match = LIMIT_NOTICE_RE.search(first)
            if (
                run.get("status") != "COMPLETED"
                or run.get("conclusion") != "SKIPPED"
                or not match
                or not match.group("budget")
            ):
                return False
    return found


def _completed_check_reviewers(pr: dict, head: str) -> set[str]:
    """CodeRabbit check-run completion on the exact full head (ADR-0114 reader)."""
    head_checks, on_head = _head_checks_on_head(pr, head)
    if not on_head or head_checks is None:
        return set()
    return {CODERABBIT_SLUG} if _coderabbit_check_on_head(head_checks) else set()


def _sourcery_budget_exempt(comment: dict, head: str, evidence: list, node: dict) -> bool:
    """Drop a Sourcery budget notice when CodeRabbit finished and Sourcery skipped on the head."""
    login = _login(comment).lower().removesuffix("[bot]")
    if login != SOURCERY_SLUG:
        return False
    body = str(comment.get("body") or "")
    if not _budget_notice_only(body) or not _is_full_head(head):
        return False
    head_checks, on_head = _head_checks_on_head(node, head)
    if not on_head or head_checks is None:
        return False
    coderabbit = _coderabbit_evidence_on_head(evidence) or _coderabbit_check_on_head(head_checks)
    return bool(coderabbit and _sourcery_budget_skip_on_head(head_checks))


def _copilot_quota_notice_only(body: str) -> bool:
    """Accept the original one-line retry or a quota sentence with known explanation lines."""
    body = body.strip()
    sentence = COPILOT_QUOTA + "."
    if body == f"{sentence} {COPILOT_RETRY}":
        return True
    lines = body.split("\n", MAX_LINES)
    if len(lines) > MAX_LINES or lines[0].strip() != sentence:
        return False
    for line in lines[1:MAX_LINES]:
        text = line.strip()
        if text and text not in COPILOT_QUOTA_EXPLANATIONS:
            return False
    return True


def _copilot_quota_exempt(comment: dict, head: str, evidence: list, node: dict) -> bool:
    """Clear Copilot's quota notice only when CodeRabbit completed the exact head."""
    login = _login(comment).lower().removesuffix("[bot]")
    if login != "copilot-pull-request-reviewer":
        return False
    # review_incomplete normalizes the head for other notice types.
    if node.get("headRefOid") != head or not re.fullmatch(r"[0-9a-f]{40}", head):
        return False
    if not _copilot_quota_notice_only(str(comment.get("body") or "")):
        return False
    if _coderabbit_evidence_on_head(evidence):
        return True
    head_checks = node.get("headChecks")
    commit = _head_checks_commit(head_checks)
    if commit is None or commit.get("oid") != head:
        return False
    return _coderabbit_check_on_head(head_checks)


def _non_allowance_notice(body: str) -> bool:
    """A skipped review cannot also prove completed review evidence."""
    if len(body) > MAX_SUMMARY_CHARS:
        return True
    notices = _limit_notices(body)
    return any(not match.group("allowance") for match in notices[:MAX_LINES])


def _completed_review(comment: dict) -> bool:
    """Thread replies appear as COMMENTED reviews with no review text."""
    state = comment.get("state")
    if not isinstance(state, str) or state not in COMPLETED_STATES:
        return False
    body = comment.get("body")
    return state != "COMMENTED" or (isinstance(body, str) and bool(body.strip()))


def _head_evidence(
    comment: dict, head: str, formal_only: bool = False, *, paused_head: bool = False
) -> bool:
    """Formal head reviews prove completion. Ordinary evidence may also use a pause or range."""
    if not _is_full_head(head):
        return False
    commit = comment.get("commit")
    formal = _completed_review(comment) and isinstance(commit, dict)
    return bool(formal and commit.get("oid") == head) or (
        not formal_only
        and (paused_head or _allowance_head_reviewed(str(comment.get("body") or ""), head))
    )


def _can_complete(comment: dict) -> bool:
    """Issue comments and completed reviews may carry completion evidence."""
    return "state" not in comment or _completed_review(comment)


def review_evidence(
    node: dict, me: str = "", *, formal_only: bool = False
) -> list[tuple[str, datetime | None, bool]]:
    """One scoped evidence reader for both notice clearing and the opt-in head barrier."""
    answerers = _answerers(node, me)
    head = str(node.get("headRefOid") or "").strip().lower()
    evidence = []
    for comment in _all_comments(node)[: MAX_COMMENTS + MAX_REVIEWS]:
        login = _login(comment).lower().removesuffix("[bot]")
        if not login or login in answerers or not _can_complete(comment):
            continue
        body = str(comment.get("body") or "")
        paused_head = _paused_head_reviewed(body, head)
        if _non_allowance_notice(body) and not paused_head:
            continue
        # A paused block proving the head clears a pause notice (ADR-0093), never an allowance.
        on_head = _head_evidence(comment, head, formal_only, paused_head=paused_head)
        if "state" in comment or pre_merge_rows(body) or on_head:
            when = _instant(comment.get("submittedAt")) if formal_only else _body_at(comment)
            evidence.append((login, when, on_head))
    return evidence


def _later_evidence(evidence: list, login: str, notice_at, last_commit, head_only: bool) -> bool:
    """Unknown instants cannot establish a later completion from the same reviewer."""
    if notice_at is None or last_commit is None:
        return False
    for who, when, on_head in evidence[: MAX_COMMENTS + MAX_REVIEWS]:
        if who != login or when is None:
            continue
        if when > notice_at and when >= last_commit and (on_head or not head_only):
            return True
    return False


def _notice_covers_head(body: str, head: str, allowance: bool) -> bool:
    """Only the explicit pause block or zero-action allowance summary exempts its notice."""
    return _paused_head_reviewed(body, head) or (allowance and _zero_action_summary(body, head))


def _notice_read(body: str) -> tuple[str, bool]:
    """Read at most 65536 characters and 2000 lines; retain whether any tail is unread."""
    lines = _notice_lines(body[:MAX_SUMMARY_CHARS])
    return "\n".join(lines[:MAX_LINES]), len(body) > MAX_SUMMARY_CHARS or len(lines) > MAX_LINES


def _notice_time_rule(standing: bool, names_head: bool, when, last_commit) -> bool:
    """One time rule for a notice, read or beyond the read bound.

    A standing notice (allowance or pause) and a notice that names the head hold; any
    other holds from the head commit's time on.
    """
    return standing or names_head or when >= last_commit


def _unread_notice_holds(comment: dict, head: str, last_commit) -> bool:
    """Detect notices in a cut body's full bounded text without granting tail completion."""
    body = str(comment.get("body") or "")
    if len(body) > MAX_SUMMARY_CHARS:
        return True
    notices = _limit_notices(body)
    if not notices:
        return False
    when = _body_at(comment)
    if when is None or last_commit is None:
        return True
    # A match consumes characters; at most MAX_SUMMARY_CHARS matches can exist.
    allowance = any(notice.group("allowance") for notice in notices[:MAX_SUMMARY_CHARS])
    paused = any(notice.group("paused") for notice in notices[:MAX_SUMMARY_CHARS])
    names_head = bool(head and head[:7] in body.lower())
    return _notice_time_rule(allowance or paused, names_head, when, last_commit)


def _notice_part_holds(
    comment: dict,
    body: str,
    head: str,
    last_commit,
    evidence: tuple,
    node: dict,
    paused: bool,
    *,
    allowance: bool,
) -> bool:
    """Apply head coverage, reviewer scope, and ordering to one notice class in a read body."""
    ordinary, formal, completed = evidence
    login = _login(comment).lower().removesuffix("[bot]")
    if allowance and login in REVIEWER_BOTS and login in completed:
        return False
    when = _body_at(comment)
    if when is None or last_commit is None:
        return True
    _notices, mixed, _foreign = _pause_allowance_notices(body)
    stale_push = mixed and last_commit > when
    if _can_complete(comment) and _notice_covers_head(body, head, allowance) and not stale_push:
        return False
    names_head = bool(head and head[:7] in body.lower())
    later = formal if allowance else ordinary
    if _later_evidence(later, login, when, last_commit, allowance or paused or names_head):
        return False
    holds = _notice_time_rule(allowance or paused, names_head, when, last_commit)
    if holds and (
        _sourcery_budget_exempt(comment, head, ordinary, node)
        or _copilot_quota_exempt(comment, head, ordinary, node)
    ):
        return False
    return holds


def _notice_holds(comment: dict, head: str, last_commit, evidence: tuple, node: dict) -> bool:
    """Apply head coverage, reviewer scope, and ordering to notices in the read prefix."""
    body = str(comment.get("body") or "")
    prefix, _cut = _notice_read(body)
    notices = _limit_notices(prefix)[:MAX_LINES]
    if not notices:
        return False
    any_allowance = any(notice.group("allowance") for notice in notices[:MAX_LINES])
    all_allowance = all(notice.group("allowance") for notice in notices[:MAX_LINES])
    paused = any(notice.group("paused") for notice in notices[:MAX_LINES])
    if any_allowance and not all_allowance:
        return _notice_part_holds(
            comment, body, head, last_commit, evidence, node, paused, allowance=True
        ) or _notice_part_holds(
            comment, body, head, last_commit, evidence, node, paused, allowance=False
        )
    return _notice_part_holds(
        comment, body, head, last_commit, evidence, node, paused, allowance=all_allowance
    )


class ReviewNotice(NamedTuple):
    """The public reason and whether the notice is only a limit."""

    reason: str
    limit_only: bool


def quota_review_only(review: dict) -> bool:
    """A Copilot quota review with no other text cannot contain a finding."""
    return (
        _login(review).lower().removesuffix("[bot]") == "copilot-pull-request-reviewer"
        and review.get("state") == "COMMENTED"
        and _copilot_quota_notice_only(review.get("body") or "")
    )


def _plain_limit(body: str) -> bool:
    """A standalone notice has no summary layout. Reject any unrecognised extra text."""
    if _copilot_quota_notice_only(body):
        return True
    lines = [line.strip() for line in _notice_lines(body)[:MAX_LINES] if line.strip()]
    if lines[-1:] == ["You've used all free OSS reviews for now."]:
        lines.pop()
    return bool(lines) and all(LIMIT_NOTICE_RE.fullmatch(line) for line in lines)


def _without_limit_block(body: str) -> str:
    """Drop CodeRabbit's quoted limit block, which describes a review that did not happen.

    Only one complete block outside a fence is dropped. Any other body stays as it is.
    """
    lines = _lines(body)
    if body.count(LIMITED_START) != 1 or body.count(LIMITED_END) != 1:
        return body
    if LIMITED_START not in lines or LIMITED_END not in lines:
        return body
    start, end = lines.index(LIMITED_START), lines.index(LIMITED_END)
    quoted = all(not line or line.startswith(">") for line in lines[start + 1 : end][:MAX_LINES])
    mask, _fence = _fence_mask(lines[:start])
    if start > end or not quoted or len(mask) != start or _hidden_before(lines, start):
        return body
    return "\n".join(lines[:start] + lines[end + 1 :])


def _finished_review_allowance(comment: dict, body: str) -> bool:
    """Whether each limit notice in a finished formal review is an allowance line."""
    notices = _limit_notices(body)[:MAX_LINES]
    return _completed_review(comment) and all(match.group("allowance") for match in notices)


def _queue_unmatched(comment: dict, body: str) -> tuple[str, ...]:
    """The layout parts of a notice that the queue decision cannot read."""
    if _finished_review_allowance(comment, body) or _plain_limit(body):
        return ()
    return _summary_shape(_without_limit_block(body)).unmatched


def _notice_reason(comment: dict, body: str, login: str, queued: bool) -> ReviewNotice:
    """Name only the unmatched evidence in the comment carrying this notice."""
    when = _body_at(comment)
    stamp = when.isoformat().replace("+00:00", "Z") if when is not None else "head"
    paused = any(match.group("paused") for match in _limit_notices(body)[:MAX_LINES])
    status = "reviews paused" if queued and paused else "limit reached"
    reason = f"review incomplete: {login or 'reviewer'} {status} at {stamp}"
    names = _queue_unmatched(comment, body) if queued else _summary_shape(body).unmatched
    if names:
        return ReviewNotice(reason + "; summary shape unmatched: " + ", ".join(names), False)
    return ReviewNotice(reason, not paused)


def _review_notices(pr: dict, me: str, *, queued: bool = False):
    """Yield every standing notice in the same order as the public reader."""
    node = _pr_node(pr)
    answerers = _answerers(node, me)
    head = str(node.get("headRefOid") or "").strip().lower()
    last_commit = _last_commit_at(node)
    evidence = (
        review_evidence(node, me),
        review_evidence(node, me, formal_only=True),
        _completed_check_reviewers(node, head) | _completed_summary_reviewers(node, head),
    )
    comments = sorted(
        _all_comments(node),
        key=lambda c: _body_at(c) or datetime.max.replace(tzinfo=UTC),
        reverse=True,
    )
    for comment in comments[: MAX_COMMENTS + MAX_REVIEWS]:
        login = _login(comment)
        if login.lower().removesuffix("[bot]") in answerers:
            continue
        body = str(comment.get("body") or "")
        _prefix, cut = _notice_read(body)
        if cut and _unread_notice_holds(comment, head, last_commit):
            reason = f"review incomplete: {login or 'reviewer'} notice body exceeds the read bound"
            yield ReviewNotice(reason, False)
        elif _notice_holds(comment, head, last_commit, evidence, node):
            yield _notice_reason(comment, body, login, queued)


def review_incomplete(pr: dict, me: str = "") -> str:
    """Report the newest skipped review, keeping the public result independent of queue policy."""
    return next(_review_notices(pr, me), ReviewNotice("", False)).reason


def _outside_fences(body: str) -> str:
    """The body without fenced examples. Any doubtful fence keeps every line."""
    lines = body.splitlines()
    mask, _fence = _fence_mask(lines)
    if len(mask) != len(lines):
        return body
    fences = "\n".join(line for line, fenced in zip(lines, mask, strict=True) if fenced)
    # Fence marks inside HTML comments are no fence and would hide the live text between them.
    if "<!--" in fences or "-->" in fences:
        return body
    return "\n".join(line for line, fenced in zip(lines, mask, strict=True) if not fenced)


def queue_notice(pr: dict) -> ReviewNotice:
    """An older pause, cut body or unread summary defeats a newer limit notice."""
    notices = list(_review_notices(pr, "", queued=True))
    if not notices:
        return ReviewNotice("", False)
    for notice in notices[: MAX_COMMENTS + MAX_REVIEWS]:
        if not notice.limit_only:
            return notice
    node = _pr_node(pr)
    answerers = _answerers(node, "")
    for item in _all_comments(node)[: MAX_COMMENTS + MAX_REVIEWS]:
        body, cut = _notice_read(item.get("body") or "")
        if cut:
            return ReviewNotice("review incomplete: notice body exceeds the read bound", False)
        reviewer = _login(item).lower().removesuffix("[bot]") not in answerers
        if item.get("state") == "PENDING" or (
            reviewer and REVIEW_IN_PROGRESS.search(_outside_fences(body))
        ):
            return ReviewNotice("review incomplete: review in progress", False)
    return notices[0]


_REVIEW_HOLD = frozenset({"CHANGES_REQUESTED", "COMMENTED"})


def _thread_replies_only(review):
    """Whether a review has no body and all comments are fetched thread replies."""
    comments = review.get("comments") or {}
    nodes = comments.get("nodes") or []
    return (
        not (review.get("body") or "").strip()
        and bool(nodes)
        and comments.get("totalCount") == len(nodes)
        and all(node.get("replyTo") for node in nodes)
    )


def _person_reply(review):
    """Whether a person's review on an app PR answers the reviews before it:
    an approval, or thread replies only.
    """
    if (review.get("author") or {}).get("__typename") != "User":
        return False
    if review.get("state") == "APPROVED":
        return True
    if review.get("state") != "COMMENTED":
        return False
    return _thread_replies_only(review)


def _is_bot_author(author):
    """Whether an author is a bot account: GraphQL type Bot, or a [bot] login."""
    if not isinstance(author, dict):
        return False
    return author.get("__typename") == "Bot" or (author.get("login") or "").endswith("[bot]")


BOT_COMMIT_READS = 50


def _commit_user(node):
    """Read the commit user without treating malformed author data as a bot."""
    for field in ("commit", "author", "user"):
        if not isinstance(node, dict):
            return None
        node = node.get(field)
    if not isinstance(node, dict) or not isinstance(node.get("login"), str):
        return None
    return node


def is_bot_dependency(pull, conf):
    """Exempt only wholly bot-authored dependency updates.

    A person's commit needs review even if a bot opened the PR or pushed last.
    Missing, malformed, or truncated author reads fail closed to full review.
    """
    if not pull["headRefName"].startswith(conf["dependency"]) or not _is_bot_author(
        pull.get("author")
    ):
        return False
    authors = pull.get("authors")
    if not isinstance(authors, dict):
        return False
    total, nodes = authors.get("totalCount"), authors.get("nodes")
    if isinstance(total, bool) or not isinstance(total, int) or not 1 <= total <= BOT_COMMIT_READS:
        return False
    if not isinstance(nodes, list) or len(nodes) != total:
        return False
    return all(_is_bot_author(_commit_user(node)) for node in nodes[:BOT_COMMIT_READS])


def _responds(review, pr_author, app_author):
    """Whether a head review answers: person reply on app PRs, author login otherwise."""
    if app_author:
        return _person_reply(review)
    author = review.get("author") or {}
    return author.get("login") == pr_author


def standing_change_request(submitted):
    """The newest person change request among submitted reviews that the same person
    has not approved since, or None.
    """
    approvals = {}
    for review in submitted:
        author = review.get("author") or {}
        if author.get("__typename") == "User" and review.get("state") == "APPROVED":
            login = author.get("login")
            at = datetime.fromisoformat(review["submittedAt"])
            approvals[login] = max(approvals.get(login, at), at)
    standing = []
    for review in submitted:
        author = review.get("author") or {}
        at = datetime.fromisoformat(review["submittedAt"])
        if (
            author.get("__typename") == "User"
            and review.get("state") == "CHANGES_REQUESTED"
            and approvals.get(author.get("login"), at) <= at
        ):
            standing.append(review)
    return max(standing, key=lambda r: datetime.fromisoformat(r["submittedAt"]), default=None)


def _on_head_reviews(pull, connection="reviews"):
    """Submitted head reviews from the named connection."""
    head_oid = pull["headRefOid"]
    reviews = pull.get(connection, {}).get("nodes") or []
    return [
        r
        for r in reviews
        if (r.get("commit") or {}).get("oid") == head_oid and r.get("submittedAt")
    ]


def _review_timing_hold(on_head, pr_author, app_author, push_at):
    """Why a holding head review needs a strictly later push or reply, or None."""
    external = [
        r
        for r in on_head
        if not _responds(r, pr_author, app_author) and r.get("state") in _REVIEW_HOLD
    ]
    if not external:
        return None
    newest_ext = max(datetime.fromisoformat(r["submittedAt"]) for r in external)
    responses = (
        datetime.fromisoformat(r["submittedAt"])
        for r in on_head
        if _responds(r, pr_author, app_author)
    )
    settle_at = max(push_at, max(responses, default=push_at))
    if newest_ext >= settle_at:
        return (
            f"review settle: review at {newest_ext:%H:%M:%SZ} on head, "
            f"last response at {settle_at:%H:%M:%SZ}"
        )
    return None


def review_settle(pull, conf, now):
    """Why a pull request waits for its reviews to settle, or None.

    A submitted holding review on the current head at or after the author's
    last push or response holds the PR from landing; a tie holds on every PR.
    On an app PR, a person thread reply or approval answers earlier reviews;
    a new person review holds. A person's change request holds until that
    person approves later. An app's review, including the authoring app's
    own review, never answers on an app PR (ADR-0081).
    Opinions read separately; truncated reads hold app PRs.
    Bot dependency PRs with every commit bot-authored skip this check.
    Approved, dismissed, and pending reviews do not hold.
    """
    if is_bot_dependency(pull, conf):
        return None
    author_field = pull.get("author") or {}
    pr_author = author_field.get("login", "") if isinstance(author_field, dict) else ""
    app_author = _is_bot_author(author_field)
    nodes = pull["latest"]["nodes"]
    if not nodes:
        return None
    push_at = datetime.fromisoformat(nodes[-1]["commit"]["committedDate"])
    on_head = _on_head_reviews(pull)
    timing_hold = _review_timing_hold(on_head, pr_author, app_author, push_at)
    if timing_hold:
        return timing_hold
    if app_author:
        opinions = pull["opinions"]
        total, read = opinions["totalCount"], len(opinions["nodes"])
        if total > read:
            return f"review settle: {total} approvals or change requests, {read} read"
        standing = standing_change_request(_on_head_reviews(pull, "opinions"))
        if standing:
            login = standing["author"]["login"]
            at = datetime.fromisoformat(standing["submittedAt"])
            return f"review settle: change request by {login} at {at:%H:%M:%SZ} on head stands"
    return None
