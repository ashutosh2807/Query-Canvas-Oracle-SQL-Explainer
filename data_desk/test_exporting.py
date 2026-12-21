import io
import json
from contextlib import nullcontext
from datetime import date, datetime
from decimal import Decimal
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from data_desk.exporting import plan_export, report_bind_names, run_export


class ReportExportTests(TestCase):
    def test_hiding_all_columns_refuses_to_publish_an_empty_report(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("REPORT_DATE",)]
        cursor.fetchmany.side_effect = [[(date(2026, 2, 1),)], [], [(date(2026, 2, 2),)], []]
        query = {"sql": "SELECT :p_repdt report_date FROM dual", "date_mode": "daily",
                 "start": "2026-02-01", "end": "2026-02-02", "include_report_date": False,
                 "format": "csv"}
        with TemporaryDirectory() as scratch:
            with self.assertRaisesRegex(ValueError, "no columns"):
                run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual(list(Path(scratch).iterdir()), [])

    def test_oracle_package_object_configuration_has_no_sql_escape_hatch(self):
        query = {"source_kind": "object", "object_owner": "finance", "object_name": "orders",
                 "format": "xlsx", "excel_method": "package"}
        self.assertEqual(plan_export({"queries": [query]}), ["report.xlsx"])
        for settings in (
            {"object_owner": "finance.orders"}, {"object_name": "orders@remote"},
            {"sql": "select * from dual"}, {"binds": {"date": "2026-01-01"}},
            {"date_mode": "daily"}, {"excel_method": "auto"}, {"format": "csv"},
            {"oracle_arguments": ["$sql"]}, {"excel_auto_filter": "false"},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                plan_export({"queries": [query | settings]})

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_oracle_package_uses_single_and_range_signatures_with_typed_dates(self):
        from xlsxwriter import Workbook

        original = io.BytesIO()
        with Workbook(original) as workbook:
            sheet = workbook.add_worksheet("Package style")
            sheet.write_row("A1", ["VALUE"])
            sheet.write_row("A2", [1])
            sheet.autofilter("A1:A2")
            sheet.add_table("C1:C2", {"style": "Table Style Light 8"})
        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.callfunc.return_value = original.getvalue()
        query = {"name": "Report", "format": "xlsx", "excel_method": "package", "sheet_name": "Package style",
                 "excel_auto_filter": False, "excel_date_format": "dd-mm-yyyy", "excel_table_style": "TableStyleDark1"}
        single = {"sql": "select :day from dual", "date_mode": "single", "date_bind": "day", "start": "2026-03-01"}
        two_dates = {"sql": "select :p_from_date, :p_to_date from dual", "date_mode": "range",
                     "start": "2026-03-01", "end": "2026-03-02"}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {"ORACLE_EXCEL_PACKAGE": "APP.PKG_EXCEL"}):
            reports = run_export(session, {"queries": [query | single, query | two_dates]}, Path(scratch), MagicMock())
            self.assertEqual([path.read_bytes() for path in reports], [original.getvalue()] * 2)
        calls = [call.args for call in cursor.callfunc.call_args_list]
        self.assertEqual([call[0] for call in calls], ["APP.PKG_EXCEL.QUERY_TO_BLOB", "APP.PKG_EXCEL.QUERY_TO_EXCEL"])
        clob = session.connection.createlob.return_value
        self.assertEqual(calls[0][3], {"p_sql": clob, "p_sheet_name": "Package style", "p_date_format": "dd-mm-yyyy",
                                      "p_auto_filter": "FALSE", "p_table_style": "TableStyleDark1"})
        self.assertEqual(calls[1][3], calls[0][3] | {"p_from_date": date(2026, 3, 1), "p_to_date": date(2026, 3, 2)})
        self.assertEqual([call.args[0] for call in clob.write.call_args_list], [
            "select DATE '2026-03-01' from dual", "select DATE '2026-03-01', DATE '2026-03-02' from dual",
        ])

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_oracle_package_daily_consolidation_keeps_iteration_dates_and_removes_formulas(self):
        from openpyxl import load_workbook
        from xlsxwriter import Workbook

        payload = io.BytesIO()
        with Workbook(payload) as workbook:
            sheet = workbook.add_worksheet()
            sheet.write_row("A1", ["VALUE", "VALUE"])
            sheet.write_formula("A2", "=1+1", None, 2)
            sheet.write_string("B2", "00012")
        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.callfunc.return_value = payload.getvalue()
        query = {"sql": "select :report_day, :region from dual", "format": "xlsx", "excel_method": "package",
                 "date_mode": "daily", "date_bind": "report_day", "start": "2026-02-01", "end": "2026-02-02",
                 "include_report_date": True, "layout": "combined", "binds": {"region": "East"}}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {"ORACLE_EXCEL_PACKAGE": "APP.PKG_EXCEL"}):
            report, = run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            workbook = load_workbook(report)
            try:
                self.assertEqual(list(workbook.active.values), [
                    ("report_date", "VALUE", "VALUE_1"),
                    (datetime(2026, 2, 1), 2, "00012"),
                    (datetime(2026, 2, 2), 2, "00012"),
                ])
                self.assertEqual(workbook.active["B2"].data_type, "n")
                self.assertEqual(workbook.active.auto_filter.ref, "A1:C3")
            finally:
                workbook.close()
            direct = query | {"sql": "select 1 from dual", "date_mode": "none", "binds": {}}
            direct.pop("include_report_date")
            report, = run_export(session, {"queries": [direct]}, Path(scratch), MagicMock())
            workbook = load_workbook(report)
            try:
                self.assertEqual(workbook.active["A2"].value, 2)
                self.assertEqual(workbook.active["A2"].data_type, "n")
            finally:
                workbook.close()
        calls = cursor.callfunc.call_args_list[:2]
        self.assertEqual([call.args[0] for call in calls], ["APP.PKG_EXCEL.QUERY_TO_EXCEL"] * 2)
        self.assertEqual([(call.args[3]["p_from_date"], call.args[3]["p_to_date"]) for call in calls], [
            (date(2026, 2, 1), date(2026, 2, 1)), (date(2026, 2, 2), date(2026, 2, 2)),
        ])
        self.assertEqual([call.args[0] for call in session.connection.createlob.return_value.write.call_args_list[:2]], [
            "select DATE '2026-02-01', 'East' from dual", "select DATE '2026-02-02', 'East' from dual",
        ])

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_oracle_package_exports_the_resolved_local_synonym_target(self):
        from xlsxwriter import Workbook

        payload = io.BytesIO()
        with Workbook(payload) as workbook:
            workbook.add_worksheet().write("A1", "ORDER_ID")
        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [None, ("FINANCE", "ORDERS", None), ("TABLE",)]
        cursor.callfunc.return_value = payload.getvalue()
        query = {"source_kind": "object", "object_owner": "public", "object_name": "recent_orders",
                 "format": "xlsx", "excel_method": "package"}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {"ORACLE_EXCEL_PACKAGE": "APP.PKG_EXCEL"}):
            report, = run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual(report.read_bytes(), payload.getvalue())
        session._allowed_routine.assert_called_once_with("APP.PKG_EXCEL.OBJECT_TO_BLOB")
        session.connection.createlob.assert_not_called()
        cursor.execute.assert_any_call('SELECT 1 FROM "FINANCE"."ORDERS" WHERE 1 = 0')
        self.assertEqual(cursor.callfunc.call_args.args[2:], ([], {
            "p_owner": "FINANCE", "p_object_name": "ORDERS", "p_date_format": "dd/mm/yyyy",
            "p_auto_filter": "TRUE", "p_table_style": "TableStyleLight8",
        }))

    def test_oracle_package_does_not_export_remote_synonyms_or_unapproved_functions(self):
        from etl.oracle import OracleConfigurationError

        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [None, ("FINANCE", "ORDERS", "REMOTE_SOURCE")]
        query = {"source_kind": "object", "object_owner": "app", "object_name": "recent_orders",
                 "format": "xlsx", "excel_method": "package"}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {"ORACLE_EXCEL_PACKAGE": "APP.PKG_EXCEL"}):
            with self.assertRaisesRegex(ValueError, "uses a database link"):
                run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            session._allowed_routine.side_effect = OracleConfigurationError("This routine is not approved.")
            with self.assertRaisesRegex(OracleConfigurationError, "not approved"):
                run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual(list(Path(scratch).iterdir()), [])
        cursor.callfunc.assert_not_called()

    def test_mixed_date_modes_and_output_paths(self):
        config = {"name": "Audit", "zip": True, "queries": [
            {"name": "recon", "sql": "select :repday from dual", "folder": "Finance/A", "format": "csv",
             "date_mode": "daily", "date_bind": "repday", "start": "2026-02-27", "month_end": True},
            {"name": "review", "sql": "select :start_day, :end_day from dual", "folder": "finance/B",
             "date_mode": "range", "from_bind": "start_day", "to_bind": "end_day",
             "start": "2026-02-01", "end": "2026-02-05"},
        ]}
        paths = plan_export(config)
        self.assertEqual(paths, [
            "Finance/A/recon_2026-02-27.csv", "Finance/A/recon_2026-02-28.csv",
            "Finance/B/review_2026-02-01_to_2026-02-05.csv", "Audit.zip",
        ])

    def test_reports_only_accept_one_read_query_and_explicit_binds(self):
        invalid = [
            "select * from dual for update",
            "select 1 from dual; select 2 from dual",
            "select 1 from dual;;\nselect 2 from dual;\n/",
            "select 1 from dual;\n/\nselect 2 from dual;\n/",
            "with x as (select 1 from dual) update accounts set status = 0",
            "create table output (x number)",
            "create unique index ix_daily on events (code, trunc(event_time))",
            "select :report_date from dual",
        ]
        for sql in invalid:
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                plan_export({"queries": [{"name": "report", "sql": sql}]})
        self.assertEqual(plan_export({"queries": [{"sql": "select q'[a:ignored; for update]' from dual;"}]}),
                         ["report.csv"])
        with self.assertRaisesRegex(ValueError, "relative"):
            plan_export({"queries": [{"sql": "select 1 from dual", "folder": "../other"}]})

    def test_report_bind_names_ignore_quoted_text_and_repeated_names(self):
        sql = "select :p_INPUT, :AS_Of, :as_of, ':ignored', q'[text :ignored]' from dual -- :ignored"
        self.assertEqual(report_bind_names(sql), ["as_of", "p_input"])

    def test_export_strips_only_trailing_statement_terminators(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [(name,) for name in ("ORDINARY", "name;label", "AMOUNT")]
        cursor.fetchmany.side_effect = [[(";", "a;b", 7)], []]
        statement = "select ';' as ordinary, q'[a;b]' as \"name;label\", :amount as amount from dual"
        sql = statement + "; /* continued ; :ignore */ ; -- end ;\r\n/\r\n/* saved ; */"
        query = {"sql": sql, "binds": {"amount": 7}}

        with TemporaryDirectory() as scratch:
            report, = run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual(report.read_text(encoding="utf-8-sig").splitlines(),
                             ["ORDINARY,name;label,AMOUNT", ";,a;b,7"])

        executable = statement + "  /* continued ; :ignore */   -- end ;\r\n \r\n/* saved ; */"
        cursor.execute.assert_called_with(executable, {"amount": 7}, fetch_decimals=True, fetch_lobs=True)
        self.assertEqual(query["sql"], sql)

    def test_typed_fixed_bind_envelopes_are_checked_before_the_export(self):
        for value in ({"type": "date", "value": "2026-02-30"}, {"type": "number", "value": "NaN"},
                      {"type": "text", "value": "unsupported"}, {"type": "number", "value": "1", "extra": True}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, ":input"):
                plan_export({"queries": [{"sql": "select :input from dual", "binds": {"input": value}}]})

    def test_csv_streaming_uses_date_binds_and_suffixed_headings(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("ACCOUNT",), ("ACCOUNT",), ("ACCOUNT_1",)]
        cursor.fetchmany.side_effect = [[("0009", 7, 8)], [], [("0010", 9, 10)], []]
        config = {"queries": [{"name": "accounts", "sql": "select :p_repdt from dual",
                                "date_mode": "daily", "layout": "combined", "start": "2026-02-27",
                                "end": "2026-02-28", "delimiter": "|"}], "zip": True, "name": "Archive"}
        progress = MagicMock()
        with TemporaryDirectory() as scratch:
            directory = Path(scratch)
            report, archive = run_export(session, config, directory, progress)
            self.assertEqual(report.read_text(encoding="utf-8-sig").splitlines(),
                             ["ACCOUNT|ACCOUNT_2|ACCOUNT_1", "0009|7|8", "0010|9|10"])
            with ZipFile(archive) as bundle:
                self.assertEqual(bundle.namelist(), [report.name])
            self.assertEqual(progress.call_args.args[:2], (3, 3))
        statements = [call.args for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], ("SET TRANSACTION READ ONLY",))
        self.assertEqual([entry[1] for entry in statements[1:]],
                         [{"p_repdt": date(2026, 2, 27)}, {"p_repdt": date(2026, 2, 28)}])

    def test_daily_combined_export_advances_one_bound_day_through_the_end_date(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [(name,) for name in ("AMOUNT", "REPORT_DATE", "REPORT_DATE_1", "Amount")]
        original_date = date(2026, 2, 20)
        cursor.fetchmany.side_effect = [[], [(1, original_date, original_date, 2)], [],
                                       [(1, original_date, original_date, 3)], []]
        sql = (
            "select :p_input amount, :report_day report_date, :cutoff report_date_1, "
            ":p_input + :rate + case when :report_day is null then 0 else 1 end amount from dual"
        )
        query = {"name": "balances", "sql": sql, "date_mode": "daily", "date_bind": ":REPORT_DAY",
                 "start": "2026-02-27", "end": "2026-03-01", "layout": "combined",
                 "include_report_date": True, "delimiter": "|", "binds": {
                     ":p_input": 1, "cutoff": {"type": "date", "value": "2026-02-20"},
                     "rate": {"type": "number", "value": "0.123456789012345678901"},
                 }}
        with TemporaryDirectory() as scratch:
            report, = run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual(report.name, "balances_2026-02-27_to_2026-03-01.csv")
            self.assertEqual(report.read_text(encoding="utf-8-sig").splitlines(), [
                "report_date|AMOUNT|REPORT_DATE_2|REPORT_DATE_1|Amount_1",
                "2026-02-28|1|2026-02-20|2026-02-20|2",
                "2026-03-01|1|2026-02-20|2026-02-20|3",
            ])
        calls = [statement.args for statement in cursor.execute.call_args_list[1:]]
        self.assertEqual(calls, [(sql, {"report_day": day, "p_input": 1, "cutoff": original_date,
                                       "rate": Decimal("0.123456789012345678901")})
                                 for day in (date(2026, 2, 27), date(2026, 2, 28), date(2026, 3, 1))])

    def test_daily_separate_files_can_hide_the_date_and_keep_empty_days(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("CODE",), ("Report_Date",), ("REPORT_DATE_1",)]
        cursor.fetchmany.side_effect = [[], [("0009", date(2026, 2, 28), "check-date")], []]
        query = {"name": "daily", "sql": "select '0009', :p_repdt, 'check-date' from dual", "date_mode": "daily",
                 "start": "2026-02-27", "end": "2026-02-28", "layout": "separate", "format": "json",
                 "include_report_date": False}
        with TemporaryDirectory() as scratch:
            first, second = run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual([first.name, second.name], ["daily_2026-02-27.json", "daily_2026-02-28.json"])
            self.assertEqual(json.loads(first.read_text(encoding="utf-8")), [])
            self.assertEqual(json.loads(second.read_text(encoding="utf-8")), [{"CODE": "0009", "REPORT_DATE_1": "check-date"}])

    def test_range_report_can_move_hide_or_keep_its_existing_date_column(self):
        sql = "select 1, :p_to_date, :p_from_date from dual"
        query = {"name": "daily", "sql": sql, "date_mode": "range", "start": "2026-02-01", "end": "2026-02-03"}
        cases = [
            ({}, ["TOTAL|REPORT_DATE|CHECKED_ON", "12|2026-02-02|2026-02-03"]),
            ({"include_report_date": True}, ["report_date|TOTAL|CHECKED_ON", "2026-02-02|12|2026-02-03"]),
            ({"include_report_date": False}, ["TOTAL|CHECKED_ON", "12|2026-02-03"]),
        ]
        for options, expected in cases:
            with self.subTest(options=options), TemporaryDirectory() as scratch:
                session = MagicMock()
                session.operation.side_effect = lambda *args: nullcontext()
                cursor = session.connection.cursor.return_value.__enter__.return_value
                cursor.description = [("TOTAL",), ("REPORT_DATE",), ("CHECKED_ON",)]
                cursor.fetchmany.side_effect = [[(12, date(2026, 2, 2), date(2026, 2, 3))], []]
                report, = run_export(session, {"queries": [query | {"delimiter": "|"} | options]},
                                     Path(scratch), MagicMock())
                self.assertEqual(report.read_text(encoding="utf-8-sig").splitlines(), expected)
                self.assertEqual(cursor.execute.call_args.args, (sql, {
                    "p_from_date": date(2026, 2, 1), "p_to_date": date(2026, 2, 3),
                }))

    def test_range_json_supplies_the_from_date_when_query_has_no_report_date(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("ACCOUNT",)]
        cursor.fetchmany.side_effect = [[("0007",), ("0009",)], []]
        config = {"queries": [{"sql": "select :p_to_date, :p_from_date from dual", "format": "json",
                                "start": "2026-02-01", "end": "2026-02-03", "date_mode": "range",
                                "include_report_date": True}]}
        with TemporaryDirectory() as scratch:
            report, = run_export(session, config, Path(scratch), MagicMock())
            rows = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(rows, [{"report_date": "2026-02-01", "ACCOUNT": "0007"},
                                    {"report_date": "2026-02-01", "ACCOUNT": "0009"}])
            self.assertEqual(list(rows[0]), ["report_date", "ACCOUNT"])

    def test_range_json_keeps_unique_keys_with_duplicate_and_presuffixed_headings(self):
        query = {"sql": "select :p_from_date, :p_to_date from dual", "format": "json", "date_mode": "range",
                 "start": "2026-02-01", "end": "2026-02-03"}
        remaining = [("TOTAL", 12), ("total_2", 24), ("TOTAL_1", 48), ("REPORT_DATE_1", "source")]
        cases = [
            ({}, [remaining[0], ("REPORT_DATE", "2026-02-02"), remaining[1], ("Report_Date_2", "2026-02-03"),
                  *remaining[2:]]),
            ({"include_report_date": True}, [("report_date", "2026-02-02"), *remaining[:2],
                                             ("Report_Date_2", "2026-02-03"), *remaining[2:]]),
            ({"include_report_date": False}, remaining),
        ]
        for options, expected in cases:
            with self.subTest(options=options), TemporaryDirectory() as scratch:
                session = MagicMock()
                session.operation.side_effect = lambda *args: nullcontext()
                cursor = session.connection.cursor.return_value.__enter__.return_value
                cursor.description = [(name,) for name in ("TOTAL", "REPORT_DATE", "total", "Report_Date", "TOTAL_1",
                                                           "REPORT_DATE_1")]
                cursor.fetchmany.side_effect = [[(12, date(2026, 2, 2), 24, date(2026, 2, 3), 48, "source")], []]
                report, = run_export(session, {"queries": [query | options]}, Path(scratch), MagicMock())
                rows = json.loads(report.read_text(encoding="utf-8"))
                self.assertEqual([list(row.items()) for row in rows], [expected])

    def test_report_date_choice_only_accepts_a_boolean_for_dated_ranges(self):
        invalid = [
            {"sql": "select 1 from dual", "include_report_date": True},
            {"sql": "select :p_from_date, :p_to_date from dual", "date_mode": "range",
             "start": "2026-02-01", "end": "2026-02-03", "include_report_date": "false"},
        ]
        for query in invalid:
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "From / To date export"):
                plan_export({"queries": [query]})

    def test_unsafe_or_unapproved_oracle_wrapper_never_executes(self):
        session = MagicMock()
        session.profile.routines = frozenset()
        session._allowed_routine.side_effect = ValueError("Oracle routine is not approved")
        config = {"queries": [{"sql": "select 1 from dual", "format": "xlsx", "excel_method": "oracle"}]}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {
            "ORACLE_EXCEL_FUNCTION": "APP.PKG_EXCEL.QUERY_TO_BLOB",
        }):
            with self.assertRaisesRegex(ValueError, "not approved"):
                run_export(session, config, Path(scratch), MagicMock())
        session.connection.createlob.assert_not_called()

    def test_user_wrapper_arguments_are_limited_to_report_tokens(self):
        query = {"sql": "select 1 from dual", "format": "xlsx", "excel_method": "oracle"}
        for settings, message in (
            ({"oracle_arguments": ["$sql", "Monthly report"]}, "only Oracle export tokens"),
            ({"oracle_arguments": ["$sql", "$sql"]}, "Include the \\$sql token once"),
            ({"oracle_arguments": ["$sql", "$headers"], "headers": "yes"}, "include file headings"),
        ):
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, message):
                plan_export({"queries": [query | settings]})
        self.assertEqual(plan_export({"queries": [query | {"oracle_arguments": ["$sql", "$headers"]}]}), ["report.xlsx"])

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_excel_keeps_formula_like_strings_in_daily_sheets(self):
        from openpyxl import load_workbook

        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("VALUE",)]
        cursor.fetchmany.side_effect = [[("=1+1",)], [], [("00012",)], []]
        config = {"queries": [{"name": "accounts", "sql": "select :p_repdt from dual", "format": "xlsx",
                                "date_mode": "daily", "layout": "sheets", "start": "2026-03-01",
                                "end": "2026-03-02"}]}
        with TemporaryDirectory() as scratch:
            report, = run_export(session, config, Path(scratch), MagicMock())
            workbook = load_workbook(report, read_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["2026-03-01", "2026-03-02"])
                self.assertEqual(workbook["2026-03-01"]["A2"].data_type, "s")
                self.assertEqual(workbook["2026-03-01"]["A2"].value, "=1+1")
                self.assertEqual(workbook["2026-03-02"]["A2"].value, "00012")
            finally:
                workbook.close()

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_oracle_csv_blob_is_rebuilt_as_excel_with_named_arguments(self):
        from openpyxl import load_workbook

        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.callfunc.return_value = b"VALUE,VALUE\r\n00003,=SUM(1)\r\n"
        config = {"queries": [{"name": "accounts", "sql": "select :name from dual;;\n/", "format": "xlsx",
                                "binds": {"name": "O'Neil"}, "excel_method": "oracle",
                                "oracle_arguments": {"p_query": "$sql", "p_headers": "$headers"}}]}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {
            "ORACLE_EXCEL_FUNCTION": "APP.PKG_EXCEL.QUERY_TO_BLOB",
        }):
            report, = run_export(session, config, Path(scratch), MagicMock())
            workbook = load_workbook(report, read_only=True)
            try:
                self.assertEqual(list(workbook.active.values), [("VALUE", "VALUE_1"), ("00003", "=SUM(1)")])
                self.assertEqual(workbook.active["B2"].data_type, "s")
            finally:
                workbook.close()
        clob = session.connection.createlob.return_value
        clob.write.assert_called_once_with("select 'O''Neil' from dual")
        self.assertEqual(cursor.callfunc.call_args.args[3], {"p_query": clob, "p_headers": True})

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_deployment_controls_the_wrapper_signature_when_configured(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        session._allowed_routine.return_value = "APP.PKG_EXCEL.QUERY_TO_BLOB"
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.callfunc.return_value = b"VALUE\r\n1\r\n"
        query = {"sql": "select 1 from dual", "format": "xlsx", "excel_method": "oracle", "oracle_arguments": ["$sql"]}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {
            "ORACLE_EXCEL_FUNCTION": "APP.PKG_EXCEL.QUERY_TO_BLOB",
            "ORACLE_EXCEL_ARGUMENTS": '{"p_query":"$sql","p_title":"Monthly report","p_headers":"$headers"}',
        }):
            run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
        self.assertEqual(cursor.callfunc.call_args.args[3], {
            "p_query": session.connection.createlob.return_value, "p_title": "Monthly report", "p_headers": True,
        })

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_range_report_date_uses_excel_dates_with_local_writer(self):
        from openpyxl import load_workbook

        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("CODE",)]
        cursor.fetchmany.side_effect = [[("0001",)], []]
        config = {"queries": [{"sql": "select :p_from_date, :p_to_date from dual", "format": "xlsx",
                                "start": "2026-02-01", "end": "2026-02-03", "date_mode": "range",
                                "include_report_date": True}]}
        with TemporaryDirectory() as scratch:
            report, = run_export(session, config, Path(scratch), MagicMock())
            workbook = load_workbook(report, read_only=True)
            try:
                self.assertEqual(list(workbook.active.values), [("report_date", "CODE"), (datetime(2026, 2, 1), "0001")])
            finally:
                workbook.close()

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_daily_excel_combines_rows_with_the_actual_iteration_date(self):
        from openpyxl import load_workbook

        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("CODE",)]
        cursor.fetchmany.side_effect = [[("0001",)], [], [("0002",)], []]
        config = {"queries": [{"sql": "select :p_repdt from dual", "format": "xlsx", "layout": "combined",
                                "start": "2026-02-01", "end": "2026-02-02", "date_mode": "daily",
                                "include_report_date": True}]}
        with TemporaryDirectory() as scratch:
            report, = run_export(session, config, Path(scratch), MagicMock())
            workbook = load_workbook(report, read_only=True)
            try:
                self.assertEqual(list(workbook.active.values), [
                    ("report_date", "CODE"), (datetime(2026, 2, 1), "0001"), (datetime(2026, 2, 2), "0002"),
                ])
            finally:
                workbook.close()

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_daily_oracle_excel_wrapper_runs_once_per_day_and_inlines_typed_number(self):
        from openpyxl import load_workbook

        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.callfunc.side_effect = [b"AMOUNT\r\n1.12345\r\n", b"AMOUNT\r\n1.12345\r\n"]
        query = {"sql": "select 1-:rate amount, :report_day from dual", "format": "xlsx", "layout": "sheets",
                 "date_mode": "daily", "date_bind": "report_day", "start": "2026-02-01", "end": "2026-02-02",
                 "include_report_date": True, "excel_method": "oracle",
                 "binds": {"rate": {"type": "number", "value": "-0.12345"}}}
        with TemporaryDirectory() as scratch, patch.dict("os.environ", {
            "ORACLE_EXCEL_FUNCTION": "APP.PKG_EXCEL.QUERY_TO_BLOB",
            "ORACLE_RANGE_EXCEL_FUNCTION": "APP.PKG_EXCEL.RANGE_TO_BLOB",
        }):
            report, = run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            workbook = load_workbook(report, read_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["2026-02-01", "2026-02-02"])
                for day, sheet in enumerate(workbook.worksheets, 1):
                    self.assertEqual(list(sheet.values), [("report_date", "AMOUNT"), (datetime(2026, 2, day), "1.12345")])
            finally:
                workbook.close()
        clob = session.connection.createlob.return_value
        self.assertEqual([call.args[0] for call in clob.write.call_args_list], [
            "select 1-(-0.12345) amount, DATE '2026-02-01' from dual",
            "select 1-(-0.12345) amount, DATE '2026-02-02' from dual",
        ])
        self.assertEqual([call.args[0] for call in cursor.callfunc.call_args_list], ["APP.PKG_EXCEL.QUERY_TO_BLOB"] * 2)

    @skipUnless(find_spec("xlsxwriter") and find_spec("openpyxl"), "Requires Excel export dependencies")
    def test_oracle_excel_projection_uses_wrapper_headers_even_when_final_headers_are_off(self):
        from openpyxl import load_workbook

        session = MagicMock()
        session.operation.side_effect = lambda *args: nullcontext()
        session._allowed_routine.side_effect = lambda name: name
        session._result.side_effect = lambda value: value
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.callfunc.return_value = b"VALUE,Report_Date,REPORT_DATE,VALUE,VALUE_1\r\n00003,2026-02-02,2026-02-03,00007,00009\r\n"
        wrapper_args = {"p_query": "$sql", "p_headers": "$headers"}
        query = {"sql": "select :p_from_date, :p_to_date from dual", "format": "xlsx", "excel_method": "oracle",
                 "date_mode": "range", "start": "2026-02-01", "end": "2026-02-03", "headers": False,
                 "oracle_arguments": wrapper_args}
        cases = [(True, [("2026-02-02", "00003", "2026-02-03", "00007", "00009")]),
                 (False, [("00003", "00007", "00009")])]
        for include, expected in cases:
            with self.subTest(include=include), TemporaryDirectory() as scratch, patch.dict("os.environ", {
                "ORACLE_EXCEL_FUNCTION": "APP.PKG_EXCEL.QUERY_TO_BLOB",
            }):
                report, = run_export(session, {"queries": [query | {"include_report_date": include}]},
                                     Path(scratch), MagicMock())
                workbook = load_workbook(report, read_only=True)
                try:
                    self.assertEqual(list(workbook.active.values), expected)
                finally:
                    workbook.close()
            self.assertTrue(cursor.callfunc.call_args.args[3]["p_headers"])

    def test_large_objects_are_checked_before_reading_the_next_lob_in_a_fetch(self):
        session = MagicMock()
        session.operation.side_effect = lambda *_: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("REPORT_DATE",), ("PAYLOAD",)]
        first, second = MagicMock(), MagicMock()
        session._result.side_effect = [b"x" * 1024, b"second"]
        rows = [(date(2026, 2, 1), value) for value in (None, first, None, second, None)]
        cursor.fetchmany.side_effect = [rows, []]
        query = {"sql": "SELECT report_date, payload FROM docs WHERE report_date BETWEEN :p_from_date AND :p_to_date",
                 "date_mode": "range", "start": "2026-02-01", "end": "2026-02-03", "include_report_date": False}
        with TemporaryDirectory() as scratch, patch("data_desk.exporting._MAX_BYTES", 128):
            with self.assertRaisesRegex(ValueError, "export limit"):
                run_export(session, {"queries": [query]}, Path(scratch), MagicMock())
            self.assertEqual(list(Path(scratch).iterdir()), [])
        session._result.assert_called_once_with(first)

    def test_cancelling_a_batch_leaves_no_published_files(self):
        session = MagicMock()
        session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.description = [("VALUE",)]
        cursor.fetchmany.return_value = [(1,)]
        steps = iter([None, None])
        with TemporaryDirectory() as scratch:
            directory = Path(scratch)
            with self.assertRaises(StopIteration):
                run_export(session, {"queries": [{"sql": "select 1 from dual"}]}, directory,
                           lambda *args: next(steps))
            self.assertEqual(list(directory.iterdir()), [])
