"""Offline instructor review, guarded edits and preservation of unrelated cells."""

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook

import iti_schedule as schedule
from iti_corrections import save_corrections
from iti_files import _NS
from test_imports import HEADER, SESSION, presentation


OLD = "Noha Abdelhady Abdelhady Shehab"
NEW = "Noha Abdel Hady Abdel Hady Shehab"
LAB = (*SESSION[:4], f"Mariam, {OLD}; Ahmed", "Online")


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "lab.csv"
        with self.path.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows([HEADER, LAB])
        self.rows, errors = schedule.read_rows(self.path)
        self.assertFalse(errors)

    def test_suggestions_only_include_close_matches(self):
        self.assertEqual(schedule.similar_instructors(OLD, ["Other", NEW, "12345"]), [NEW])
        self.assertEqual(schedule.similar_instructors("Mariam Gamal", ["Maryam Gamal"]), ["Maryam Gamal"])
        self.assertEqual(schedule.similar_instructors(OLD, ["Unrelated Name"]), [])
        self.assertEqual(schedule.similar_instructors(OLD, [NEW, NEW]), [])

    def test_failed_lookup_reports_row_and_suggestion_without_updating_or_retrying(self):
        track = dict(program="Program", intake="47", branch="Branch", track="Track")
        error = schedule.MissingOption([OLD], ["Unrelated Name"] * 20 + [NEW], "instructor")
        original = self.path.read_bytes()
        with patch.object(schedule, "OUT", self.folder), patch.object(schedule, "sync_playwright"), \
             patch.object(schedule, "login"), patch.object(schedule, "open_track", return_value=track), \
             patch.object(schedule, "feed_all", return_value=[]), patch.object(schedule, "set_type"), \
             patch.object(schedule, "course_list", return_value=[["1", LAB[2]]]), \
             patch.object(schedule, "enter_row", side_effect=error) as enter:
            result = schedule.run_schedule(self.path, "test", "test", log_fn=lambda _: None)
        enter.assert_called_once()
        self.assertEqual(result["name_issues"], [dict(line=2, course=LAB[2], name=OLD, choices=[NEW])])
        reason = result["log"][0][3]
        self.assertIn("Row 2", reason)
        self.assertIn(NEW, reason)
        self.assertNotIn("Unrelated Name", reason)
        self.assertEqual(self.path.read_bytes(), original)

    def test_room_error_is_not_an_instructor_suggestion(self):
        issues = []
        message = schedule.session_error(schedule.MissingOption(["Hall A"], ["Hall B"], "room"),
                                         self.rows[0], issues)
        self.assertIn("room", message)
        self.assertFalse(issues)

    def test_csv_preserves_co_instructors_delimiters_and_backup(self):
        original = self.path.read_bytes()
        path, backup = save_corrections(self.path, self.rows, {(2, OLD): NEW})
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(path.read_bytes(), original.replace(OLD.encode(), NEW.encode()))

    def test_rejects_empty_choice_duplicate_and_stale_source(self):
        original = self.path.read_bytes()
        for choices in ({}, {(2, OLD): "Mariam"}):
            with self.assertRaises(ValueError):
                save_corrections(self.path, self.rows, choices)
            self.assertEqual(self.path.read_bytes(), original)
        edited = original.replace(b"Ahmed", b"Someone else")
        self.path.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, "changed"):
            save_corrections(self.path, self.rows, {(2, OLD): NEW})
        self.assertEqual(self.path.read_bytes(), edited)

    def test_excel_only_changes_selected_cell_in_active_sheet(self):
        path = self.folder / "schedule.xlsx"
        book = Workbook()
        book.active.append([OLD, "=1+2"])
        sheet = book.create_sheet("Schedule")
        book.active = sheet
        for row in (HEADER, LAB, LAB):
            sheet.append(row)
        book.save(path)
        rows, _ = schedule.read_rows(path)
        save_corrections(path, rows, {(3, OLD): NEW})
        updated = load_workbook(path)
        self.addCleanup(updated.close)
        self.assertEqual(updated.worksheets[0]["B1"].value, "=1+2")
        self.assertEqual(updated.active["E2"].value, LAB[4])
        self.assertEqual(updated.active["E3"].value, LAB[4].replace(OLD, NEW))

    def test_odp_only_changes_selected_slide(self):
        path = self.folder / "schedule.odp"
        presentation(path, [LAB, LAB])
        rows, _ = schedule.read_rows(path)
        save_corrections(path, rows, {("S2-T1-R2", OLD): NEW})
        updated, errors = schedule.read_rows(path)
        self.assertFalse(errors)
        self.assertEqual(updated[0], rows[0])
        self.assertEqual(updated[1]["instructors"], ["Mariam", NEW, "Ahmed"])

    def test_ods_backup_and_round_trip(self):
        path = self.folder / "schedule.ods"
        namespaces = " ".join(f'xmlns:{key}="{value}"' for key, value in _NS.items())
        table = ""
        for values in (HEADER, LAB):
            cells = "".join(f'<table:table-cell office:value-type="string"><text:p>{v}</text:p>'
                            '</table:table-cell>' for v in values)
            table += f"<table:table-row>{cells}</table:table-row>"
        with ZipFile(path, "w") as archive:
            archive.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
            archive.writestr("META-INF/manifest.xml",
                             '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>')
            archive.writestr("content.xml", f"<office:document-content {namespaces}><office:body>"
                             f'<office:spreadsheet><table:table table:name="Sheet1">{table}</table:table>'
                             "</office:spreadsheet></office:body></office:document-content>")
        rows, _ = schedule.read_rows(path)
        _, backup = save_corrections(path, rows, {(2, OLD): NEW})
        self.assertTrue(backup.exists())
        self.assertEqual(schedule.read_rows(path)[0][0]["instructors"], ["Mariam", NEW, "Ahmed"])
