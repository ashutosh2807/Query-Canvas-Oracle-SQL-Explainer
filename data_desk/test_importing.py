from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from data_desk.importing import inspect_target, preview_source, run_import


class ImportingTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "private-storage-blob"
        self.session = MagicMock()
        self.session.operation.side_effect = lambda *args, **kwargs: nullcontext()
        self.metadata = MagicMock()
        self.writer = MagicMock()
        self.session.connection.cursor.side_effect = [nullcontext(self.metadata), nullcontext(self.writer)]
        self.metadata.fetchall.return_value = [
            ("ACCOUNT", "VARCHAR2", "N", None, None, 10, "B", 10, "N", 0, "NO", "AL32UTF8"),
            ("AMOUNT", "NUMBER", "N", 7, 2, 0, None, 22, "N", 0, "NO", "AL32UTF8"),
        ]
        self.writer.getbatcherrors.return_value = []
        self.writer.rowcount = 2
        self.config = {"table": '"Ledger".STAGING', "mapping": {"ACCOUNT": "ID", "AMOUNT": "Value"}, "delimiter": "|"}

    def test_preview_keeps_string_codes_duplicate_headings_and_custom_enclosure(self):
        self.path.write_text("ID|Value|Value\n0007|'17|32'|test\n", encoding="utf-8")
        preview = preview_source(self.path, "sample.csv", {"delimiter": "|", "enclosure": "'"})
        self.assertEqual(preview["columns"], ["ID", "Value", "Value_1"])
        self.assertEqual(preview["rows"], [["0007", "17|32", "test"]])
        self.assertEqual(preview["total_rows"], 1)
        self.assertEqual(preview["row_numbers"], [2])

    def test_numbered_excel_combines_sections_by_heading_and_preserves_display_codes(self):
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Report"
        sheet.append(["Report heading"])
        sheet.append(["No.", "Code", "Amount"])
        sheet.append([1, 9, 50])
        sheet["B3"].number_format = "0000"
        sheet.append(["Subtotal", None, 50])
        sheet.append(["No.", "Code", "Memo", "Amount"])
        sheet.append([2, "0010", "check", 25])
        with self.path.open("wb") as stream:
            workbook.save(stream)
        preview = preview_source(self.path, "sample.xlsx", {"header_row": 2, "combine_sections": True})
        self.assertEqual(preview["columns"], ["No.", "Code", "Amount", "Memo"])
        self.assertEqual(preview["rows"], [[1, "0009", 50, None], [2, "0010", 25, "check"]])
        self.assertEqual(preview["row_numbers"], [3, 6])
        self.assertEqual(preview["sheets"], ["Report"])

    def test_table_names_and_column_values_are_bound_safely(self):
        self.path.write_text("ID|Value\n0007|12.50\n0008|2\n", encoding="utf-8")
        count = run_import(self.session, self.path, "sample.csv", self.config, lambda *_: None)
        self.assertEqual(count, 2)
        self.assertEqual(self.metadata.execute.call_args.args[1], {"owner": "Ledger", "table_name": "STAGING"})
        self.writer.executemany.assert_called_once_with(
            'INSERT INTO "Ledger"."STAGING" ("ACCOUNT", "AMOUNT") VALUES (:1, :2)',
            [("0007", Decimal("12.50")), ("0008", Decimal(2))], batcherrors=True,
        )
        self.session.commit.assert_called_once()
        self.session.rollback.assert_not_called()

    def test_all_data_is_validated_before_the_first_insert(self):
        self.path.write_text("ID|Value\n0007|12\n0008|2.123\n", encoding="utf-8")
        with patch("data_desk.importing.BATCH_SIZE", 1), self.assertRaisesRegex(ValueError, "Source row 3.*scale 2"):
            run_import(self.session, self.path, "sample.csv", self.config, lambda *_: None)
        self.writer.executemany.assert_not_called()
        self.session.commit.assert_not_called()
        self.session.rollback.assert_called_once()

    def test_cancellation_at_commit_checkpoint_rolls_back_inserted_batches(self):
        self.writer.rowcount = 1
        self.path.write_text("ID|Value\n0007|12\n", encoding="utf-8")

        def cancel(done, total, message):
            if done == 99:
                raise RuntimeError("Cancelled")

        with self.assertRaisesRegex(RuntimeError, "Cancelled"):
            run_import(self.session, self.path, "sample.csv", self.config, cancel)
        self.writer.executemany.assert_called_once()
        self.session.commit.assert_not_called()
        self.session.rollback.assert_called_once()

    def test_oracle_batch_rejection_identifies_input_row_and_rolls_back(self):
        self.path.write_text("ID|Value\n0007|12\n0008|2\n", encoding="utf-8")
        self.writer.getbatcherrors.return_value = [SimpleNamespace(offset=1, full_code="ORA-00001")]
        with self.assertRaisesRegex(ValueError, "source row 3.*ORA-00001"):
            run_import(self.session, self.path, "sample.csv", self.config, lambda *_: None)
        self.session.commit.assert_not_called()
        self.session.rollback.assert_called_once()

    def test_partial_array_insert_is_never_committed_as_a_complete_import(self):
        self.path.write_text("ID|Value\n0007|12\n0008|2\n", encoding="utf-8")
        self.writer.rowcount = 1
        with self.assertRaisesRegex(ValueError, "1 of 2"):
            run_import(self.session, self.path, "sample.csv", self.config, lambda *_: None)
        self.session.commit.assert_not_called()
        self.session.rollback.assert_called_once()

    def test_headerless_excel_includes_columns_that_start_after_the_first_row(self):
        from openpyxl import Workbook

        book = Workbook()
        book.active.append(["0007", None])
        book.active.append(["0008", 2])
        with self.path.open("wb") as stream:
            book.save(stream)
        config = {"headers": False, "table": "STAGING", "mapping": {"ACCOUNT": "Column 1"}}
        preview = preview_source(self.path, "sample.xlsx", config)
        self.assertEqual(preview["columns"], ["Column 1", "Column 2"])
        self.assertEqual(preview["rows"], [["0007", None], ["0008", 2]])
        self.assertEqual(run_import(self.session, self.path, "sample.xlsx",
                                    {**config, "source_columns": preview["columns"]}, lambda *_: None), 2)
        self.assertEqual(self.writer.executemany.call_args.args[1], [("0007",), ("0008",)])

    def test_rejects_target_sql_and_disguised_xlsx(self):
        with self.assertRaises(ValueError):
            inspect_target(self.session, "REPORT_DATA; DROP TABLE REPORT_DATA")
        self.session.connection.cursor.assert_not_called()
        self.path.write_text("Not a workbook", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "workbook"):
            preview_source(self.path, "sample.xlsx", {})
