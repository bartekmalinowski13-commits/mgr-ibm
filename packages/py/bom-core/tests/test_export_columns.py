from __future__ import annotations

import csv
import io
import re
import zipfile

import pytest

from bomagent_bom.export import (
    COLUMN_IDS,
    ExportAbout,
    UnknownColumnError,
    parse_columns,
    to_csv,
    to_xlsx,
)
from bomagent_bom.model import BomItem, BomVersion


def _bom() -> BomVersion:
    return BomVersion(
        design_name="t",
        items=[
            BomItem(
                line=1, refdes=["R1", "R2"], quantity=2, value="10k", mpn="ERJ-3", footprint="0603"
            ),
            BomItem(line=2, refdes=["C1"], quantity=1, value="=1+1", mpn="GRM"),
        ],
    )


def _cells(xlsx: bytes, sheet: str) -> list[list[str]]:
    with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
        xml = zf.read(f"xl/worksheets/{sheet}.xml").decode()
    out = []
    for row in re.findall(r"<row[^>]*>(.*?)</row>", xml):
        out.append(re.findall(r"<(?:t|v)>(.*?)</(?:t|v)>", row))
    return out


GOLDEN_CSV = (
    "Line,Qty,RefDes,Value,Footprint,Package,Manufacturer,MPN,Description,DNP,Decided by,"
    "Design revision,KB snapshot,Demo\n"
    "1,2,R1 R2,10k,0603,,,ERJ-3,,,,Proj · rev A,kbs_1,illustrative: deterministic demo model\n"
    "2,1,C1,'=1+1,,,,GRM,,,,Proj · rev A,kbs_1,illustrative: deterministic demo model\n"
)


def test_default_export_is_unchanged():
    out = to_csv(_bom(), demo=True, kb_snapshot_id="kbs_1", revision="Proj · rev A")
    assert out == GOLDEN_CSV
    plain = to_csv(_bom())
    assert plain.splitlines()[0] == (
        "Line,Qty,RefDes,Value,Footprint,Package,Manufacturer,MPN,Description,DNP,Decided by"
    )
    # XLSX: first sheet identical with and without About
    assert _cells(to_xlsx(_bom()), "sheet1")[0][0] == "Line"
    with_about = to_xlsx(_bom(), about=ExportAbout(run_id="r"))
    assert _cells(with_about, "sheet1") == _cells(to_xlsx(_bom()), "sheet1")


def test_columns_select_and_order():
    out = to_csv(_bom(), columns=["mpn", "line", "qty"])
    assert list(csv.reader(io.StringIO(out))) == [
        ["MPN", "Line", "Qty"],
        ["ERJ-3", "1", "2"],
        ["GRM", "2", "1"],
    ]
    cells = _cells(to_xlsx(_bom(), columns=["mpn", "line"]), "sheet1")
    assert cells == [["MPN", "Line"], ["ERJ-3", "1"], ["GRM", "2"]]
    assert parse_columns("mpn, line") == ("mpn", "line")
    assert "kb_snapshot" in COLUMN_IDS


def test_unknown_column_is_rejected_and_lists_valid_ids():
    with pytest.raises(UnknownColumnError) as err:
        parse_columns("mpn,bogus")
    assert err.value.unknown == ["bogus"]
    assert "valid ids" in str(err.value)
    assert "refdes" in str(err.value)
    with pytest.raises(UnknownColumnError):
        to_csv(_bom(), columns=["nope"])
    with pytest.raises(UnknownColumnError):
        parse_columns("")


def test_xlsx_has_about_sheet():
    data = to_xlsx(
        _bom(),
        about=ExportAbout(run_id="run-1", kb_snapshot_id="kbs_9", design_revision=None),
    )
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        workbook = zf.read("xl/workbook.xml").decode()
    assert 'name="BOM"' in workbook
    assert 'name="About"' in workbook
    rows = _cells(data, "sheet2")
    assert "Generated with AI assistance" in rows[0][1]
    assert "provenance" in rows[0][1]
    assert ["Run id", "run-1"] in rows
    assert ["KB snapshot id", "kbs_9"] in rows
    assert ["Design revision", "-"] in rows
    assert "xl/worksheets/sheet2.xml" in zipfile.ZipFile(io.BytesIO(data)).namelist()


def test_duplicate_column_ids_are_rejected_and_named():
    with pytest.raises(UnknownColumnError) as err:
        parse_columns("line,mpn,line")
    assert "duplicate" in str(err.value)
    assert "line" in str(err.value)
    with pytest.raises(UnknownColumnError):
        to_csv(_bom(), columns=["mpn", "mpn"])
    with pytest.raises(UnknownColumnError):
        to_xlsx(_bom(), columns=["mpn", "mpn"])


def test_unknown_ids_in_the_message_are_bounded():
    many = ",".join(f"x{i}" + "y" * 100 for i in range(25))
    with pytest.raises(UnknownColumnError) as err:
        parse_columns(many)
    msg = str(err.value)
    assert "and 15 more" in msg
    assert "y" * 41 not in msg
    assert "x9" in msg
    assert "x10" not in msg
    assert len(msg) < 800
