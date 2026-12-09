#!/usr/bin/env python3
"""Deterministically patch a Pandoc reference.docx to produce Butterpaper's academic-zh profile."""
from __future__ import annotations

import argparse
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from butterpaper.docx_xml import W, register_namespaces, rewrite_package, set_paragraph_property

LATIN_FONT = "Times New Roman"
EAST_ASIA_FONT = "宋体"


def _ensure_child(parent: ET.Element, tag: str) -> ET.Element:
    child = parent.find(tag)
    if child is None:
        child = ET.SubElement(parent, tag)
    return child


def _set_rpr(
    style: ET.Element,
    *,
    sz: int,
    bold: bool | None = None,
    italic: bool | None = None,
    color: str = "000000",
    latin: str = LATIN_FONT,
    east_asia: str = EAST_ASIA_FONT,
) -> None:
    rpr = _ensure_child(style, f"{W}rPr")
    rpr.clear()
    rfonts = ET.SubElement(rpr, f"{W}rFonts")
    rfonts.set(f"{W}ascii", latin)
    rfonts.set(f"{W}hAnsi", latin)
    rfonts.set(f"{W}eastAsia", east_asia)
    rfonts.set(f"{W}cs", latin)
    if bold is True:
        ET.SubElement(rpr, f"{W}b")
        ET.SubElement(rpr, f"{W}bCs")
    elif bold is False:
        ET.SubElement(rpr, f"{W}b", {f"{W}val": "0"})
        ET.SubElement(rpr, f"{W}bCs", {f"{W}val": "0"})
    if italic is True:
        ET.SubElement(rpr, f"{W}i")
        ET.SubElement(rpr, f"{W}iCs")
    elif italic is False:
        ET.SubElement(rpr, f"{W}i", {f"{W}val": "0"})
        ET.SubElement(rpr, f"{W}iCs", {f"{W}val": "0"})
    ET.SubElement(rpr, f"{W}color", {f"{W}val": color})
    ET.SubElement(rpr, f"{W}sz", {f"{W}val": str(sz)})
    ET.SubElement(rpr, f"{W}szCs", {f"{W}val": str(sz)})


def _set_ppr(
    style: ET.Element,
    *,
    before: int,
    after: int,
    line: int = 360,
    jc: str = "left",
    ind: dict[str, str] | None = None,
    keep_next: bool = False,
    keep_lines: bool = False,
    outline_lvl: int | None = None,
    remove_num_pr: bool = False,
) -> None:
    ppr = _ensure_child(style, f"{W}pPr")
    if remove_num_pr:
        num = ppr.find(f"{W}numPr")
        if num is not None:
            ppr.remove(num)
    if keep_next:
        set_paragraph_property(ppr, "keepNext", {})
    if keep_lines:
        set_paragraph_property(ppr, "keepLines", {})
    set_paragraph_property(
        ppr,
        "spacing",
        {
            f"{W}before": str(before),
            f"{W}after": str(after),
            f"{W}line": str(line),
            f"{W}lineRule": "auto",
        },
    )
    if ind is not None:
        set_paragraph_property(ppr, "ind", {f"{W}{k}": v for k, v in ind.items()})
    set_paragraph_property(ppr, "jc", {f"{W}val": jc})
    if outline_lvl is not None:
        set_paragraph_property(ppr, "outlineLvl", {f"{W}val": str(outline_lvl)})


def patch_academic_zh_styles(styles_root: ET.Element) -> None:
    """Fix heading hierarchy, Title size, Heading4 explicit fonts, TableCaption, FirstParagraph, Bibliography."""
    by_id = {style.get(f"{W}styleId"): style for style in styles_root.findall(f"{W}style")}

    # Title (18 pt) > Heading1 (16 pt) > Heading2 (14 pt) > Heading3 (13 pt) > Heading4 (12 pt bold) > Body (12 pt)
    if "Title" in by_id:
        _set_ppr(by_id["Title"], before=120, after=120, line=360, jc="center", ind={"left": "0", "firstLine": "0"})
        _set_rpr(by_id["Title"], sz=36, bold=True, italic=False)

    if "Subtitle" in by_id:
        _set_ppr(
            by_id["Subtitle"],
            before=0,
            after=120,
            line=360,
            jc="center",
            ind={"left": "0", "firstLine": "0"},
            remove_num_pr=True,
        )
        _set_rpr(by_id["Subtitle"], sz=28, bold=False, italic=False)

    headings = [
        ("Heading1", 32, True, 360, 120, 0),
        ("Heading2", 28, True, 240, 80, 1),
        ("Heading3", 26, True, 160, 60, 2),
        ("Heading4", 24, True, 120, 40, 3),
        ("Heading5", 24, False, 80, 40, 4),
        ("Heading6", 24, False, 60, 40, 5),
    ]
    for style_id, sz, bold, before, after, lvl in headings:
        if style_id in by_id:
            _set_ppr(
                by_id[style_id],
                before=before,
                after=after,
                line=360,
                jc="left",
                ind={"left": "0", "firstLine": "0"},
                keep_next=True,
                keep_lines=True,
                outline_lvl=lvl,
            )
            _set_rpr(by_id[style_id], sz=sz, bold=bold, italic=False)

    # FirstParagraph inherits BodyText's 2-character first-line indent
    if "FirstParagraph" in by_id:
        ppr = by_id["FirstParagraph"].find(f"{W}pPr")
        if ppr is not None:
            ind = ppr.find(f"{W}ind")
            if ind is not None:
                ppr.remove(ind)

    # Figure & CaptionedFigure: centered, zero first-line indent (overrides Normal's 480 twips)
    if "Figure" in by_id:
        _set_ppr(
            by_id["Figure"],
            before=120,
            after=60,
            line=240,
            jc="center",
            ind={"left": "0", "firstLine": "0"},
        )
    if "CaptionedFigure" in by_id:
        _set_ppr(
            by_id["CaptionedFigure"],
            before=120,
            after=60,
            line=240,
            jc="center",
            ind={"left": "0", "firstLine": "0"},
            keep_next=True,
            keep_lines=True,
        )

    # ImageCaption: centered, 10 pt, regular, zero indent (matches TableCaption alignment)
    if "ImageCaption" in by_id:
        _set_ppr(
            by_id["ImageCaption"],
            before=40,
            after=60,
            line=300,
            jc="center",
            ind={"left": "0", "firstLine": "0"},
        )
        _set_rpr(by_id["ImageCaption"], sz=20, bold=False, italic=False)

    # TableCaption: centered, bold, non-italic, 10.5 pt, keepNext with table
    if "TableCaption" in by_id:
        _set_ppr(
            by_id["TableCaption"],
            before=120,
            after=60,
            line=300,
            jc="center",
            ind={"left": "0", "firstLine": "0"},
            keep_next=True,
            keep_lines=True,
        )
        _set_rpr(by_id["TableCaption"], sz=21, bold=True, italic=False)

    # Bibliography: hanging indent (not firstLine) + matching 420 twips tab stop, 10.5 pt, 1.25x spacing
    if "Bibliography" in by_id:
        _set_ppr(
            by_id["Bibliography"],
            before=0,
            after=0,
            line=300,
            jc="both",
            ind={"left": "420", "hanging": "420"},
        )
        bib_ppr = _ensure_child(by_id["Bibliography"], f"{W}pPr")
        set_paragraph_property(bib_ppr, "tabs", {})
        tabs_el = bib_ppr.find(f"{W}tabs")
        assert tabs_el is not None
        tabs_el.clear()
        ET.SubElement(tabs_el, f"{W}tab", {f"{W}val": "left", f"{W}pos": "420"})
        _set_rpr(by_id["Bibliography"], sz=21, bold=False, italic=False)

    # Table style (type="table"): centered three-line table (top/bottom 1.5 pt = sz 12, mid 0.75 pt = sz 6)
    table_style = by_id.get("Table")
    if table_style is not None and table_style.get(f"{W}type") == "table":
        for child in list(table_style):
            if child.tag in {f"{W}tblPr", f"{W}tblStylePr"}:
                table_style.remove(child)
        tbl_pr = ET.SubElement(table_style, f"{W}tblPr")
        ET.SubElement(tbl_pr, f"{W}jc", {f"{W}val": "center"})
        ET.SubElement(tbl_pr, f"{W}tblInd", {f"{W}w": "0", f"{W}type": "dxa"})
        borders = ET.SubElement(tbl_pr, f"{W}tblBorders")
        ET.SubElement(borders, f"{W}top", {f"{W}val": "single", f"{W}sz": "12", f"{W}space": "0", f"{W}color": "000000"})
        ET.SubElement(borders, f"{W}left", {f"{W}val": "nil"})
        ET.SubElement(borders, f"{W}bottom", {f"{W}val": "single", f"{W}sz": "12", f"{W}space": "0", f"{W}color": "000000"})
        ET.SubElement(borders, f"{W}right", {f"{W}val": "nil"})
        ET.SubElement(borders, f"{W}insideH", {f"{W}val": "nil"})
        ET.SubElement(borders, f"{W}insideV", {f"{W}val": "nil"})
        cell_mar = ET.SubElement(tbl_pr, f"{W}tblCellMar")
        for edge, w_val in (("top", "60"), ("left", "120"), ("bottom", "60"), ("right", "120")):
            ET.SubElement(cell_mar, f"{W}{edge}", {f"{W}w": w_val, f"{W}type": "dxa"})

        first_row = ET.SubElement(table_style, f"{W}tblStylePr", {f"{W}type": "firstRow"})
        fr_tbl_pr = ET.SubElement(first_row, f"{W}tblPr")
        ET.SubElement(fr_tbl_pr, f"{W}jc", {f"{W}val": "center"})
        fr_tr_pr = ET.SubElement(first_row, f"{W}trPr")
        ET.SubElement(fr_tr_pr, f"{W}jc", {f"{W}val": "center"})
        fr_tc_pr = ET.SubElement(first_row, f"{W}tcPr")
        fr_borders = ET.SubElement(fr_tc_pr, f"{W}tcBorders")
        ET.SubElement(fr_borders, f"{W}bottom", {f"{W}val": "single", f"{W}sz": "6", f"{W}space": "0", f"{W}color": "000000"})
        ET.SubElement(fr_tc_pr, f"{W}vAlign", {f"{W}val": "center"})

    # TableNote: left-aligned, 9.5 pt, no first-line indent, compact spacing below three-line tables
    table_note = by_id.get("TableNote")
    if table_note is None:
        table_note = ET.SubElement(
            styles_root,
            f"{W}style",
            {f"{W}type": "paragraph", f"{W}customStyle": "1", f"{W}styleId": "TableNote"},
        )
        ET.SubElement(table_note, f"{W}name", {f"{W}val": "Table Note"})
        ET.SubElement(table_note, f"{W}basedOn", {f"{W}val": "Normal"})
    _set_ppr(
        table_note,
        before=40,
        after=120,
        line=276,
        jc="left",
        ind={"left": "0", "firstLine": "0"},
    )
    _set_rpr(table_note, sz=19, bold=False, italic=False)


def rebuild_reference_docx(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != target.resolve():
        shutil.copyfile(source, target)
    with zipfile.ZipFile(target, "r") as z:
        raw = z.read("word/styles.xml")
    register_namespaces(raw)
    styles_root = ET.fromstring(raw)
    patch_academic_zh_styles(styles_root)
    rewrite_package(
        target,
        {"word/styles.xml": ET.tostring(styles_root, encoding="utf-8", xml_declaration=True)},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Input reference.docx to patch")
    parser.add_argument("target", type=Path, help="Output patched reference.docx")
    args = parser.parse_args()
    rebuild_reference_docx(args.source, args.target)
    print(f"Rebuilt {args.target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
