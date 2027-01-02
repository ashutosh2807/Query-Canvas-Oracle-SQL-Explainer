from contextlib import nullcontext
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from .groups import advance, group_config, resume_group_run, save_group, start_group_run
from .holidays import lookup
from .models import Flow, FlowRun, FlowSchedule, FlowStepRun, HolidayCalendar, JobGroup, JobGroupRun
from .oracle import OracleOperationError
from .scheduling import (
    FREQUENCIES, ScheduleError, bank_default, day_kind, default_config, describe, is_working_day, next_occurrence,
    occurrences, validate_config, validate_day_rules, validate_rule,
)
from .schedule_views import calendar_marks
from .services import enqueue, group_schedule_due, iso, plan_retry, publish, retry_due, schedule_config, schedule_due
from .worker import claim_next, process_run
from .test_runtime import OracleSession

User = get_user_model()
KOLKATA = "Asia/Kolkata"
PROFILES = {"testprofile": {"test_available": True}}


def oracle_session(test, session):
    """Route worker Oracle connections to the fixture session for one test."""
    patcher = patch("etl.worker.open_oracle", return_value=nullcontext(session))
    patcher.start()
    test.addCleanup(patcher.stop)


def configured_profiles(test):
    patcher = patch("etl.views.oracle_profiles", return_value=PROFILES)
    patcher.start()
    test.addCleanup(patcher.stop)


def moment(day, clock="06:00", zone=KOLKATA):
    from zoneinfo import ZoneInfo

    return datetime.combine(day, time.fromisoformat(clock), tzinfo=ZoneInfo(zone)).astimezone(UTC)


def local(value, zone=KOLKATA):
    from zoneinfo import ZoneInfo

    return value.astimezone(ZoneInfo(zone))


def config(frequency, **over):
    cfg = default_config()
    cfg["rule"] = validate_rule({**bank_default(frequency), **over.pop("rule_over", {})})
    cfg.update(over)
    return cfg


class CalendarEngineTests(TestCase):
    def test_bank_defaults_land_on_the_dates_a_bank_uses(self):
        after = moment(date(2027, 1, 10))
        expect = {
            "yearly": date(2027, 3, 31), "half_yearly": date(2027, 3, 31), "quarterly": date(2027, 3, 31),
            "monthly": date(2027, 2, 1), "weekly": date(2027, 1, 15), "fortnightly": date(2027, 1, 22),
            "daily": date(2027, 1, 11), "interval": date(2027, 1, 11),
        }
        for frequency, expected in expect.items():
            with self.subTest(frequency=frequency):
                run, _ = next_occurrence(config(frequency), after)
                self.assertEqual(local(run).date(), expected)

    def test_yearly_is_the_last_day_of_march_every_year(self):
        cursor, years = moment(date(2027, 4, 1)), []
        for _ in range(5):
            cursor, _ = next_occurrence(config("yearly"), cursor)
            years.append(local(cursor).date())
        self.assertEqual([d.strftime("%d %b") for d in years], ["31 Mar", "31 Mar", "01 Apr", "31 Mar", "31 Mar"])
        self.assertEqual([d.year for d in years], [2028, 2029, 2030, 2031, 2032])
        # 2030 ends on a Sunday: the run moves to Monday but the calendar date stays 31 March.
        self.assertEqual(years[2].isoformat(), "2030-04-01")

    def test_quarterly_half_yearly_and_monthly_use_the_last_day(self):
        cursor, seen = moment(date(2027, 1, 10)), []
        for _ in range(4):
            cursor, _ = next_occurrence(config("quarterly"), cursor)
            seen.append(local(cursor).date().isoformat())
        self.assertEqual(seen, ["2027-03-31", "2027-06-30", "2027-09-30", "2027-12-31"])
        cursor = moment(date(2027, 1, 10))
        halves = []
        for _ in range(3):
            cursor, _ = next_occurrence(config("half_yearly"), cursor)
            halves.append(local(cursor).date().isoformat())
        self.assertEqual(halves, ["2027-03-31", "2027-09-30", "2028-03-31"])

    def test_month_end_shifts_to_the_next_working_day_when_it_is_closed(self):
        # 31 January 2027 is a Sunday and the month end, so the run moves to Monday.
        run, info = next_occurrence(config("monthly"), moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 2, 1))
        self.assertEqual(info["shifted_from"], "2027-01-31")

    def test_back_to_back_holidays_never_repeat_a_spent_run_day(self):
        # 30 and 31 March 2027 are both holidays: the month-end job runs once, on Monday 29 March.
        holidays = {date(2027, 3, 30), date(2027, 3, 31)}
        cfg = config("monthly", holiday={"check": True, "table": "X.HOLIDAYS", "profile": "p", "action": "previous_working_day"},
                     day_rules={"weekdays": [0, 1, 2, 3, 4], "working_saturday": False, "when_closed": "previous_working_day"})
        rows = occurrences(cfg, moment(date(2027, 3, 1)), 3, holidays)
        seen = [local(row["at"]).date().isoformat() for row in rows]
        self.assertEqual(seen[:2], ["2027-03-29", "2027-04-30"])
        self.assertEqual(len(set(seen)), 3)
        self.assertEqual(rows[0]["info"]["shifted_from"], "2027-03-31")

    def test_last_working_day_of_the_month_ignores_holidays_for_the_calendar(self):
        rule = config("monthly", rule_over={"month_day": "last_working_day"})
        run, _ = next_occurrence(rule, moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 1, 30))  # the fifth Saturday is a working Saturday
        run, _ = next_occurrence(rule, moment(date(2027, 1, 30), "07:00"))
        # February 2027 ends Sunday 28; Saturday 27 is the fourth Saturday, so Friday 26 is the last working day.
        self.assertEqual(local(run).date(), date(2027, 2, 26))

    def test_any_date_of_any_month_or_year_can_be_chosen(self):
        run, _ = next_occurrence(config("monthly", rule_over={"month_day": 15}), moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 1, 15))
        run, _ = next_occurrence(config("yearly", rule_over={"month_day": 5, "months": [8]}), moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 8, 5))
        run, _ = next_occurrence(config("quarterly", rule_over={"month_day": 1}), moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 3, 1))  # March is the next quarter month
        run, _ = next_occurrence(config("monthly", rule_over={"month_day": 31, "months": [2]}), moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 3, 1))  # day 31 clamps to 28 Feb, a Sunday

    def test_nth_weekday_of_the_month(self):
        rule = {"month_day": "nth_weekday", "months": [3], "nth_weekday": {"index": -1, "weekday": 4}}
        run, _ = next_occurrence(config("yearly", rule_over=rule), moment(date(2027, 1, 10)))
        self.assertEqual(local(run).date(), date(2027, 3, 26))
        self.assertIn("Last Friday", describe(config("yearly", rule_over=rule)))

    def test_fortnightly_alternates_weeks_from_its_anchor(self):
        cfg = config("fortnightly", rule_over={"anchor_date": "2027-01-08"})
        cursor, fridays = moment(date(2027, 1, 8), "07:00"), []
        for _ in range(3):
            cursor, _ = next_occurrence(cfg, cursor)
            fridays.append(local(cursor).date().isoformat())
        self.assertEqual(fridays, ["2027-01-22", "2027-02-05", "2027-02-19"])

    def test_working_saturday_rules(self):
        rules = validate_day_rules({"weekdays": [0, 1, 2, 3, 4], "working_saturday": True, "working_saturday_ords": [1, 3, 5]})
        january = date(2027, 1, 2)  # first Saturday
        self.assertTrue(is_working_day(january, rules))
        self.assertFalse(is_working_day(date(2027, 1, 9), rules))  # second Saturday
        self.assertFalse(is_working_day(date(2027, 1, 3), rules))  # Sunday
        self.assertEqual(day_kind(january, rules), "working_saturday")
        self.assertEqual(day_kind(date(2027, 1, 9), rules), "saturday")
        self.assertEqual(day_kind(date(2027, 1, 3), rules), "sunday")
        every_saturday = validate_day_rules({"weekdays": [5], "working_saturday": False, "working_saturday_ords": []})
        self.assertTrue(is_working_day(date(2027, 1, 9), every_saturday))
        self.assertEqual(day_kind(date(2027, 1, 9), every_saturday), "saturday")

    def test_closed_day_policy_skip_leaves_the_run_out(self):
        cfg = config("weekly", day_rules=validate_day_rules({"when_closed": "skip"}), holiday={"check": False})
        holiday = {date(2027, 1, 15)}
        run, info = next_occurrence(cfg, moment(date(2027, 1, 10)), holiday)
        self.assertEqual(local(run).date(), date(2027, 1, 22))
        self.assertEqual(info, {})

    def test_holiday_policies(self):
        holiday = frozenset([date(2027, 3, 31)])
        for action, expected in (("skip", date(2028, 3, 31)), ("next_working_day", date(2027, 4, 1)),
                                 ("previous_working_day", date(2027, 3, 30))):
            with self.subTest(action=action):
                cfg = config("yearly", holiday={"check": True, "table": "H.M", "date_column": "HOLIDAY_DATE",
                                               "description_column": "DESCRIPTION", "action": action})
                run, info = next_occurrence(cfg, moment(date(2027, 1, 10)), holiday)
                self.assertEqual(local(run).date(), expected)
                if action == "skip":
                    self.assertIn("holiday", info) if info else None
                else:
                    self.assertEqual(info["shifted_from"], "2027-03-31")

    def test_intraday_repeat_runs_every_interval_until_the_end_time(self):
        cfg = config("daily", time="06:00", repeat={"interval_minutes": 60, "until": "08:00"})
        times, cursor = [], moment(date(2027, 1, 11), "05:00")
        for _ in range(4):
            cursor, info = next_occurrence(cfg, cursor)
            times.append(local(cursor).strftime("%d %H:%M"))
        self.assertEqual(times, ["11 06:00", "11 07:00", "11 08:00", "12 06:00"])

    def test_describe_reads_naturally(self):
        self.assertEqual(describe(config("yearly")), "Yearly · Last day of Mar · 06:00")
        self.assertEqual(describe(config("weekly")), "Weekly · Every Friday · 06:00")
        self.assertEqual(describe(config("monthly")), "Monthly · Last day of every month · 06:00")
        self.assertEqual(describe(config("quarterly")), "Quarterly · Last day of Mar, Jun, Sep & Dec · 06:00")

    def test_validation_rejects_nonsense(self):
        for bad in ({"frequency": "sometimes"}, {"frequency": "weekly", "weekday": 9},
                    {"frequency": "monthly", "month_day": 0}, {"frequency": "yearly", "months": []},
                    {"frequency": "monthly", "month_day": "nth_weekday", "nth_weekday": {"index": 0}}):
            with self.subTest(rule=bad), self.assertRaises(ScheduleError):
                validate_rule(bad)
        with self.assertRaises(ScheduleError):
            validate_day_rules({"weekdays": [7]})
        with self.assertRaises(ScheduleError):
            validate_config({"holiday": {"check": True, "table": ""}})
        with self.assertRaises(ScheduleError):
            validate_config({"repeat": {"interval_minutes": 1}})
        with self.assertRaises(ScheduleError):
            validate_config({"retry": {"attempts": 0}})
        with self.assertRaises(ScheduleError):
            validate_config({"timezone": "Mars/Olympus"})


class ScheduleFiringTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("etl-admin", password="example")
        self.client.force_login(self.user)
        self.db = OracleSession()
        oracle_session(self, self.db)
        configured_profiles(self)

    def publish(self, name="Import", sql="UPDATE load_target SET flag = 1 WHERE d = :d"):
        definition = {
            "parameters": [{"name": "p_repdt", "type": "date", "mode": "in"}, {"name": "total", "type": "number", "mode": "out"}],
            "steps": [{"id": "load", "kind": "update", "sql": sql, "binds": {"d": "p_repdt"}, "output": "total"}],
        }
        return publish(self.user, name, "testprofile", definition)

    def schedule(self, revision, frequency, next_at, **parts):
        cfg = config(frequency)
        return FlowSchedule.objects.create(
            flow=revision.flow, revision=revision, edited_by=self.user, time=time.fromisoformat(cfg["time"]),
            timezone=KOLKATA, enabled=True, rule=cfg["rule"],
            options={key: cfg[key] for key in ("day_rules", "holiday", "repeat", "retry")},
            next_occurrence_at=next_at,
        )

    def test_legacy_daily_schedule_still_fires_daily(self):
        revision = self.publish()
        now = moment(date(2027, 1, 12), "03:00")
        schedule = FlowSchedule.objects.create(
            flow=revision.flow, edited_by=self.user, time=time(1), timezone=KOLKATA, enabled=True, report_offset=-1,
            next_occurrence_at=now - timedelta(hours=2),
        )
        self.assertEqual(schedule_due(now), 1)
        self.assertEqual(schedule_due(now), 0)
        runs = list(FlowRun.objects.filter(schedule=schedule).order_by("scheduled_for"))
        self.assertEqual([r.report_date for r in runs], [date(2027, 1, 11)])
        self.assertEqual(schedule_config(FlowSchedule.objects.get(pk=schedule.pk))["rule"], {"frequency": "daily"})

    def test_yearly_schedule_fires_once_and_waits_a_year(self):
        revision = self.publish()
        now = moment(date(2027, 3, 31), "07:00")
        schedule = self.schedule(revision, "yearly", now - timedelta(hours=1))
        self.assertEqual(schedule_due(now), 1)
        self.assertEqual(schedule_due(now), 0)
        schedule.refresh_from_db()
        self.assertEqual(local(schedule.next_occurrence_at).date(), date(2028, 3, 31))
        run = FlowRun.objects.get(schedule=schedule)
        self.assertEqual(run.report_date, date(2027, 3, 31))

    def test_business_date_is_the_calendar_date_when_a_closed_day_shifts_the_run(self):
        revision = self.publish()
        # 28 February 2027 (month end) is a Sunday: the run happens on 1 March for the February month end.
        now = moment(date(2027, 3, 1), "07:00")
        schedule = self.schedule(revision, "monthly", moment(date(2027, 3, 1), "06:00"))
        schedule.next_info = {"shifted_from": "2027-02-28", "reason": "a closed day, run moved to the next working day"}
        schedule.save()
        self.assertEqual(schedule_due(now), 1)
        run = FlowRun.objects.get(schedule=schedule)
        self.assertEqual(run.report_date, date(2027, 2, 28))
        self.assertEqual(local(run.scheduled_for).date(), date(2027, 3, 1))

    def test_schedule_edit_endpoint_accepts_the_new_rule_and_the_old_payload(self):
        revision = self.publish()
        url = f"/flow-manager/api/flows/{revision.flow_id}/schedule/"
        new = {"enabled": True, "time": "18:30", "timezone": KOLKATA, "report_offset": 0, "inputs": {},
               "rule": {"frequency": "weekly", "weekday": 4}, "revision": revision.number,
               "retry": {"attempts": 3, "interval_minutes": 10}}
        response = self.client.post(url, new, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()["schedule"]
        self.assertEqual((body["rule"]["frequency"], body["time"], body["retry"]["attempts"]), ("weekly", "18:30", 3))
        self.assertEqual(local(FlowSchedule.objects.get(flow_id=revision.flow_id).next_occurrence_at).weekday(), 4)
        old = {"enabled": True, "time": "02:00", "timezone": KOLKATA, "report_offset": -1, "inputs": {}}
        response = self.client.post(url, old, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        # The former daily-only payload keeps its meaning: no rule means every day.
        self.assertEqual(response.json()["schedule"]["rule"]["frequency"], "daily")
        bad = dict(new, rule={"frequency": "weekly", "weekday": 12})
        self.assertEqual(self.client.post(url, bad, content_type="application/json").status_code, 400)

    def test_preview_lists_upcoming_runs(self):
        response = self.client.post("/flow-manager/api/schedules/preview/", {
            "time": "18:30", "timezone": KOLKATA, "rule": {"frequency": "weekly", "weekday": 4},
            "day_rules": {"weekdays": [0, 1, 2, 3, 4], "when_closed": "next_working_day"},
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(len(body["occurrences"]), 12)
        self.assertEqual(body["description"], "Weekly · Every Friday · 18:30")
        self.assertEqual({row["weekday"] for row in body["occurrences"]}, {"Friday"})
        self.assertEqual(self.client.post("/flow-manager/api/schedules/preview/", {"rule": {"frequency": "nope"}},
                                         content_type="application/json").status_code, 400)

    def test_run_now_uses_the_saved_inputs_and_offset(self):
        revision = self.publish()
        FlowSchedule.objects.create(
            flow=revision.flow, edited_by=self.user, time=time(6), timezone=KOLKATA, enabled=True, report_offset=-1,
            inputs={}, rule={"frequency": "daily"},
        )
        response = self.client.post(f"/flow-manager/api/flows/{revision.flow_id}/schedule/run/", {}, content_type="application/json")
        self.assertEqual(response.status_code, 202, response.content)
        run = FlowRun.objects.get(pk=response.json()["id"])
        self.assertEqual(run.report_date, timezone.localdate() - timedelta(days=1))


class RetryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("etl-admin", password="example")
        self.db = OracleSession()
        oracle_session(self, self.db)

    def publish(self, sql):
        definition = {
            "parameters": [{"name": "p_repdt", "type": "date", "mode": "in"}],
            "steps": [{"id": "first", "kind": "select", "sql": "SELECT 1 FROM dual"},
                      {"id": "boom", "kind": "update", "sql": sql}],
        }
        return publish(self.user, "Retry", "testprofile", definition)

    def schedule_for(self, revision, attempts):
        cfg = default_config()
        cfg["retry"]["attempts"] = attempts
        cfg["retry"]["interval_minutes"] = 5
        return FlowSchedule.objects.create(
            flow=revision.flow, revision=revision, edited_by=self.user, time=time(6), timezone=KOLKATA,
            enabled=True, rule={"frequency": "daily"}, next_occurrence_at=moment(date(2027, 1, 11)),
            options={"retry": cfg["retry"]},
        )

    def fail_run(self, revision, schedule):
        run = enqueue(revision, date(2027, 1, 11), {}, self.user, schedule=schedule, scheduled_for=moment(date(2027, 1, 11)))
        claim_next()
        process_run(run.id)
        return FlowRun.objects.get(pk=run.pk)

    def test_failed_step_is_recorded_on_the_run(self):
        revision = self.publish("UPDATE t SET a = 1 WHERE b = 'FAIL_ME'")
        run = self.fail_run(revision, self.schedule_for(revision, 1))
        self.assertEqual(run.status, FlowRun.Status.FAILED)
        self.assertEqual((run.failure["step_id"], run.failure["title"], run.failure["index"], run.failure["total"]),
                         ("boom", "boom", 2, 2))
        self.assertIn("Oracle execution failed", run.failure["error"])
        self.assertEqual(run.attempt, 1)

    def test_retries_queue_until_the_tries_run_out_then_flag_a_manual_run(self):
        revision = self.publish("UPDATE t SET a = 1 WHERE b = 'FAIL_ME'")
        schedule = self.schedule_for(revision, 3)
        first = self.fail_run(revision, schedule)
        schedule.refresh_from_db()
        self.assertEqual(schedule.pending_retry["attempt"], 2)
        self.assertIn("Retrying", schedule.warning)
        self.assertEqual(retry_due(timezone.now()), 0)  # the five-minute wait has not passed
        now = timezone.now() + timedelta(minutes=6)
        self.assertEqual(retry_due(now), 1)
        schedule.refresh_from_db()
        self.assertEqual(schedule.pending_retry, {})
        second = FlowRun.objects.filter(retry_of=first).get()
        self.assertEqual((second.attempt, second.status, second.report_date), (2, FlowRun.Status.QUEUED, date(2027, 1, 11)))
        claim_next()
        process_run(second.id)
        plan_retry(second.id)
        self.assertEqual(retry_due(now), 1)
        third = FlowRun.objects.filter(retry_of=second).get()
        self.assertEqual(third.attempt, 3)
        claim_next()
        process_run(third.id)
        schedule.refresh_from_db()
        self.assertEqual(schedule.pending_retry, {})
        self.assertIn("needs a manual run", schedule.warning)
        self.assertEqual(retry_due(now + timedelta(hours=1)), 0)

    def test_a_successful_retry_clears_the_warning(self):
        revision = self.publish("UPDATE t SET a = 1")
        schedule = self.schedule_for(revision, 2)
        run = enqueue(revision, date(2027, 1, 11), {}, self.user, schedule=schedule, scheduled_for=moment(date(2027, 1, 11)))
        schedule.pending_retry, schedule.warning = {"run": str(run.id), "due_at": iso(timezone.now())}, "Try 1 of 2 failed."
        schedule.save()
        claim_next()
        process_run(run.id)
        schedule.refresh_from_db()
        self.assertEqual((schedule.pending_retry, schedule.warning), ({}, ""))

    def test_a_later_success_makes_the_retry_unnecessary(self):
        revision = self.publish("UPDATE t SET a = 1 WHERE b = 'FAIL_ME'")
        schedule = self.schedule_for(revision, 2)
        first = self.fail_run(revision, schedule)
        later = FlowRun.objects.create(
            flow=revision.flow, revision=revision, requested_by=self.user, report_date=first.report_date,
            input_hash="x", status=FlowRun.Status.SUCCEEDED, finished_at=timezone.now(),
        )
        self.assertEqual(retry_due(timezone.now() + timedelta(minutes=6)), 0)
        schedule.refresh_from_db()
        self.assertEqual(schedule.pending_retry, {})


class JobGroupTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("etl-admin", password="example")
        self.client.force_login(self.user)
        self.db = OracleSession()
        oracle_session(self, self.db)
        configured_profiles(self)

    def publish(self, name, sql="UPDATE t SET a = 1"):
        definition = {
            "parameters": [{"name": "p_repdt", "type": "date", "mode": "in"}],
            "steps": [{"id": "load", "kind": "update", "sql": sql}],
        }
        return publish(self.user, name, "testprofile", definition)

    def drain(self):
        """Claim and finish queued runs, then let groups advance, until quiet."""
        for _ in range(40):
            advance()
            run = claim_next()
            if run is None:
                break
            process_run(run.id)
            advance()
        advance()

    def test_group_runs_its_jobs_one_after_another_in_order(self):
        revisions = [self.publish(f"Step {index}") for index in (1, 2, 3)]
        group = save_group(self.user, {"name": "EOD", "items": [{"flow": str(r.flow_id)} for r in reversed(revisions)]})
        self.assertEqual([item.flow.name for item in group.items.all()], ["Step 3", "Step 2", "Step 1"])
        start_group_run(group, self.user, report_date=date(2027, 1, 11))
        advance()
        # Only the first job is queued until it finishes.
        self.assertEqual(FlowRun.objects.filter(parent__isnull=True).count(), 1)
        self.drain()
        run = JobGroupRun.objects.get(group=group)
        self.assertEqual(run.status, FlowRun.Status.SUCCEEDED)
        self.assertEqual([item.status for item in run.items.all()], ["succeeded"] * 3)
        runs = [item.runs.get() for item in run.items.all()]
        self.assertEqual([run.revision.name for run in runs], ["Step 3", "Step 2", "Step 1"])
        self.assertEqual({run.report_date for run in runs}, {date(2027, 1, 11)})
        # One job at a time: each job was queued only after the one before it had finished.
        for earlier, later in zip(runs, runs[1:]):
            self.assertLessEqual(earlier.finished_at, later.created_at)

    def test_a_group_with_run_history_stays_for_audit(self):
        good = self.publish("Good")
        group = save_group(self.user, {"name": "Audited", "items": [{"flow": str(good.flow_id)}]})
        start_group_run(group, self.user, report_date=date(2027, 1, 11))
        self.drain()
        response = self.client.post(f"/flow-manager/api/groups/{group.id}/delete/", {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("cannot be deleted", response.json()["error"])
        self.assertTrue(JobGroup.objects.filter(pk=group.pk).exists())
        self.assertTrue(FlowRun.objects.get(group_item__isnull=False).failure == {})  # the succeeded run has no failure summary

    def test_a_failed_job_stops_the_group_and_the_rest_are_skipped(self):
        good, bad, later = self.publish("Good"), self.publish("Bad", "UPDATE t SET a = 1 WHERE b = 'FAIL_ME'"), self.publish("Later")
        group = save_group(self.user, {"name": "EOD", "items": [
            {"flow": str(good.flow_id)}, {"flow": str(bad.flow_id)}, {"flow": str(later.flow_id)},
        ]})
        start_group_run(group, self.user, report_date=date(2027, 1, 11))
        self.drain()
        run = JobGroupRun.objects.get(group=group)
        self.assertEqual(run.status, FlowRun.Status.FAILED)
        self.assertEqual([item.status for item in run.items.all()], ["succeeded", "failed", "skipped"])
        self.assertIn("Bad failed", run.error)
        self.assertFalse(FlowRun.objects.filter(flow=later.flow).exists())

    def test_continue_policy_runs_every_job_and_still_reports_failure(self):
        bad, good = self.publish("Bad", "UPDATE t SET a = 1 WHERE b = 'FAIL_ME'"), self.publish("Good")
        group = save_group(self.user, {"name": "Reporting", "on_failure": "continue",
                                      "items": [{"flow": str(bad.flow_id)}, {"flow": str(good.flow_id)}]})
        start_group_run(group, self.user, report_date=date(2027, 1, 11))
        self.drain()
        run = JobGroupRun.objects.get(group=group)
        self.assertEqual(run.status, FlowRun.Status.FAILED)
        self.assertEqual([item.status for item in run.items.all()], ["failed", "succeeded"])
        self.assertEqual(FlowRun.objects.filter(flow=good.flow, status=FlowRun.Status.SUCCEEDED).count(), 1)

    def test_resume_continues_from_the_first_unfinished_job(self):
        good, bad, later = self.publish("Good"), self.publish("Bad", "UPDATE t SET a = 1 WHERE b = 'FAIL_ME'"), self.publish("Later")
        group = save_group(self.user, {"name": "EOD", "items": [
            {"flow": str(good.flow_id)}, {"flow": str(bad.flow_id)}, {"flow": str(later.flow_id)},
        ]})
        start_group_run(group, self.user, report_date=date(2027, 1, 11))
        self.drain()
        original = JobGroupRun.objects.get(group=group)
        resumed = resume_group_run(original, self.user)
        self.assertEqual((resumed.trigger, resumed.resumed_at_order, resumed.report_date), ("resume", 2, date(2027, 1, 11)))
        self.assertEqual([item.flow.name for item in resumed.items.all()], ["Bad", "Later"])
        # Fix the failing job's definition before the resumed run so it can finish.
        publish(self.user, "Bad", "testprofile", {"parameters": [{"name": "p_repdt", "type": "date", "mode": "in"}],
                                                 "steps": [{"id": "load", "kind": "update", "sql": "UPDATE t SET a = 2"}]}, flow=bad.flow)
        self.drain()
        resumed.refresh_from_db()
        self.assertEqual(resumed.status, FlowRun.Status.SUCCEEDED)
        with self.assertRaises(ValueError):
            resume_group_run(resumed, self.user)

    def test_group_schedule_fires_like_a_job(self):
        revision = self.publish("Daily")
        group = save_group(self.user, {"name": "EOD", "items": [{"flow": str(revision.flow_id)}]})
        group.schedule = {**group_config(group), "time": "06:00", "rule": {"frequency": "weekly", "weekday": 4}}
        group.enabled = True
        group.next_occurrence_at = moment(date(2027, 1, 15))
        group.save()
        now = moment(date(2027, 1, 15), "07:00")
        self.assertEqual(group_schedule_due(now), 1)
        self.assertEqual(group_schedule_due(now), 0)
        group.refresh_from_db()
        self.assertEqual(group.next_occurrence_at, moment(date(2027, 1, 22)))
        run = JobGroupRun.objects.get(group=group)
        self.assertEqual((run.trigger, run.report_date, run.status), ("scheduled", date(2027, 1, 15), FlowRun.Status.QUEUED))

    def test_group_schedule_endpoint_and_validation(self):
        revision = self.publish("Daily")
        group = save_group(self.user, {"name": "EOD", "items": [{"flow": str(revision.flow_id)}]})
        response = self.client.post(f"/flow-manager/api/groups/{group.pk}/schedule/", {
            "enabled": True, "time": "18:00", "timezone": KOLKATA,
            "rule": {"frequency": "monthly", "month_day": "last_working_day", "months": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]},
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        # January's last working day is Saturday 30 January, the fifth Saturday.
        self.assertEqual(local(JobGroup.objects.get(pk=group.pk).next_occurrence_at).date(), date(2027, 1, 30))
        self.assertEqual(self.client.post(f"/flow-manager/api/groups/{group.pk}/schedule/", {
            "enabled": True, "time": "18:00", "rule": {"frequency": "weekly", "weekday": 42},
        }, content_type="application/json").status_code, 400)

    def test_board_and_group_api(self):
        revision = self.publish("Daily")
        response = self.client.get("/flow-manager/groups/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "etlBoardData")
        listing = self.client.get("/flow-manager/api/groups/").json()
        self.assertEqual([flow["name"] for flow in listing["flows"]], ["Daily"])
        self.assertEqual(listing["grouped"], [])
        created = self.client.post("/flow-manager/api/groups/", {"name": "Nightly", "items": [{"flow": str(revision.flow_id)}]},
                                   content_type="application/json")
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["items"][0]["order"], 1)
        duplicate = self.client.post("/flow-manager/api/groups/", {"name": "Nightly", "items": []}, content_type="application/json")
        self.assertEqual(duplicate.status_code, 400)
        order = self.client.post(f"/flow-manager/api/groups/{created.json()['id']}/edit/", {
            "name": "Nightly", "items": [{"flow": str(revision.flow_id), "note": "second"}], "updated_at": created.json()["updated_at"],
        }, content_type="application/json")
        self.assertEqual(order.status_code, 200, order.content)
        self.assertEqual(order.json()["items"][0]["note"], "second")

    def test_cancel_stops_the_running_group(self):
        revision = self.publish("Daily")
        group = save_group(self.user, {"name": "EOD", "items": [{"flow": str(revision.flow_id)}]})
        start_group_run(group, self.user, report_date=date(2027, 1, 11))
        advance()
        run = JobGroupRun.objects.get(group=group)
        response = self.client.post(f"/flow-manager/api/group-runs/{run.pk}/cancel/", {}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], FlowRun.Status.CANCELLED)
        self.assertEqual(FlowRun.objects.get(group_item__isnull=False).status, FlowRun.Status.CANCELLED)
        self.assertEqual(self.client.get(f"/flow-manager/group-runs/{run.pk}/").status_code, 200)

    def test_group_run_page_and_resume_endpoint(self):
        revision = self.publish("Daily")
        group = save_group(self.user, {"name": "EOD", "items": [{"flow": str(revision.flow_id)}]})
        run = start_group_run(group, self.user, report_date=date(2027, 1, 11))
        page = self.client.get(f"/flow-manager/group-runs/{run.pk}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "etlGroupRunData")
        status = self.client.get(f"/flow-manager/api/group-runs/{run.pk}/").json()
        self.assertEqual((status["group_name"], status["active"]), ("EOD", True))
        resume = self.client.post(f"/flow-manager/api/group-runs/{run.pk}/resume/", {}, content_type="application/json")
        self.assertEqual(resume.status_code, 400)


class OrderAndOverviewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("etl-admin", password="example")
        self.client.force_login(self.user)

    def publish(self, name):
        definition = {"parameters": [{"name": "p_repdt", "type": "date", "mode": "in"}],
                      "steps": [{"id": "load", "kind": "update", "sql": "UPDATE t SET a = 1"}]}
        return publish(self.user, name, "testprofile", definition)

    def test_job_order_decides_which_queued_run_is_claimed_first(self):
        first, second = self.publish("A first"), self.publish("B second")
        later = enqueue(second, date(2027, 1, 11), {}, self.user)
        earlier = enqueue(first, date(2027, 1, 11), {}, self.user)
        FlowRun.objects.filter(pk=earlier.pk).update(created_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(claim_next().id, earlier.pk)  # queue order wins when priorities tie
        response = self.client.post("/flow-manager/api/jobs/priorities/", {"jobs": [
            {"id": str(second.flow_id), "priority": 1}, {"id": str(first.flow_id), "priority": 900},
        ]}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((Flow.objects.get(pk=second.flow_id).priority, Flow.objects.get(pk=first.flow_id).priority), (1, 900))
        FlowRun.objects.filter(pk__in=[later.pk, earlier.pk]).update(status=FlowRun.Status.SUCCEEDED)
        low = enqueue(second, date(2027, 1, 12), {}, self.user)
        high = enqueue(first, date(2027, 1, 12), {}, self.user)
        FlowRun.objects.filter(pk=low.pk).update(created_at=timezone.now() + timedelta(seconds=1))
        self.assertEqual(claim_next().id, low.pk)
        self.assertEqual(self.client.post("/flow-manager/api/jobs/priorities/", {"jobs": [{"id": str(first.flow_id), "priority": 0}]},
                                         content_type="application/json").status_code, 400)

    def test_group_order_decides_which_due_group_is_served_first(self):
        low, high = self.publish("Low order"), self.publish("High order")
        save_group(self.user, {"name": "Later group", "priority": 50, "items": [{"flow": str(high.flow_id)}]})
        save_group(self.user, {"name": "First group", "priority": 10, "items": [{"flow": str(low.flow_id)}]})
        JobGroup.objects.update(enabled=True, next_occurrence_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(group_schedule_due(timezone.now()), 2)
        advance()
        self.assertEqual(claim_next().flow_id, low.flow_id)

    def test_calendar_counts_each_job_once_per_planned_day(self):
        revision = self.publish("Calendar")
        FlowSchedule.objects.create(
            flow=revision.flow, revision=revision, edited_by=self.user, time=time(6), timezone=KOLKATA, enabled=True,
            rule={"frequency": "daily"}, next_occurrence_at=moment(date(2027, 1, 11)),
            options={"repeat": {"interval_minutes": 120, "until": "12:00"}},
        )
        marks = calendar_marks(2027, 1)
        working = [day for day in range(1, 32) if is_working_day(date(2027, 1, day), default_config()["day_rules"])]
        # Intraday repeats still count as one planned job for the day.
        self.assertEqual(sorted(marks), [date(2027, 1, day).isoformat() for day in working])
        self.assertEqual(set(marks.values()), {1})
        # A short month is searched to its own last day, not to day 31.
        june = calendar_marks(2031, 6)
        working_june = [date(2031, 6, day).isoformat() for day in range(1, 31) if is_working_day(date(2031, 6, day), default_config()["day_rules"])]
        self.assertEqual(sorted(june), working_june)

    def test_overview_reports_runs_failures_and_upcoming_runs(self):
        revision = self.publish("Overview")
        schedule = FlowSchedule.objects.create(
            flow=revision.flow, revision=revision, edited_by=self.user, time=time(6), timezone=KOLKATA, enabled=True,
            rule={"frequency": "weekly", "weekday": 4}, next_occurrence_at=moment(date(2027, 1, 15)),
        )
        ok = FlowRun.objects.create(
            flow=revision.flow, revision=revision, requested_by=self.user, report_date=date(2027, 1, 11), input_hash="a",
            status=FlowRun.Status.SUCCEEDED, runtime_ms=1200, finished_at=timezone.now(),
        )
        bad = FlowRun.objects.create(
            flow=revision.flow, revision=revision, requested_by=self.user, report_date=date(2027, 1, 12), input_hash="b",
            status=FlowRun.Status.FAILED, error="Oracle execution failed", finished_at=timezone.now() + timedelta(seconds=1),
            failure={"step_id": "load", "title": "load", "error": "ORA-00942"},
        )
        FlowStepRun.objects.create(run=bad, path="0", step_id="load", kind="update", title="load", status="failed",
                                   detail={"error": "ORA-00942: table or view does not exist"}, finished_at=timezone.now())
        data = self.client.get("/flow-manager/api/overview/?days=7").json()
        self.assertEqual(data["kpis"]["jobs"], 1)
        self.assertEqual((data["kpis"]["succeeded"], data["kpis"]["failed"], data["kpis"]["success_rate"]), (1, 1, 50.0))
        self.assertEqual(data["kpis"]["needs_manual"], 1)
        self.assertEqual(len(data["per_day"]), 7)
        self.assertEqual(data["hotspots"][0]["step_id"], "load")
        self.assertIn("ORA-00942", data["hotspots"][0]["error"])
        self.assertEqual(data["runtime"]["flows"][0]["name"], "Overview")
        self.assertEqual(data["upcoming"][0]["local_date"], "2027-01-15")
        job = data["jobs"][0]
        self.assertEqual((job["needs_manual"], job["last"]["failed_step"], job["frequency"]), (True, "load", "Weekly"))
        self.assertIn("Weekly", job["schedule"])
        self.assertEqual(self.client.get("/flow-manager/api/overview/?days=abc").status_code, 200)

    def test_dashboard_lists_jobs_with_their_schedule_summary(self):
        revision = self.publish("Scheduled")
        FlowSchedule.objects.create(
            flow=revision.flow, edited_by=self.user, time=time(18), timezone=KOLKATA, enabled=True,
            rule={"frequency": "yearly", "month_day": "end", "months": [3]}, next_occurrence_at=moment(date(2027, 3, 31)),
        )
        page = self.client.get("/flow-manager/?tab=flows")
        self.assertContains(page, "Yearly · Last day of Mar · 18:00")


class HolidayCacheTests(TestCase):
    def test_cache_is_read_without_oracle_and_degrades_to_a_warning(self):
        holiday = {"check": True, "table": "REPORTING.HOLIDAY_MASTER", "date_column": "HOLIDAY_DATE",
                  "description_column": "DESCRIPTION", "action": "skip", "profile": "testprofile"}
        dates, names, warning = lookup(holiday, "testprofile")
        self.assertEqual((dates, names), (frozenset(), {}))
        self.assertIn("not been read", warning)
        HolidayCalendar.objects.create(
            profile="testprofile", table="REPORTING.HOLIDAY_MASTER", date_column="HOLIDAY_DATE", description_column="DESCRIPTION",
            dates=["2027-03-31"], names={"2027-03-31": "Year end"}, window_start=date(2026, 12, 1), window_end=date(2028, 1, 31),
            fetched_at=timezone.now(),
        )
        dates, names, warning = lookup(holiday, "testprofile")
        self.assertEqual((dates, names["2027-03-31"], warning), (frozenset([date(2027, 3, 31)]), "Year end", ""))
        self.assertEqual(lookup({"check": False}, "testprofile"), (frozenset(), {}, ""))

    def test_refresh_records_an_unreadable_table(self):
        holiday = {"check": True, "table": "REPORTING.HOLIDAY_MASTER", "date_column": "HOLIDAY_DATE",
                   "description_column": "DESCRIPTION", "action": "skip", "profile": "testprofile"}
        dates, names, warning = lookup(holiday, "testprofile", refresh=True)
        self.assertTrue(warning)  # the failure is kept on the cache row, never hidden
        row = HolidayCalendar.objects.get()
        self.assertTrue(row.error)
