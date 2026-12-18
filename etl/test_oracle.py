import json
import os
import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from .oracle import (
    OracleConfigurationError,
    OracleOperationError,
    build_insert_select,
    open_oracle,
    oracle_profiles,
    oracle_target_fingerprint,
)


class DriverError(Exception):
    pass


class OracleAdapterTests(unittest.TestCase):
    def setUp(self):
        profiles = patch("etl.oracle._managed_profiles", return_value={})
        profiles.start()
        self.addCleanup(profiles.stop)
        self.config = {
            "finance": {
                "dsn": "production-service",
                "user": "robot",
                "password_env": "PRODUCTION_SECRET",
                "routines": ["reports.as_xlsx.export_book", "REPORTS.RUN_DAILY"],
                "test_profile": "finance-test",
                "max_blob_bytes": 100,
            },
            "finance-test": {
                "dsn": "separate-test-service",
                "user": "test-robot",
                "password_env": "TEST_SECRET",
                "routines": ["reports.as_xlsx.export_book"],
                "test_only": True,
            },
        }
        self.environment = patch.dict(os.environ, {
            "ETL_ORACLE_PROFILES": json.dumps(self.config),
            "PRODUCTION_SECRET": "sensitive",
            "TEST_SECRET": "test-sensitive",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.driver = MagicMock(Error=DriverError)
        self.driver.DB_TYPE_BLOB = object()
        self.driver.DB_TYPE_DATE = object()
        self.driver.DB_TYPE_TIMESTAMP = object()
        self.connection = self.driver.connect.return_value
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        loader = patch("etl.oracle.import_module", return_value=self.driver)
        loader.start()
        self.addCleanup(loader.stop)

    def test_profiles_include_only_production_labels_and_test_availability(self):
        self.assertEqual(oracle_profiles(), {"finance": {"test_available": True}})

    def test_expected_target_accepts_rotated_password(self):
        fingerprint = oracle_target_fingerprint("finance")
        with patch.dict(os.environ, {"PRODUCTION_SECRET": "rotated-password"}):
            with open_oracle("finance", expected_target=fingerprint):
                pass
        self.assertEqual(self.driver.connect.call_args.kwargs["password"], "rotated-password")

    def test_tests_use_a_distinct_identity_and_roll_back_explicit_commits(self):
        with open_oracle("finance", test=True) as adapter:
            adapter.commit()
        self.assertEqual(self.driver.connect.call_args.kwargs["user"], "test-robot")
        self.assertEqual(self.driver.connect.call_args.kwargs["dsn"], "separate-test-service")
        self.assertEqual(self.driver.connect.call_args.kwargs["password"], "test-sensitive")
        self.assertFalse(self.connection.autocommit)
        self.connection.commit.assert_not_called()
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_rejects_test_credentials_that_match_production(self):
        self.config["finance-test"].update(dsn="production-service", user="ROBOT")
        with patch.dict(os.environ, {"ETL_ORACLE_PROFILES": json.dumps(self.config)}):
            with self.assertRaises(OracleConfigurationError):
                with open_oracle("finance", test=True):
                    self.fail("Executed using a production identity")
        self.driver.connect.assert_not_called()

    def test_rejects_direct_production_execution_on_test_only_profile(self):
        with self.assertRaises(OracleConfigurationError):
            with open_oracle("finance-test"):
                self.fail("Opened a test-only profile for production")
        self.driver.connect.assert_not_called()

    def test_initializes_the_configured_oracle_client_before_the_first_connection(self):
        with patch.dict(os.environ, {"ETL_ORACLE_CLIENT_LIB_DIR": r"C:\instantclient"}):
            with open_oracle("finance"):
                pass
        self.driver.init_oracle_client.assert_called_once_with(lib_dir=r"C:\instantclient")
        self.assertEqual([call[0] for call in self.driver.method_calls[:2]], ["init_oracle_client", "connect"])

    def test_returns_rowcount_and_preserves_bound_values(self):
        amount = Decimal("100000000000001.0001")
        report_date = date(2026, 11, 24)
        self.cursor.rowcount = 37
        sql = "UPDATE REPORTS SET AMOUNT = :amount WHERE REPORT_DATE = :report_date"
        with open_oracle("finance") as adapter:
            result = adapter.execute_sql(sql, {"amount": amount, "report_date": report_date})
            adapter.commit()
        self.assertEqual(result, 37)
        self.assertEqual(self.cursor.execute.call_args.args, (sql, {
            "amount": amount,
            "report_date": report_date,
        }))
        self.connection.commit.assert_called_once()

    def test_null_bind_uses_explicit_oracle_type(self):
        self.cursor.fetchone.return_value = (None,)
        with open_oracle("finance") as adapter:
            result = adapter.execute_sql("SELECT :as_of FROM dual", {"as_of": None}, fetch_scalar=True,
                                         bind_types={"as_of": "date"})
        self.assertIsNone(result)
        self.cursor.var.assert_called_once_with(self.driver.DB_TYPE_DATE)
        self.assertEqual(self.cursor.execute.call_args.args[1], {"as_of": self.cursor.var.return_value})

    def test_timestamp_bind_retains_fractional_seconds_with_explicit_oracle_type(self):
        timestamp = datetime(2026, 11, 24, 12, 13, 14, 567890)
        with open_oracle("finance") as adapter:
            adapter.execute_sql("UPDATE REPORTS SET RUN_AT = :run_at", {"run_at": timestamp},
                                bind_types={"run_at": "timestamp"})
        self.cursor.var.assert_called_once_with(self.driver.DB_TYPE_TIMESTAMP)
        self.cursor.var.return_value.setvalue.assert_called_once_with(0, timestamp)
        self.assertEqual(self.cursor.execute.call_args.args[1], {"run_at": self.cursor.var.return_value})

    def test_scalar_query_only_fetches_first_column_with_decimal_precision(self):
        value = Decimal("1234567890.1234567891234567899")
        self.cursor.fetchone.return_value = (value, "second column")
        with open_oracle("finance") as adapter:
            self.assertEqual(adapter.execute_sql("SELECT total, year FROM reports", {}, fetch_scalar=True), value)
        self.assertTrue(self.cursor.execute.call_args.kwargs["fetch_decimals"])
        self.cursor.fetchall.assert_not_called()

    def test_calls_allowlisted_function_and_reads_output_before_closing_cursor(self):
        payload = b"PK\x03\x04fake-spreadsheet"
        report_date = date(2026, 11, 24)
        lob = self.cursor.callfunc.return_value
        lob.size.return_value = len(payload)

        def read_lob(**kwargs):
            self.connection.cursor.return_value.__exit__.assert_not_called()
            self.assertLessEqual(kwargs["amount"], 101)
            return payload

        lob.read.side_effect = read_lob
        with open_oracle("finance") as adapter:
            result = adapter.call_function("reports.as_xlsx.export_book", [report_date], "blob")
        self.assertEqual(result, payload)
        self.cursor.callfunc.assert_called_once_with(
            "REPORTS.AS_XLSX.EXPORT_BOOK", self.driver.DB_TYPE_BLOB, [report_date],
        )

    def test_blob_limit_applies_before_read(self):
        lob = self.cursor.callfunc.return_value
        lob.size.return_value = 101
        with open_oracle("finance") as adapter, self.assertRaises(OracleOperationError):
            adapter.call_function("reports.as_xlsx.export_book", [], "blob")
        lob.read.assert_not_called()

    def test_unapproved_routine_is_rejected_before_driver_call(self):
        with open_oracle("finance") as adapter, self.assertRaises(OracleConfigurationError):
            adapter.call_function("reports.as_xlsx.internal_function", [], "blob")
        self.connection.cursor.assert_not_called()

    def test_passes_typed_out_as_last_argument_to_legacy_procedure(self):
        value = Decimal("90000000000000000000035")
        self.cursor.var.return_value.getvalue.return_value = value
        with open_oracle("finance") as adapter:
            self.assertEqual(adapter.call_procedure("REPORTS.RUN_DAILY", [date(2026, 11, 24)], "number"), value)
        self.cursor.var.assert_called_once_with(Decimal)
        self.cursor.callproc.assert_called_once_with(
            "REPORTS.RUN_DAILY", [date(2026, 11, 24), self.cursor.var.return_value],
        )

    def test_commit_error_marks_the_result_as_uncertain_and_hides_driver_details(self):
        self.connection.commit.side_effect = DriverError(SimpleNamespace(
            full_code="DPY-4011", message="connection closed: sensitive",
        ))
        with open_oracle("finance") as adapter, self.assertRaises(OracleOperationError) as raised:
            adapter.commit()
        self.assertTrue(raised.exception.uncertain)
        self.assertEqual(raised.exception.code, "DPY-4011")
        self.assertNotIn("sensitive", str(raised.exception))

    def test_reads_metadata_using_binds_and_retains_oracle_column_order(self):
        self.cursor.fetchall.return_value = [("BOOK_ID", "NUMBER", "N", 1), ("Exact Name", "VARCHAR2", "Y", 2)]
        with open_oracle("finance") as adapter:
            columns = adapter.table_columns("reports", "book")
        self.assertEqual(self.cursor.execute.call_args.args[1], {"owner": "REPORTS", "table_name": "BOOK"})
        self.assertEqual(columns, [
            {"name": "BOOK_ID", "identifier": "BOOK_ID", "data_type": "NUMBER", "nullable": False, "position": 1},
            {"name": "Exact Name", "identifier": '"Exact Name"', "data_type": "VARCHAR2", "nullable": True, "position": 2},
        ])

    def test_metadata_uses_current_oracle_schema_for_unqualified_tables(self):
        self.cursor.fetchall.return_value = []
        with open_oracle("finance") as adapter:
            self.assertEqual(adapter.table_columns(None, "staging"), [])
        statement, binds = self.cursor.execute.call_args.args
        self.assertIn("SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')", statement)
        self.assertEqual(binds, {"owner": None, "table_name": "STAGING"})


class ColumnMappingTests(unittest.TestCase):
    def test_insert_select_keeps_bind_sql_and_quotes_validated_identifiers(self):
        result = build_insert_select("reports", "staging", "SELECT :d AS run_date FROM dual;", {
            "report_date": "run_date",
        })
        self.assertEqual(result, 'INSERT INTO "REPORTS"."STAGING" ("REPORT_DATE")\n'
                                 'SELECT src."RUN_DATE"\nFROM (\nSELECT :d AS run_date FROM dual\n) src')

    def test_rejects_a_mapping_text_instead_of_a_column_identifier(self):
        with self.assertRaises(ValueError):
            build_insert_select("reports", "staging", "SELECT :d AS run_date FROM dual", {
                "report_date": "run_date) FROM other_table --",
            })

    def test_rejects_two_spellings_of_the_same_target_column(self):
        with self.assertRaises(ValueError):
            build_insert_select("reports", "staging", "SELECT a, b FROM source", {"id": "a", "ID": "b"})

    def test_insert_select_can_target_the_current_schema(self):
        result = build_insert_select(None, "staging", "SELECT :d AS run_date FROM dual", {"report_date": "run_date"})
        self.assertTrue(result.startswith('INSERT INTO "STAGING" ("REPORT_DATE")'))
