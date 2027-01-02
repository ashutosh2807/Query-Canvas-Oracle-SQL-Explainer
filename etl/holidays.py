"""Holiday calendar lookups backed by a cache of the bank's holiday table.

Only the worker talks to Oracle (``refresh=True``). Web pages and the scheduler
read the cache, so a request never waits on a database connection. A stale or
failing lookup degrades to "no holidays known" and surfaces a warning instead of
silently stopping every job.
"""

from __future__ import annotations

import datetime as dt
import logging

from django.utils import timezone

from .models import HolidayCalendar
from .oracle import OracleConfigurationError, OracleOperationError

log = logging.getLogger(__name__)
CACHE_TTL = dt.timedelta(hours=24)
ERROR_TTL = dt.timedelta(minutes=30)
PAST_DAYS = 31
FUTURE_DAYS = 400
EMPTY = (frozenset(), {}, "")


def scope_for(holiday, profile=""):
    """The cache key for a holiday rule and the profile that can read the table."""
    holiday = holiday if isinstance(holiday, dict) else {}
    return {
        "profile": (holiday.get("profile") or profile or "").strip(),
        "table": holiday.get("table", "").upper(),
        "date_column": holiday.get("date_column", "HOLIDAY_DATE").upper(),
        "description_column": (holiday.get("description_column") or "").upper(),
    }


def window_for(now):
    return now.date() - dt.timedelta(days=PAST_DAYS), now.date() + dt.timedelta(days=FUTURE_DAYS)


def lookup(holiday, profile="", *, now=None, refresh=False):
    """Return ``(dates, names, warning)`` for a holiday rule.

    ``dates`` is a frozenset of ``date`` objects, ``names`` maps ISO dates to the
    holiday description and ``warning`` explains why holidays are unknown.
    """
    if not isinstance(holiday, dict) or not holiday.get("check"):
        return EMPTY
    now = now or timezone.now()
    scope = scope_for(holiday, profile)
    if not scope["profile"]:
        return EMPTY[:2] + ("Choose an Oracle connection that can read the holiday table.",)
    window = window_for(now)
    row = HolidayCalendar.objects.filter(**scope).first()
    if row and not _stale(row, window, now):
        pass
    elif refresh:
        row = _refresh(scope, window, now, row)
    if row is None:
        return EMPTY[:2] + ("The holiday table has not been read yet. Jobs run until the worker reads it.",)
    if row.error:
        return EMPTY[:2] + (row.error,)
    dates = frozenset(dt.date.fromisoformat(value) for value in row.dates)
    return dates, row.names, ""


def _stale(row, window, now):
    if row.error and now - row.updated_at < ERROR_TTL:
        return False
    return (
        row.fetched_at is None or now - row.fetched_at > CACHE_TTL
        or (row.window_start, row.window_end) != window
    )


def _refresh(scope, window, now, row):
    from .oracle import open_oracle

    if row is None:
        row = HolidayCalendar(**scope)
    row.window_start, row.window_end = window
    try:
        with open_oracle(scope["profile"]) as db:
            names = db.holiday_dates(scope["table"], scope["date_column"], scope["description_column"], *window)
    except (OracleConfigurationError, OracleOperationError, ValueError) as error:
        log.warning("Holiday table %s could not be read: %s", scope["table"], error)
        row.error = str(error)[:400]
    except Exception:
        log.exception("Holiday table %s could not be read", scope["table"])
        row.error = "The holiday table could not be read. See the worker log."
    else:
        row.error = ""
        row.dates = sorted(names)
        row.names = names
        row.fetched_at = now
    row.updated_at = now
    row.save()
    return row


def refresh_all(*, now=None):
    """The worker's maintenance call: refresh every cached holiday table."""
    now = now or timezone.now()
    window = window_for(now)
    for row in HolidayCalendar.objects.all():
        if _stale(row, window, now):
            _refresh({key: getattr(row, key) for key in ("profile", "table", "date_column", "description_column")},
                     window, now, row)
