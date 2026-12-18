from unittest import TestCase
from unittest.mock import patch

from .line_diff import MAX_LINE_CHARS, build_line_diff


class LineDiffTests(TestCase):
    def test_reports_old_and_new_line_numbers_and_preserves_text(self):
        diff = build_line_diff("head\nremove me\n\nkeep\t \n", "head\nadded Ω\nextra\n\nkeep\t \n")

        rows = diff["hunks"][0]["rows"]
        self.assertEqual(
            [(row["kind"], row["old_line"], row["new_line"], row["text"]) for row in rows],
            [
                ("context", 1, 1, "head"),
                ("remove", 2, None, "remove me"),
                ("add", None, 2, "added Ω"),
                ("add", None, 3, "extra"),
                ("context", 3, 4, ""),
                ("context", 4, 5, "keep\t "),
            ],
        )
        self.assertFalse(diff["truncated"])

    def test_reports_line_ending_changes_and_missing_final_newline(self):
        diff = build_line_diff("code\r\nlast", "code\nlast\n")
        rows = diff["hunks"][0]["rows"]

        self.assertEqual(
            [(row["kind"], row["text"], row["line_ending"], row["no_newline"]) for row in rows],
            [
                ("remove", "code", "crlf", False),
                ("remove", "last", None, True),
                ("add", "code", "lf", False),
                ("add", "last", "lf", False),
            ],
        )

    def test_separate_edits_have_separate_hunks_with_context(self):
        unchanged = "".join(f"{i}\n" for i in range(12))
        diff = build_line_diff(f"old first\n{unchanged}old last\n", f"new first\n{unchanged}new last\n")
        first, second = (hunk["rows"] for hunk in diff["hunks"])

        self.assertEqual([row["text"] for row in first], ["old first", "new first", "0", "1", "2"])
        self.assertEqual([row["text"] for row in second], ["9", "10", "11", "old last", "new last"])

    def test_large_file_with_a_small_edit_reports_exact_line_numbers(self):
        prefix = "SELECT id FROM records;\n" * 20_000
        suffix = "-- remaining statements\n" * 20_000
        diff = build_line_diff(f"{prefix}old\n{suffix}", f"{prefix}new\n{suffix}")
        changes = [row for row in diff["hunks"][0]["rows"] if row["kind"] != "context"]

        self.assertFalse(diff["truncated"])
        self.assertEqual([(row["old_line"], row["new_line"]) for row in changes], [(20_001, None), (None, 20_001)])
        self.assertEqual(build_line_diff(prefix, prefix), {"hunks": [], "identical": True, "truncated": False})

    def test_flags_changes_past_input_line_limit(self):
        with patch("drive.line_diff.MAX_INPUT_LINES", 2):
            diff = build_line_diff("same\nsame\nold\n", "same\nsame\nnew\n")

        self.assertFalse(diff["identical"])
        self.assertTrue(diff["truncated"])
        self.assertEqual(diff["hunks"], [])
        self.assertIn("first 2 lines", diff["limit_reason"])

    def test_large_replacement_shows_an_excerpt_from_each_version(self):
        with patch("drive.line_diff.MAX_FRONTIER_STATES", 1):
            diff = build_line_diff("old\n" * 1_000, "new\n" * 1_000)

        self.assertTrue(diff["truncated"])
        self.assertEqual({row["kind"] for row in diff["hunks"][0]["rows"]}, {"add", "remove"})
        self.assertIn("align exactly", diff["limit_reason"])

    def test_truncates_long_lines_and_flags_preview_size_cutoff_between_hunks(self):
        long_diff = build_line_diff("", "x" * (MAX_LINE_CHARS + 1))
        long_row = long_diff["hunks"][0]["rows"][0]
        self.assertEqual(len(long_row["text"]), MAX_LINE_CHARS)
        self.assertTrue(long_row["line_truncated"])
        self.assertTrue(long_diff["truncated"])

        unchanged = "same\n" * 12
        with patch("drive.line_diff.MAX_PREVIEW_ROWS", 5):
            diff = build_line_diff(f"old first\n{unchanged}old last\n", f"new first\n{unchanged}new last\n")

        self.assertTrue(diff["truncated"])
        self.assertEqual(len(diff["hunks"]), 1)
        self.assertIn("start of this diff", diff["limit_reason"])
