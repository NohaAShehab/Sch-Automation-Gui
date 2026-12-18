"""Apply explicitly approved instructor spellings to the reviewed schedule."""

import csv
import os
import re
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.dom import minidom
from zipfile import ZipFile

from iti_files import _NS
from iti_schedule import norm, preview_rows, read_rows


COPY_ONLY = (".xls", ".xlsb")
MANUAL = "This instructor cell needs manual editing. Open the schedule, correct the name and reload."


def _column(header):
    names = [str(value or "").strip().lower() for value in header]
    hits = [i for i, name in enumerate(names) if name in ("instructor", "instructors")]
    if len(hits) != 1:
        raise ValueError(MANUAL)
    return hits[0]


def _replace(text, changes):
    # Retain co-instructors, delimiters and spacing outside the name.
    parts = re.split(r"([,;])", text)
    for index in range(0, len(parts), 2):
        old = parts[index].strip()
        if old in changes:
            parts[index] = parts[index].replace(old, changes[old])
    return "".join(parts)


def _csv(source, target, edits):
    with source.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    column = _column(rows[0])
    for line, changes in edits.items():
        row = rows[line - 1]
        row[column] = _replace(row[column], changes)
    with source.open("rb") as stream:
        encoding = "utf-8-sig" if stream.read(3) == b"\xef\xbb\xbf" else "utf-8"
    with target.open("w", encoding=encoding, newline="") as stream:
        csv.writer(stream).writerows(rows)


def _excel(source, target, edits):
    import openpyxl

    # Patch only the active sheet. Saving the whole workbook through openpyxl
    # can discard unsupported objects, macros or cached formula results.
    book = openpyxl.load_workbook(source, read_only=True)
    try:
        sheet = book.active
        member = sheet._worksheet_path
        rows = sheet.iter_rows()
        column = _column(cell.value for cell in next(rows))
        replacements = {}
        for line, row in enumerate(rows, 2):
            if line not in edits:
                continue
            cell = row[column]
            if cell.data_type != "s" or not isinstance(cell.value, str):
                raise ValueError(MANUAL)
            replacements[cell.coordinate] = _replace(cell.value, edits[line])
    finally:
        book.close()

    with ZipFile(source) as archive, ZipFile(target, "w") as output:
        with minidom.parseString(archive.read(member)) as document:
            ns = document.documentElement.namespaceURI
            for cell in document.getElementsByTagNameNS(ns, "c"):
                address = cell.getAttribute("r")
                if address not in replacements:
                    continue
                # Inline the replacement so other cells sharing the old string are untouched.
                for child in list(cell.childNodes):
                    if child.localName in ("v", "is"):
                        cell.removeChild(child)
                cell.setAttribute("t", "inlineStr")
                prefix = cell.prefix + ":" if cell.prefix else ""
                inline = cell.appendChild(document.createElementNS(ns, prefix + "is"))
                text = inline.appendChild(document.createElementNS(ns, prefix + "t"))
                text.setAttribute("xml:space", "preserve")
                text.appendChild(document.createTextNode(replacements[address]))
            _write_archive(archive, output, member, document)


def _write_archive(archive, output, member, document):
    for item in archive.infolist():
        data = document.toxml(encoding="utf-8") if item.filename == member else archive.read(item)
        output.writestr(item, data)


def _odf_cell(row, column):
    for cell in row.childNodes:
        if cell.namespaceURI != _NS["table"] or cell.localName not in ("table-cell", "covered-table-cell"):
            continue
        repeat = int(cell.getAttributeNS(_NS["table"], "number-columns-repeated") or 1)
        if column < repeat:
            if repeat != 1 or cell.hasAttributeNS(_NS["table"], "formula"):
                raise ValueError(MANUAL)
            return cell
        column -= repeat
    raise ValueError(MANUAL)


def _odf(source, target, edits):
    # Keep the document's namespace prefixes (also used inside formulas) and other ZIP members.
    with ZipFile(source) as archive, ZipFile(target, "w") as output:
        document = minidom.parseString(archive.read("content.xml"))
        with document:
            if source.suffix.lower() == ".ods":
                tables = [("", document.getElementsByTagNameNS(_NS["table"], "table")[0])]
            else:
                pages = document.getElementsByTagNameNS(_NS["draw"], "page")
                tables = [(f"S{s}-T{t}-R", table) for s, page in enumerate(pages, 1)
                          for t, table in enumerate(page.getElementsByTagNameNS(_NS["table"], "table"), 1)]
            for prefix, table in tables:
                rows = table.getElementsByTagNameNS(_NS["table"], "table-row")
                number = 1
                for row in rows:
                    line = f"{prefix}{number}" if prefix else number
                    repeat = int(row.getAttributeNS(_NS["table"], "number-rows-repeated") or 1)
                    number += 1 if prefix else repeat
                    if line not in edits:
                        continue
                    if repeat != 1:
                        raise ValueError(MANUAL)
                    headers = rows[0].getElementsByTagNameNS(_NS["table"], "table-cell")
                    column = _column("".join(n.data for n in _text_nodes(cell)) for cell in headers)
                    cell = _odf_cell(row, column)
                    for node in _text_nodes(cell):
                        node.data = _replace(node.data, edits[line])
                    value = cell.getAttributeNodeNS(_NS["office"], "string-value")
                    if value:
                        value.value = _replace(value.value, edits[line])
            _write_archive(archive, output, "content.xml", document)


def _text_nodes(element):
    for node in element.childNodes:
        if node.nodeType == node.TEXT_NODE:
            yield node
        elif node.nodeType == node.ELEMENT_NODE:
            yield from _text_nodes(node)


def save_corrections(path, original_rows, choices):
    """Return (schedule, backup). Do not replace the source until the edits round-trip."""
    source = Path(path).resolve()
    stamp = source.stat()
    if read_rows(source) != (original_rows, []):
        raise ValueError("The schedule has changed since this run. Reload it and review the new rows first.")
    edits = {}
    for (line, old), new in choices.items():
        if not new.strip() or re.search(r"[,;\r\n]", new) or new.lstrip().startswith(("=", "+", "-", "@")):
            raise ValueError(MANUAL)
        edits.setdefault(line, {})[old] = new
    expected = []
    for row in original_rows:
        changes = edits.get(row["line"], {})
        names = [changes.get(name, name) for name in row["instructors"]]
        if changes and len(set(map(norm, names))) != len(names):
            raise ValueError(f"Row {row['line']} would list the same instructor twice. Choose a different name.")
        expected.append(dict(row, instructors=names))
    if not choices or expected == original_rows:
        raise ValueError("Choose an instructor name to update first.")

    suffix = source.suffix.lower()
    copy = suffix in COPY_ONLY
    with NamedTemporaryFile(dir=source.parent, suffix=".csv" if copy else suffix, delete=False) as temp:
        staged = Path(temp.name)
    try:
        if copy:
            # Legacy Excel readers cannot write. Export all schedule rows, not just failed rows.
            rows = preview_rows(expected)
            with staged.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=[key for key in rows[0] if key != "line"],
                                        extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            expected = [dict(row, line=i) for i, row in enumerate(expected, 2)]
        elif suffix == ".csv":
            _csv(source, staged, edits)
        elif suffix in (".xlsx", ".xlsm"):
            _excel(source, staged, edits)
        else:
            _odf(source, staged, edits)

        if read_rows(staged) != (expected, []):
            raise ValueError(MANUAL)
        current = source.stat()
        if current.st_mtime_ns != stamp.st_mtime_ns or not os.path.samestat(current, stamp):
            raise ValueError("The schedule changed while saving. Reload it before trying again.")
        if copy:
            with NamedTemporaryFile(dir=source.parent, prefix=source.stem + "-corrected-",
                                   suffix=".csv", delete=False) as output:
                target = Path(output.name)
            os.replace(staged, target)
            return target, None
        with NamedTemporaryFile(dir=source.parent, prefix=source.name + ".", suffix=".bak", delete=False) as backup:
            with source.open("rb") as stream:
                shutil.copyfileobj(stream, backup)
        shutil.copymode(source, staged)
        os.replace(staged, source)
        return source, Path(backup.name)
    finally:
        staged.unlink(missing_ok=True)
