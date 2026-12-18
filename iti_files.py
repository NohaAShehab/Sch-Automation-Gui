"""Read schedule tables without modifying the source documents."""

import csv
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


EXTENSIONS = (".odp", ".ods", ".xlsx", ".xlsm", ".xls", ".xlsb", ".csv")
FORMAT_HINT = "OpenDocument, Excel or CSV  ·  " + ", ".join(EXTENSIONS)


def _headers(values):
    return [str(value or "").strip().lower() for value in values]


def _records(values):
    header = _headers(next(values, ()))
    for number, cells in enumerate(values, 2):
        yield number, dict(zip(header, cells))


def schedule_records(path):
    """Yield (source row, fields) for the shared schedule validator."""
    suffix = path.suffix.lower()
    if suffix == ".odp":
        yield from _presentation(path)
    elif suffix in (".xlsx", ".xlsm"):
        import openpyxl

        workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            yield from _records(workbook.active.iter_rows(values_only=True))
        finally:
            workbook.close()
    elif suffix in (".ods", ".xls", ".xlsb"):
        from python_calamine import CalamineError, CalamineWorkbook

        try:
            with CalamineWorkbook.from_path(str(path)) as workbook:
                sheet = workbook.get_sheet_by_index(0)
                if sheet.height:
                    yield from _records(sheet.iter_rows())
        except CalamineError as exc:
            raise ValueError(f"Cannot read {path.name}. Check that the workbook opens without a password.") from exc
    elif suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from _records(csv.reader(stream))
    else:
        raise ValueError(f"Unsupported schedule format. Choose {FORMAT_HINT}.")


# Impress stores native slide tables in content.xml. Text can span several styled runs.
_NS = {name: f"urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"
       for name in ("draw", "office", "table", "text")}
_TABLE = "{" + _NS["table"] + "}"
_OFFICE = "{" + _NS["office"] + "}"


def _cells(row):
    values = []
    for cell in row:
        if cell.tag not in (_TABLE + "table-cell", _TABLE + "covered-table-cell"):
            continue
        repeat = int(cell.get(_TABLE + "number-columns-repeated", 1))
        if not 1 <= repeat <= 16384 - len(values):
            raise ValueError("Invalid number of columns in an ODP table.")
        text = " ".join("".join(p.itertext()) for p in cell.findall("text:p", _NS)).strip()
        if cell.get(_OFFICE + "date-value"):
            text = cell.get(_OFFICE + "date-value").split("T")[0]
        values.extend([text or cell.get(_OFFICE + "string-value", "")] * repeat)
    return values


def _presentation(path):
    try:
        with ZipFile(path) as archive, archive.open("content.xml") as stream:
            document = ET.parse(stream)
    except (BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError("Cannot read the ODP presentation. Check that it opens in Impress.") from exc

    found = False
    for slide, page in enumerate(document.findall(".//office:presentation/draw:page", _NS), 1):
        for index, table in enumerate(page.findall(".//table:table", _NS), 1):
            rows = table.iter(_TABLE + "table-row")
            header = _headers(_cells(next(rows, ())))
            if not {"date", "time", "course", "type"}.issubset(header):
                continue
            found = True
            for number, row in enumerate(rows, 2):
                yield f"S{slide}-T{index}-R{number}", dict(zip(header, _cells(row)))
    if not found:
        raise ValueError("No schedule table found. Use an editable ODP table with date, time, course, "
                         "type and instructors in the first row, or choose a spreadsheet.")
