# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Shared reason checks and expiry limits for MEL exception categories."""

from __future__ import annotations

import datetime
import re

CATEGORY_DAYS = {"B": 3, "C": 10, "D": 120}
INTERVAL_PATTERN = re.compile(r"\binterval\s+(\d+)\s+days\b")


def reason_problem(why: str) -> str:
    """Validate that reason is non-empty, contains at least one letter and no commas."""
    stripped = why.strip()
    if not stripped:
        return "reason is empty"
    if "," in stripped:
        return "reason contains a comma"
    if not re.search(r"[A-Za-z]", stripped):
        return "reason has no letter"
    return ""


def category_interval(category: str, reason: str) -> tuple[int | None, str]:
    """Compute and validate interval in days for a category and reason."""
    if category in CATEGORY_DAYS:
        return CATEGORY_DAYS[category], ""
    if category != "A":
        return None, f"category `{category}` is not one of A, B, C, D"
    match = INTERVAL_PATTERN.search(reason)
    if not match:
        return None, "category A needs 'interval N days' in reason"
    interval = int(match.group(1))
    if 1 <= interval <= 90:
        return interval, ""
    return None, f"category A interval {interval} must be between 1 and 90 days"


def category_problem(
    day: datetime.date,
    category: str,
    reason: str,
    today: datetime.date,
) -> str:
    """Why an expiration day is refused under fleet MEL rules; empty when valid."""
    if day < today:
        return f"expired on {day}"
    interval, prob = category_interval(category, reason)
    if prob:
        return prob
    if interval is None:
        return f"category `{category}` has no interval"
    if day - today > datetime.timedelta(days=interval):
        return f"ends on {day}, more than {interval} days ahead"
    return ""
