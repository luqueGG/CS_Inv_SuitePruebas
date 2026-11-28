"""Interpret retry instructions from the Gemini compatible API."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx


def _error_objects(payload):
    items = payload if isinstance(payload, list) else [payload]
    for item in items:
        if isinstance(item, dict):
            error = item.get("error", item)
            if isinstance(error, dict):
                yield error


def _seconds(value):
    if isinstance(value, dict):
        seconds = _seconds(value.get("seconds", 0))
        nanos = _seconds(value.get("nanos", 0))
        return None if seconds is None or nanos is None else seconds + nanos / 1e9
    if isinstance(value, str):
        value = value.removesuffix("s")
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def retry_information(response: httpx.Response, now: float) -> tuple[float, bool, list[str], dict[str, str]]:
    """Return the strongest wait hint, daily-quota flag, and safe quota identifiers."""
    waits = [0.0]
    header = response.headers.get("retry-after")
    if header:
        delay = _seconds(header)
        if delay is None:
            try:
                date = parsedate_to_datetime(header)
                delay = date.timestamp() - now if date.tzinfo is not None else None
            except (ValueError, OverflowError):
                pass
        if delay is not None:
            waits.append(delay)

    try:
        errors = list(_error_objects(response.json()))
    except ValueError:
        errors = []
    identifiers = set()
    limits = {}
    for error in errors:
        details = error.get("details")
        if not isinstance(details, list):
            continue
        for detail in details:
            if not isinstance(detail, dict):
                continue
            if (delay := _seconds(detail.get("retryDelay"))) is not None:
                waits.append(delay)
            violations = detail.get("violations") or []
            if not isinstance(violations, list):
                violations = []
            meta = detail.get("metadata")
            candidates = [meta.get("quota_limit")] if isinstance(meta, dict) else []
            for violation in violations:
                if isinstance(violation, dict):
                    quota_id = violation.get("quotaId")
                    candidates.extend(violation.get(key) for key in ("quotaId", "quotaMetric"))
                    value = str(violation.get("quotaValue", ""))
                    if isinstance(quota_id, str) and re.fullmatch(r"[\w./-]{1,160}", quota_id) and value.isascii() and value.isdecimal() and len(value) <= 16:
                        limits[quota_id] = value
            identifiers.update(
                value for value in candidates
                if isinstance(value, str) and re.fullmatch(r"[\w./-]{1,160}", value)
            )
    normalized = [re.sub(r"[^a-z0-9]", "", value.lower()) for value in identifiers]
    daily = any("perday" in value or "daily" in value for value in normalized)
    if not daily:
        daily = any(
            re.search(r"\b(?:daily (?:request |token )?(?:quota|limit)|(?:requests|tokens) per day)\b",
                      str(error.get("message", "")), re.IGNORECASE)
            for error in errors
        )
    return max(waits), daily, sorted(identifiers), limits


def next_daily_reset(now: float) -> float:
    local = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles"))
    next_day = local.date() + timedelta(days=1)
    return datetime.combine(next_day, datetime.min.time(), tzinfo=local.tzinfo).timestamp()


def utc_timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
