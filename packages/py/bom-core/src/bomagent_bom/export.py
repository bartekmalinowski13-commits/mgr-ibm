"""BOM export (CSV for procurement tools, JSON for machines)."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape

from bomagent_bom.model import BomItem, BomVersion
from bomagent_bom.refdes import compress

CSV_COLUMNS = (
    "Line",
    "Qty",
    "RefDes",
    "Value",
    "Footprint",
    "Package",
    "Manufacturer",
    "MPN",
    "Description",
    "DNP",
    "Decided by",
)
KB_COLUMN = "KB snapshot"
REVISION_COLUMN = "Design revision"
DEMO_COLUMN = "Demo"
DEMO_NOTICE = "illustrative: deterministic demo model"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: object) -> str:
    """Neutralise spreadsheet formula injection (OWASP CSV injection)."""
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


# Stable column ids for the ``columns`` selection (CSV and XLSX): id -> header label.
COLUMN_LABELS: dict[str, str] = {
    "line": "Line",
    "qty": "Qty",
    "refdes": "RefDes",
    "value": "Value",
    "footprint": "Footprint",
    "package": "Package",
    "manufacturer": "Manufacturer",
    "mpn": "MPN",
    "description": "Description",
    "dnp": "DNP",
    "decided_by": "Decided by",
    "design_revision": REVISION_COLUMN,
    "kb_snapshot": KB_COLUMN,
    "demo": DEMO_COLUMN,
}
COLUMN_IDS = tuple(COLUMN_LABELS)
_BASE_IDS = COLUMN_IDS[:11]


_MAX_SHOWN = 10
_MAX_ID_LEN = 40


class UnknownColumnError(ValueError):
    """``columns`` named an id that is not an export column, or repeated one."""

    def __init__(self, unknown: list[str], duplicates: list[str] | None = None) -> None:
        self.unknown = unknown
        self.duplicates = duplicates or []
        parts = []
        if unknown or not self.duplicates:
            shown = [u[:_MAX_ID_LEN] for u in unknown[:_MAX_SHOWN]]
            more = f" and {len(unknown) - _MAX_SHOWN} more" if len(unknown) > _MAX_SHOWN else ""
            parts.append(f"unknown column id(s): {', '.join(shown) or '(empty)'}{more}")
        if self.duplicates:
            dups = [d[:_MAX_ID_LEN] for d in self.duplicates[:_MAX_SHOWN]]
            more = (
                f" and {len(self.duplicates) - _MAX_SHOWN} more"
                if len(self.duplicates) > _MAX_SHOWN
                else ""
            )
            parts.append(f"duplicate column id(s): {', '.join(dups)}{more}")
        super().__init__("; ".join(parts) + f"; valid ids: {', '.join(COLUMN_IDS)}")


def _validate(ids: Sequence[str]) -> tuple[str, ...]:
    unknown = [i for i in ids if i not in COLUMN_LABELS]
    seen: set[str] = set()
    duplicates: list[str] = []
    for i in ids:
        if i in seen and i not in duplicates:
            duplicates.append(i)
        seen.add(i)
    if unknown or duplicates or not ids:
        raise UnknownColumnError(unknown, [d for d in duplicates if d in COLUMN_LABELS])
    return tuple(ids)


def parse_columns(raw: str) -> tuple[str, ...]:
    """Split a comma-separated ``columns`` value, keep the order, reject unknown or
    repeated ids."""
    return _validate([part.strip() for part in raw.split(",")])


def _default_columns(
    demo: bool, kb_snapshot_id: str | None, revision: str | None
) -> tuple[str, ...]:
    return (
        *_BASE_IDS,
        *(("design_revision",) if revision else ()),
        *(("kb_snapshot",) if kb_snapshot_id else ()),
        *(("demo",) if demo else ()),
    )


def _row(
    item: BomItem,
    compact_refdes: bool,
    demo: bool,
    kb_snapshot_id: str | None,
    revision: str | None,
) -> dict[str, object]:
    decided = sorted({p.kind.value for p in item.provenance.values()})
    return {
        "line": item.line,
        "qty": item.quantity,
        "refdes": compress(item.refdes) if compact_refdes else " ".join(item.refdes),
        "value": item.value,
        "footprint": item.footprint,
        "package": item.package or "",
        "manufacturer": item.manufacturer,
        "mpn": item.mpn,
        "description": item.description,
        "dnp": "DNP" if item.dnp else "",
        "decided_by": "+".join(decided),
        "design_revision": revision or "",
        "kb_snapshot": kb_snapshot_id or "",
        "demo": DEMO_NOTICE if demo else "",
    }


def to_csv(
    bom: BomVersion,
    *,
    compact_refdes: bool = False,
    demo: bool = False,
    kb_snapshot_id: str | None = None,
    revision: str | None = None,
    columns: Sequence[str] | None = None,
) -> str:
    """``demo`` appends a ``Demo`` column to every row: the BOM came from the fake model.
    ``kb_snapshot_id`` appends a ``KB snapshot`` column (the knowledge base the run used);
    ``revision`` a ``Design revision`` column ("project · revision label", ADR-0021).
    ``columns`` (ids from :data:`COLUMN_IDS`) selects and orders the columns; without it
    the default table is written."""
    ids = (
        _check(columns) if columns is not None else _default_columns(demo, kb_snapshot_id, revision)
    )
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([COLUMN_LABELS[i] for i in ids])
    for item in bom.items:
        values = _row(item, compact_refdes, demo, kb_snapshot_id, revision)
        writer.writerow([_cell(values[i]) for i in ids])
    return buf.getvalue()


def _check(columns: Sequence[str]) -> tuple[str, ...]:
    return _validate(columns)


_XML_ILLEGAL = dict.fromkeys(c for c in range(32) if c not in (9, 10, 13))


def _col(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def _xlsx_text(value: object) -> str:
    return escape(str(value).translate(_XML_ILLEGAL))


_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_SHEET_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml"


@dataclass(frozen=True)
class ExportAbout:
    """Provenance statement written to the XLSX "About" sheet (``None`` fields print "-")."""

    run_id: str | None = None
    kb_snapshot_id: str | None = None
    design_revision: str | None = None


ABOUT_NOTICE = (
    "Generated with AI assistance; every value's origin is in the provenance columns/evidence "
    "export"
)


def _sheet_xml(rows: list[list[object]]) -> str:
    sheet_rows = []
    for r, values in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(values):
            ref = f"{_col(c)}{r}"
            if isinstance(value, int) and not isinstance(value, bool) and r > 1:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{_xlsx_text(value)}</t></is></c>')
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    return (
        f'{_XML}<worksheet xmlns="{_NS}"><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )


def to_xlsx(
    bom: BomVersion,
    *,
    compact_refdes: bool = False,
    demo: bool = False,
    kb_snapshot_id: str | None = None,
    revision: str | None = None,
    columns: Sequence[str] | None = None,
    about: ExportAbout | None = None,
) -> bytes:
    """Same table as :func:`to_csv` as a minimal XLSX workbook (stdlib only).

    Text cells are written as inline strings and numbers as numbers - never as formulas -
    so cell content cannot be evaluated by the spreadsheet application. With ``about`` a
    second sheet "About" states that the content was produced with AI assistance.
    """
    ids = (
        _check(columns) if columns is not None else _default_columns(demo, kb_snapshot_id, revision)
    )
    rows: list[list[object]] = [[COLUMN_LABELS[i] for i in ids]]
    for item in bom.items:
        values = _row(item, compact_refdes, demo, kb_snapshot_id, revision)
        rows.append([values[i] for i in ids])
    about_rows: list[list[object]] = []
    if about is not None:
        about_rows = [
            ["About", ABOUT_NOTICE],
            ["Run id", about.run_id or "-"],
            ["KB snapshot id", about.kb_snapshot_id or "-"],
            ["Design revision", about.design_revision or "-"],
        ]
    sheet_xml = _sheet_xml(rows)
    sheets = [("BOM", sheet_xml)] + ([("About", _sheet_xml(about_rows))] if about_rows else [])
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{n}.xml"'
        f' ContentType="{_SHEET_CT}.worksheet+xml"/>'
        for n in range(1, len(sheets) + 1)
    )
    sheet_tags = "".join(
        f'<sheet name="{name}" sheetId="{n}" r:id="rId{n}"/>'
        for n, (name, _) in enumerate(sheets, start=1)
    )
    sheet_rels = "".join(
        f'<Relationship Id="rId{n}" Type="{_REL}/worksheet" Target="worksheets/sheet{n}.xml"/>'
        for n in range(1, len(sheets) + 1)
    )
    parts = {
        "[Content_Types].xml": (
            f'{_XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_SHEET_CT}.sheet.main+xml"/>'
            f"{overrides}</Types>"
        ),
        "_rels/.rels": (
            f'{_XML}<Relationships xmlns="{_PKG_REL}">'
            f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            f'{_XML}<workbook xmlns="{_NS}" xmlns:r="{_REL}">'
            f"<sheets>{sheet_tags}</sheets></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            f'{_XML}<Relationships xmlns="{_PKG_REL}">{sheet_rels}</Relationships>'
        ),
        **{f"xl/worksheets/sheet{n}.xml": xml for n, (_, xml) in enumerate(sheets, start=1)},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in parts.items():
            zf.writestr(name, content)
    return buf.getvalue()


def to_json(bom: BomVersion) -> str:
    return bom.model_dump_json(indent=2)
