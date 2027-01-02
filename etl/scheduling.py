"""Banking-calendar scheduling rules shared by job schedules and job groups.

The engine is pure date arithmetic: validation, occurrence calculation and a
human description. It never touches the database or Oracle. Holiday dates are
supplied by the caller (see ``etl.holidays``) so the same code serves the worker
that fires jobs and the web pages that preview them.

Frequency defaults follow a bank's reporting calendar:

* annual      -> the last day of March (the financial year end)
* half yearly  -> the last day of March and September
* quarterly   -> the last day of March, June, September and December
* monthly     -> the last day of every month
* fortnightly  -> every other Friday
* weekly      -> Friday of every week
* daily       -> every working day

Every default can be replaced by an explicit date, for example day 15 of every
month, or 5 August every year.
"""

from __future__ import annotations

import calendar
import copy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ScheduleError(ValueError):
    """The submitted schedule cannot be evaluated."""


FREQUENCIES = {
    "daily": "Daily",
    "weekly": "Weekly",
    "fortnightly": "Fortnightly",
    "monthly": "Monthly",
    "quarterly": "Quarterly",
    "half_yearly": "Half yearly",
    "yearly": "Yearly",
    "interval": "Every N days",
}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
BANK_WEEKDAY = 4  # Friday
BANK_YEAR_END_MONTH = 3  # March
POLICIES = {"skip": "Skip it", "next_working_day": "Run on the next working day",
            "previous_working_day": "Run on the previous working day"}
DAY_KINDS = {"weekday": "Weekday", "working_saturday": "Working Saturday", "saturday": "Saturday", "sunday": "Sunday"}
MAX_SEARCH_DAYS = 800
MAX_SHIFT_DAYS = 31
MAX_REPEAT_MINUTES = 24 * 60

DEFAULT_DAY_RULES = {
    "weekdays": [0, 1, 2, 3, 4],
    "working_saturday": True,
    "working_saturday_ords": [1, 3, 5],
    "when_closed": "next_working_day",
}
DEFAULT_REPEAT = {"interval_minutes": 0, "until": "20:00"}
DEFAULT_RETRY = {"attempts": 1, "interval_minutes": 5, "then": "manual"}
DEFAULT_RULE = {"frequency": "daily"}


def bank_default(frequency):
    """Return the rule dictionary that a bank uses for ``frequency``."""
    rules = {
        "daily": {"frequency": "daily"},
        "weekly": {"frequency": "weekly", "weekday": BANK_WEEKDAY},
        "fortnightly": {"frequency": "fortnightly", "weekday": BANK_WEEKDAY, "anchor_date": ""},
        "interval": {"frequency": "interval", "interval_days": 1, "anchor_date": ""},
        "monthly": {"frequency": "monthly", "month_day": "end", "months": list(range(1, 13))},
        "quarterly": {"frequency": "quarterly", "month_day": "end", "months": [3, 6, 9, 12]},
        "half_yearly": {"frequency": "half_yearly", "month_day": "end", "months": [3, 9]},
        "yearly": {"frequency": "yearly", "month_day": "end", "months": [BANK_YEAR_END_MONTH]},
    }
    if frequency not in rules:
        raise ScheduleError("Choose a supported frequency.")
    return copy.deepcopy(rules[frequency])


def default_config():
    """A fresh schedule with banking defaults and a 06:00 start."""
    return {
        "time": "06:00", "timezone": "Asia/Kolkata", "report_offset": 0,
        "rule": copy.deepcopy(DEFAULT_RULE), "day_rules": copy.deepcopy(DEFAULT_DAY_RULES),
        "holiday": {"check": False}, "repeat": copy.deepcopy(DEFAULT_REPEAT),
        "retry": copy.deepcopy(DEFAULT_RETRY),
    }


def record_config(rule, parts):
    """Rebuild a full configuration from stored parts (older rows lack parts)."""
    parts = parts if isinstance(parts, dict) else {}
    rule = rule if isinstance(rule, dict) and rule.get("frequency") else DEFAULT_RULE
    return {
        "rule": rule,
        "day_rules": {**copy.deepcopy(DEFAULT_DAY_RULES), **(parts.get("day_rules") or {})},
        "holiday": parts.get("holiday") or {"check": False},
        "repeat": {**copy.deepcopy(DEFAULT_REPEAT), **(parts.get("repeat") or {})},
        "retry": {**copy.deepcopy(DEFAULT_RETRY), **(parts.get("retry") or {})},
    }


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _int(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ScheduleError(f"{label} must be between {low} and {high}.")
    return value


def _choice(value, label, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ScheduleError(f"Choose a valid {label}.")
    return value


def _clock(value, label):
    if not isinstance(value, str):
        raise ScheduleError(f"Choose a {label} such as 06:00.")
    try:
        return time.fromisoformat(value)
    except ValueError as error:
        raise ScheduleError(f"Choose a valid {label} such as 06:00.") from error


def _date(value, label):
    if not isinstance(value, str):
        raise ScheduleError(f"Choose a {label}.")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ScheduleError(f"Choose a valid {label}.") from error


def validate_timezone(name, default="Asia/Kolkata"):
    name = (name or default).strip() if isinstance(name, str) else default
    try:
        if not 0 < len(name) <= 64:
            raise ValueError
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ScheduleError("Choose a valid time zone such as Asia/Kolkata.") from error
    return name


def validate_rule(data, *, today=None):
    """Return a normalized calendar rule."""
    data = data if isinstance(data, dict) else {}
    frequency = _choice(data.get("frequency", "daily"), "frequency", FREQUENCIES)
    defaults = bank_default(frequency)
    rule = {"frequency": frequency}
    today = today or datetime.now(UTC).date()

    if frequency in {"weekly", "fortnightly"}:
        rule["weekday"] = _int(data.get("weekday", defaults["weekday"]), "run day", 0, 6)
    if frequency in {"fortnightly", "interval"}:
        rule["anchor_date"] = _date(data.get("anchor_date") or today.isoformat(), "first run date").isoformat()
    if frequency == "interval":
        rule["interval_days"] = _int(data.get("interval_days", 1), "days between runs", 1, 3650)

    if frequency in {"monthly", "quarterly", "half_yearly", "yearly"}:
        rule.update(_validate_monthly(data, defaults))
    return rule


def _validate_monthly(data, defaults):
    month_day = data.get("month_day", defaults["month_day"])
    if isinstance(month_day, str) and month_day.isdigit():
        month_day = int(month_day)
    if isinstance(month_day, int) and not isinstance(month_day, bool):
        month_day = _int(month_day, "day of the month", 1, 31)
    elif month_day == "nth_weekday":
        nth = data.get("nth_weekday") if isinstance(data.get("nth_weekday"), dict) else {}
        index = _int(nth.get("index", 1), "week of the month", -1, 5)
        if index == 0:
            raise ScheduleError("Choose the first to fifth week or the last week of the month.")
        return {"month_day": "nth_weekday", "months": _months(data, defaults),
                "nth_weekday": {"index": index, "weekday": _int(nth.get("weekday", BANK_WEEKDAY), "weekday", 0, 6)}}
    else:
        month_day = _choice(month_day, "day of the month", ("start", "end", "last_working_day", "first_working_day"))
    return {"month_day": month_day, "months": _months(data, defaults)}


def _months(data, defaults):
    months = data.get("months", defaults["months"])
    months = [months] if isinstance(months, int) else months
    if not isinstance(months, list) or not months or len(months) > 12:
        raise ScheduleError("Choose at least one month.")
    if any(isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12 for month in months):
        raise ScheduleError("Months must be numbers from 1 (January) to 12 (December).")
    if len(set(months)) != len(months):
        raise ScheduleError("Choose each month only once.")
    return sorted(months)


def validate_day_rules(data):
    data = data if isinstance(data, dict) else {}
    weekdays = data.get("weekdays", DEFAULT_DAY_RULES["weekdays"])
    if not isinstance(weekdays, list) or any(day not in range(7) for day in weekdays):
        raise ScheduleError("Choose the weekdays a job may run.")
    working_saturday = data.get("working_saturday", True)
    if type(working_saturday) is not bool:
        raise ScheduleError("Choose whether working Saturdays are allowed.")
    ordinals = data.get("working_saturday_ords", DEFAULT_DAY_RULES["working_saturday_ords"])
    ordinals = [ordinals] if isinstance(ordinals, int) else ordinals
    if not isinstance(ordinals, list) or any(item not in (1, 2, 3, 4, 5) for item in ordinals):
        raise ScheduleError("Choose which Saturdays of the month are working Saturdays.")
    ordinals = sorted(set(ordinals))
    if working_saturday and not ordinals:
        raise ScheduleError("Choose at least one working Saturday of the month.")
    return {
        "weekdays": sorted({int(day) for day in weekdays}),
        "working_saturday": working_saturday,
        "working_saturday_ords": ordinals,
        "when_closed": _choice(data.get("when_closed", "next_working_day"), "closed-day rule", POLICIES),
    }


def validate_holiday(data, profile=None):
    data = data if isinstance(data, dict) else {}
    if data.get("check") is not True:
        return {"check": False}
    table = data.get("table")
    table = table.strip() if isinstance(table, str) else ""
    if not table:
        raise ScheduleError("Enter the holiday table such as REPORTING.HOLIDAY_MASTER.")
    if len(table) > 512 or any(ch in table for ch in "\"';"):
        raise ScheduleError("Enter a holiday table name without quotes or semicolons.")

    def column(value, label, default, required):
        value = value.strip() if isinstance(value, str) else ""
        if not value and default:
            value = default
        if required and not value:
            raise ScheduleError(f"Enter the {label}.")
        if value and (len(value) > 128 or not value.replace("_", "").replace("$", "").replace("#", "").isalnum()):
            raise ScheduleError(f"Enter a {label} using letters, numbers, _ $ and #.")
        return value.upper()

    return {
        "check": True, "table": table.upper(),
        "date_column": column(data.get("date_column"), "holiday date column", "HOLIDAY_DATE", True),
        "description_column": column(data.get("description_column"), "holiday description column", "DESCRIPTION", False),
        "action": _choice(data.get("action", "skip"), "holiday rule", POLICIES),
        "profile": (data.get("profile") or profile or "").strip()[:64],
    }


def validate_repeat(data):
    data = data if isinstance(data, dict) else {}
    minutes = _int(data.get("interval_minutes", 0), "repeat interval (minutes)", 0, MAX_REPEAT_MINUTES)
    until = _clock(data.get("until", "20:00"), "repeat end time")
    if 0 < minutes < 5:
        raise ScheduleError("Repeat a job no more often than every 5 minutes.")
    return {"interval_minutes": minutes, "until": until.strftime("%H:%M")}


def validate_retry(data):
    data = data if isinstance(data, dict) else {}
    return {
        "attempts": _int(data.get("attempts", 1), "number of tries", 1, 10),
        "interval_minutes": _int(data.get("interval_minutes", 5), "minutes between tries", 1, 24 * 60),
        "then": "manual",
    }


def validate_config(data, *, profile=None, today=None):
    """Return a normalized schedule configuration built from a JSON payload.

    Keys: time, timezone, report_offset, rule, day_rules, holiday, repeat, retry.
    """
    data = data if isinstance(data, dict) else {}
    holiday = validate_holiday(data.get("holiday"), profile)
    return {
        "time": _clock(data.get("time", "06:00"), "start time").strftime("%H:%M"),
        "timezone": validate_timezone(data.get("timezone")),
        "report_offset": _int(data.get("report_offset", 0), "report date offset", -366, 366),
        "rule": validate_rule(data.get("rule"), today=today),
        "day_rules": validate_day_rules(data.get("day_rules")),
        "holiday": holiday,
        "repeat": validate_repeat(data.get("repeat")),
        "retry": validate_retry(data.get("retry")),
    }


# ---------------------------------------------------------------------------
# Calendar arithmetic
# ---------------------------------------------------------------------------
def saturday_ordinal(day):
    """1 for the first Saturday of the month, 5 for the last."""
    return (day.day - 1) // 7 + 1


def is_working_day(day, day_rules):
    """True when ``day`` is allowed by the weekday and working-Saturday rules."""
    weekday = day.weekday()
    if weekday in day_rules.get("weekdays", []):
        return True
    return weekday == 5 and bool(day_rules.get("working_saturday")) and saturday_ordinal(day) in day_rules.get(
        "working_saturday_ords", []
    )


def day_kind(day, day_rules):
    """A short classification for previews and the dashboard."""
    if day.weekday() == 6:
        return "sunday"
    if day.weekday() == 5:
        return "working_saturday" if is_working_day(day, day_rules) and 5 not in day_rules.get("weekdays", []) else "saturday"
    return "weekday"


def month_day_date(year, month, month_day, day_rules, nth=None):
    """Resolve ``month_day`` (a date, the month end or the last working day) for one month."""
    last = calendar.monthrange(year, month)[1]

    def walk(step):
        day = date(year, month, last if step < 0 else 1)
        while day.month == month:
            yield day
            day += timedelta(days=step)

    if month_day == "start":
        return date(year, month, 1)
    if month_day == "end":
        return date(year, month, last)
    if month_day == "last_working_day":
        return next((day for day in walk(-1) if is_working_day(day, day_rules)), date(year, month, last))
    if month_day == "first_working_day":
        return next((day for day in walk(1) if is_working_day(day, day_rules)), date(year, month, 1))
    if month_day == "nth_weekday":
        nth = nth or {}
        matches = [day for day in walk(1) if day.weekday() == nth.get("weekday", BANK_WEEKDAY)]
        if not matches:
            return date(year, month, last)
        return matches[nth.get("index", 1) - 1] if nth.get("index", 1) > 0 else matches[nth.get("index", 1)]
    return date(year, month, min(int(month_day), last))


def calendar_next(rule, after, day_rules=None):
    """The next calendar date strictly after ``after`` for the frequency rule."""
    frequency = rule.get("frequency", "daily")
    if frequency == "daily":
        return after + timedelta(days=1)
    if frequency == "interval":
        anchor = _date(rule.get("anchor_date") or after.isoformat(), "first run date")
        days = rule.get("interval_days", 1)
        steps = max(0, (after - anchor).days // days + 1)
        return anchor + timedelta(days=days * steps)
    if frequency in {"weekly", "fortnightly"}:
        day = after + timedelta(days=(rule.get("weekday", BANK_WEEKDAY) - after.weekday()) % 7 or 7)
        if frequency == "weekly":
            return day
        anchor = _date(rule.get("anchor_date") or after.isoformat(), "first run date")
        for _ in range(3):
            if ((day - anchor).days // 7) % 2 == 0:
                return day
            day += timedelta(days=7)
        return day
    year, month = (after.year - 1, 12) if after.month == 1 else (after.year, after.month - 1)
    for _ in range(25):  # the current month can still hold the next date
        month += 1
        if month > 12:
            year, month = year + 1, 1
        if month in rule.get("months", []):
            candidate = month_day_date(year, month, rule.get("month_day", "end"), day_rules or DEFAULT_DAY_RULES,
                                       rule.get("nth_weekday"))
            if candidate > after:
                return candidate
    return after + timedelta(days=366)


def resolve_day(day, day_rules, holidays, holiday_action):
    """Apply the day and holiday rules to a calendar date.

    Returns ``(resolved_date, reason)``. ``resolved_date`` is ``None`` when the
    occurrence is skipped. ``reason`` describes a shift for previews and logs.
    """
    holiday = day in holidays
    if is_working_day(day, day_rules) and not holiday:
        return day, ""
    if holiday:
        action, label = holiday_action, "a holiday"
    else:
        action, label = day_rules.get("when_closed", "next_working_day"), "a closed day"
    if action == "skip":
        return None, f"skipped: {label}"
    step = -1 if action == "previous_working_day" else 1
    candidate = day
    for _ in range(MAX_SHIFT_DAYS):
        candidate += timedelta(days=step)
        if is_working_day(candidate, day_rules) and candidate not in holidays:
            return candidate, f"{label}, run {'moved to the previous working day' if step < 0 else 'moved to the next working day'}"
    return None, "skipped: no working day found"


def next_occurrence(config, after, holidays=None):
    """The next run time (UTC) strictly after ``after``.

    ``holidays`` is a set of ``date`` objects. Returns ``(datetime, info)`` where
    ``info`` describes a repeat, a shift or a skip for logs and previews.
    """
    zone = ZoneInfo(config["timezone"])
    holiday_rule = config.get("holiday") or {}
    holiday_action = holiday_rule.get("action", "skip") if holiday_rule.get("check") else "skip"
    holidays = holidays or frozenset()

    local_after = after.astimezone(zone)
    start = time.fromisoformat(config["time"])
    start_today = datetime.combine(local_after.date(), start, tzinfo=zone)
    interval = (config.get("repeat") or {}).get("interval_minutes", 0)
    if interval and local_after >= start_today:
        candidate = local_after + timedelta(minutes=interval)
        until = datetime.combine(local_after.date(), time.fromisoformat(config["repeat"].get("until", "20:00")), tzinfo=zone)
        if candidate.date() == local_after.date() and candidate <= until:
            return candidate.astimezone(UTC), {"repeat": True}

    # Today's start is still ahead of us when the local time is earlier than
    # it, so the calendar search must begin a day further back to include it.
    day = local_after.date() if local_after >= start_today else local_after.date() - timedelta(days=1)
    for _ in range(MAX_SEARCH_DAYS):
        day = calendar_next(config["rule"], day, config["day_rules"])
        resolved, reason = resolve_day(day, config["day_rules"], holidays, holiday_action)
        if resolved is not None:
            moment = datetime.combine(resolved, start, tzinfo=zone).astimezone(UTC)
            # An earlier-working-day shift can land on the day a previous run
            # already happened (back-to-back holidays): that date is spent.
            if moment > after:
                return moment, ({} if resolved == day else {"shifted_from": day.isoformat(), "reason": reason})
    raise ScheduleError("No run date could be found for this schedule within the next two years.")


def occurrences(config, start, count=10, holidays=None):
    """Up to ``count`` upcoming runs for previews and the dashboard."""
    results, cursor = [], start
    for _ in range(count):
        moment, info = next_occurrence(config, cursor, holidays)
        cursor = moment
        results.append({"at": moment, "info": info})
    return results


def report_date_for(config, moment):
    """The business date a run reports for: the local calendar date plus the offset."""
    day = moment.astimezone(ZoneInfo(config["timezone"])).date()
    return day + timedelta(days=config.get("report_offset", 0))


def _month_list(months):
    if len(months) == 12:
        return "of every month"
    names = [MONTHS[index - 1][:3] for index in months]
    return "of " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " & " + names[-1])


def describe(config):
    """A one-line summary such as ``Monthly · last day of every month · 18:30``."""
    rule = config["rule"]
    frequency = rule.get("frequency", "daily")
    days = rule.get("interval_days", 1)
    text = {
        "daily": "Every day",
        "weekly": f"Every {WEEKDAYS[rule.get('weekday', BANK_WEEKDAY)]}",
        "fortnightly": f"Every other {WEEKDAYS[rule.get('weekday', BANK_WEEKDAY)]}",
        "interval": f"Every {days} day{'s' if days > 1 else ''}",
    }.get(frequency)
    if text is None:
        month_day = rule.get("month_day", "end")
        if month_day == "nth_weekday":
            nth = rule.get("nth_weekday", {})
            index = nth.get("index", 1)
            position = "Last" if index == -1 else ["", "First", "Second", "Third", "Fourth", "Fifth"][min(5, index)]
            label = f"{position} {WEEKDAYS[nth.get('weekday', BANK_WEEKDAY)]}"
        else:
            label = {"start": "1st day", "end": "Last day", "last_working_day": "Last working day",
                     "first_working_day": "First working day"}.get(month_day, f"Day {month_day}")
        text = f"{label} {_month_list(rule['months'])}"
    return f"{FREQUENCIES[frequency]} · {text} · {config['time']}"
