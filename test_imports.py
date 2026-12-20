"""Schedule imports are local; no ITI account or running desktop needed."""

import csv
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from openpyxl import Workbook

from iti_schedule import read_rows, resolve_file_rows


HEADER = ("date", "time", "course", "type", "instructors", "mode")
SESSION = ("2026-12-20", "09:00-12:00", "Data Science", "Lab", "A; B", "Online")


def presentation(path, slides):
    def table_row(values):
        cells = "".join(f"<table:table-cell><text:p>{v}</text:p></table:table-cell>" for v in values)
        return f"<table:table-row>{cells}</table:table-row>"

    namespaces = " ".join(f'xmlns:{n}="urn:oasis:names:tc:opendocument:xmlns:{n}:1.0"'
                          for n in ("office", "table", "draw", "text"))
    pages = "".join(f"<draw:page><draw:frame><table:table>{table_row(HEADER)}{table_row(row)}"
                    "</table:table></draw:frame></draw:page>" for row in slides)
    with ZipFile(path, "w") as doc:
        doc.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
        doc.writestr("content.xml", f"<office:document-content {namespaces}><office:body>"
                     f"<office:presentation>{pages}</office:presentation></office:body></office:document-content>")


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_excel_and_csv(self):
        csv_path = self.folder / "table.CSV"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([HEADER, SESSION])
        rows, errors = read_rows(csv_path)
        self.assertEqual(errors, [])
        self.assertEqual(rows[0]["instructors"], ["A", "B"])
        book = Workbook()
        book.active.append(HEADER)
        book.active.append((dt.date(2026, 12, 20), dt.time(9), *SESSION[2:]))
        path = self.folder / "schedule.xlsx"
        book.save(path)
        self.assertEqual(read_rows(path), (rows, []))

    def test_lab_instructor_separators(self):
        path = self.folder / "instructors.csv"
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(HEADER)
            for names in ("A, B", "A; B", " A, B ; C; "):
                writer.writerow((*SESSION[:4], names, "Online"))
            writer.writerow((*SESSION[:3], "Lecture", "A, B", "Online"))
        rows, errors = read_rows(path)
        self.assertEqual([r["instructors"] for r in rows], [["A", "B"], ["A", "B"], ["A", "B", "C"]])
        self.assertEqual(errors, ["row 5: a Lecture takes one instructor"])

    def test_odp_tables_share_validation_and_duplicate_review(self):
        path = self.folder / "schedule.ODP"
        styled = (*SESSION[:2], "Data <text:span>Science</text:span>", *SESSION[3:])
        presentation(path, [SESSION, styled, ("invalid", *SESSION[1:])])
        rows, errors = read_rows(path)
        self.assertEqual(len(errors), 1)
        self.assertIn("S3-T1-R2", errors[0])
        self.assertEqual(len(rows), 2)
        chosen = resolve_file_rows(rows, lambda *_: True)
        self.assertEqual([r["line"] for r in chosen], ["S2-T1-R2"])

    def test_missing_table_and_unsupported_file(self):
        path = self.folder / "empty.odp"
        presentation(path, [])
        with self.assertRaisesRegex(ValueError, "No schedule table"):
            read_rows(path)
        with self.assertRaisesRegex(ValueError, "Unsupported schedule format"):
            read_rows(self.folder / "schedule.pdf")
