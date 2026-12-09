"""Table captioning and Word SEQ/REF cross-reference fields, symmetric with figures."""
from __future__ import annotations

import copy
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from butterpaper.docx_xml import (
    M,
    W,
    bookmark_element,
    field_runs,
    paragraph_text,
    register_namespaces,
    replace_plain_matches_in_paragraph,
    rewrite_package,
    run_with_text,
    serialize_word_xml,
    set_paragraph_property,
    text_width_twips_from_root,
)

TABLE_ANCHOR_RE = re.compile(
    r"^(?P<lead>[ \t]*(?:Table)?:[ \t]*)\[table:(?P<num>[1-9]\d*)\][ \t]*$",
    re.M,
)
TABLE_NOTE_RE = re.compile(
    r"^(?:注\s*[：:]|说明\s*[：:]|资料来源\s*[：:]|数据来源\s*[：:]|notes?\s*:|sources?\s*:)",
    re.I,
)


def load_table_manifest(path: Path) -> list[dict[str, object]]:
    """Load and validate reusable table caption / cross-reference metadata."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read table manifest {path}: {error}") from error
    rows = payload.get("tables") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("Table manifest must contain a non-empty 'tables' array.")

    tables: list[dict[str, object]] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each table manifest entry must be a JSON object.")
        number = row.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError("Each table needs a positive integer 'number'.")
        if number in seen:
            raise ValueError(f"Duplicate table number in manifest: {number}.")
        seen.add(number)
        caption = row.get("caption")
        title_en = row.get("title_en")
        if not isinstance(caption, str) or not caption.strip():
            raise ValueError(f"Table {number} needs non-empty caption text.")
        if title_en is not None and (not isinstance(title_en, str) or not title_en.strip()):
            raise ValueError(f"Table {number} title_en must be non-empty text when provided.")
        prefixes = row.get("reference_prefixes", ["表", "Table", "Tab."])
        if (
            not isinstance(prefixes, list)
            or not prefixes
            or not all(isinstance(prefix, str) and prefix for prefix in prefixes)
        ):
            raise ValueError(
                f"Table {number} reference_prefixes must be a non-empty string array."
            )
        label = row.get("caption_label", "表")
        english_label = row.get("english_caption_label", "Table")
        sequence = row.get("sequence", "Table")
        if not isinstance(label, str) or not label:
            raise ValueError(f"Table {number} caption_label must be a non-empty string.")
        if not isinstance(english_label, str) or not english_label:
            raise ValueError(f"Table {number} english_caption_label must be a non-empty string.")
        if not isinstance(sequence, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", sequence):
            raise ValueError(f"Table {number} sequence must be a Word sequence name.")
        tables.append(
            {
                "number": number,
                "caption": caption.strip(),
                "title_en": title_en.strip() if isinstance(title_en, str) else None,
                "reference_prefixes": prefixes,
                "caption_label": label,
                "english_caption_label": english_label,
                "sequence": sequence,
            }
        )
    tables.sort(key=lambda table: int(table["number"]))
    sequences = {str(table["sequence"]) for table in tables}
    if len(sequences) != 1:
        raise ValueError("All tables in one manifest must use the same sequence name.")
    return tables


def table_reference_pattern(table: dict[str, object]) -> re.Pattern[str]:
    prefixes = sorted(table["reference_prefixes"], key=len, reverse=True)
    alternatives = "|".join(re.escape(prefix) for prefix in prefixes)
    number = int(table["number"])
    return re.compile(rf"(?P<prefix>{alternatives})(?P<space>\s*){number}(?!\d)")


def prepare_table_anchors_in_markdown(markdown: str, tables: list[dict[str, object]]) -> tuple[str, bool]:
    """Replace explicit `Table: [table:N]` / `: [table:N]` anchors with deterministic caption markers.

    Returns (transformed_markdown, used_explicit_anchors). If no explicit `[table:N]` anchors are
    present, returns the unchanged Markdown and False so DOCX post-processing binds top-level
    content tables in strict 1..N document order.
    """
    expected_numbers = {int(t["number"]) for t in tables}
    found_numbers: list[int] = []

    def _sub(match: re.Match[str]) -> str:
        num = int(match.group("num"))
        found_numbers.append(num)
        return f"{match.group('lead')}DOCX_TABLE_CAPTION_{num}"

    transformed = TABLE_ANCHOR_RE.sub(_sub, markdown)
    if not found_numbers:
        return markdown, False

    if len(found_numbers) != len(set(found_numbers)):
        raise ValueError("Duplicate [table:N] anchor found in Markdown.")
    found_set = set(found_numbers)
    unknown = sorted(found_set - expected_numbers)
    missing = sorted(expected_numbers - found_set)
    if unknown:
        raise ValueError(f"Markdown contains [table:N] anchor(s) absent from table manifest: {unknown}")
    if missing:
        raise ValueError(f"Table manifest entry/entries lack [table:N] anchor(s) in Markdown: {missing}")
    return transformed, True


def _make_table_caption_paragraph() -> ET.Element:
    paragraph = ET.Element(f"{W}p")
    ppr = ET.SubElement(paragraph, f"{W}pPr")
    ET.SubElement(ppr, f"{W}pStyle", {f"{W}val": "TableCaption"})
    return paragraph


def _is_content_table(tbl: ET.Element) -> bool:
    return tbl.find(f".//{M}oMathPara") is None


def add_table_fields(
    docx_path: Path,
    tables: list[dict[str, object]],
    explicit_anchors: bool = False,
    require_references: bool = True,
) -> None:
    """Turn table captions and prose references into Word SEQ/REF fields.

    Must run BEFORE `restore_equation_tags` so numbered display-equation layout tables are not
    counted as content tables.
    """
    document_name = "word/document.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw = source_zip.read(document_name)
    register_namespaces(raw)
    root = ET.fromstring(raw)
    body = root.find(f"{W}body")
    if body is None:
        raise ValueError("DOCX word/document.xml is missing w:body.")

    bookmarks = [element for element in root.iter(f"{W}bookmarkStart")]
    used_ids = [int(item.get(f"{W}id", "0")) for item in bookmarks]
    next_id = max(used_ids, default=0) + 1
    used_names = {item.get(f"{W}name", "") for item in bookmarks}
    sequence = str(tables[0]["sequence"])
    caption_paragraphs_set: set[ET.Element] = set()
    caption_hits: set[int] = set()
    reference_hits = {int(table["number"]): 0 for table in tables}

    if not explicit_anchors:
        content_tables = [child for child in list(body) if child.tag == f"{W}tbl" and _is_content_table(child)]
        if len(content_tables) != len(tables):
            raise ValueError(
                f"Table manifest lists {len(tables)} table(s), but DOCX contains "
                f"{len(content_tables)} top-level content table(s). "
                "Add explicit `Table: [table:N]` anchors or align manifest count with Markdown tables."
            )
        for table_meta, tbl_elem in zip(tables, content_tables):
            number = int(table_meta["number"])
            idx = list(body).index(tbl_elem)
            # Reuse an existing preceding TableCaption paragraph if Pandoc created one; otherwise insert one.
            prev = body[idx - 1] if idx > 0 else None
            prev_style = None
            if prev is not None and prev.tag == f"{W}p":
                ppr = prev.find(f"{W}pPr")
                ps = ppr.find(f"{W}pStyle") if ppr is not None else None
                prev_style = ps.get(f"{W}val") if ps is not None else None
            if prev is not None and prev_style == "TableCaption":
                caption_p = prev
                for child in list(caption_p):
                    if child.tag != f"{W}pPr":
                        caption_p.remove(child)
            else:
                caption_p = _make_table_caption_paragraph()
                body.insert(idx, caption_p)
            caption_p.append(run_with_text(f"DOCX_TABLE_CAPTION_{number}", None))

    paragraphs = list(root.iter(f"{W}p"))
    for table_meta in tables:
        number = int(table_meta["number"])
        marker = f"DOCX_TABLE_CAPTION_{number}"
        matched_captions = [p for p in paragraphs if paragraph_text(p).strip() == marker]
        if len(matched_captions) != 1:
            raise ValueError(
                f"Expected one generated caption marker for table {number}; "
                f"found {len(matched_captions)}."
            )
        caption = matched_captions[0]
        caption_run = next(
            (run for run in caption.iter(f"{W}r") if marker in paragraph_text(run)),
            None,
        )
        if caption_run is None:
            raise ValueError(f"Could not locate caption text run for table {number}.")
        run_properties = caption_run.find(f"{W}rPr")
        parent = next((candidate for candidate in caption.iter() if caption_run in list(candidate)), None)
        if parent is None:
            raise ValueError(f"Could not locate caption run parent for table {number}.")
        insertion_index = list(parent).index(caption_run)
        parent.remove(caption_run)

        bookmark_name = f"_BPTable{number}"
        if bookmark_name in used_names:
            raise ValueError(f"Word bookmark already exists: {bookmark_name}")
        bookmark_id = next_id
        next_id += 1
        used_names.add(bookmark_name)

        label_text = str(table_meta["caption_label"])
        caption_text = str(table_meta["caption"])
        lead_text = f"{label_text} " if label_text.isascii() else label_text
        trail_text = f". {caption_text}" if label_text.isascii() else f" {caption_text}"
        caption_parts: list[ET.Element] = [
            run_with_text(lead_text, run_properties),
            bookmark_element(bookmark_name, bookmark_id, True),
            *field_runs(f"SEQ {sequence} \\* ARABIC", str(number), run_properties),
            bookmark_element(bookmark_name, bookmark_id, False),
            run_with_text(trail_text, run_properties),
        ]
        for offset, part in enumerate(caption_parts):
            parent.insert(insertion_index + offset, part)
        caption_paragraphs_set.add(caption)
        caption_hits.add(number)

        # Also clean up Pandoc's w:tblCaption accessibility attribute if it still holds the marker
        for tbl_caption in root.iter(f"{W}tblCaption"):
            if tbl_caption.get(f"{W}val") == marker:
                tbl_caption.set(
                    f"{W}val",
                    f"{lead_text}{number}{trail_text}",
                )

        title_en = table_meta.get("title_en")
        if title_en:
            caption_parent = next(
                (candidate for candidate in root.iter() if caption in list(candidate)),
                None,
            )
            if caption_parent is None:
                raise ValueError(f"Could not locate caption paragraph parent for table {number}.")
            english_caption = copy.deepcopy(caption)
            for child in list(english_caption):
                if child.tag != f"{W}pPr":
                    english_caption.remove(child)
            english_properties = next(
                (
                    run.find(f"{W}rPr")
                    for run in caption.iter(f"{W}r")
                    if run.find(f"{W}rPr") is not None
                ),
                run_properties,
            )
            english_parts = [
                run_with_text(f"{table_meta['english_caption_label']} ", english_properties),
                *field_runs(
                    f"REF {bookmark_name} \\h \\* MERGEFORMAT",
                    str(number),
                    english_properties,
                ),
                run_with_text(f". {title_en}", english_properties),
            ]
            for part in english_parts:
                english_caption.append(part)
            caption_parent.insert(list(caption_parent).index(caption) + 1, english_caption)
            caption_paragraphs_set.add(english_caption)

    # Replace prose table references while preserving prefixes and skipping existing fields/captions
    def _find_next_table_match(combined: str):
        candidates: list[tuple[int, int, re.Match[str]]] = []
        for table_meta in tables:
            match = table_reference_pattern(table_meta).search(combined)
            if match:
                candidates.append((match.start(), int(table_meta["number"]), match))
        if not candidates:
            return None
        _, number, match = min(candidates, key=lambda item: item[0])
        prefix_text = match.group("prefix") + match.group("space")

        def _build(first_rpr: ET.Element | None, _last_rpr: ET.Element | None) -> list[ET.Element]:
            reference_hits[number] += 1
            return [
                run_with_text(prefix_text, first_rpr),
                *field_runs(f"REF _BPTable{number} \\h \\* MERGEFORMAT", str(number), first_rpr),
            ]

        return match.start(), match.end(), _build

    for paragraph in list(root.iter(f"{W}p")):
        if paragraph in caption_paragraphs_set:
            continue
        replace_plain_matches_in_paragraph(paragraph, _find_next_table_match)

    if require_references:
        missing_references = [number for number, count in reference_hits.items() if count == 0]
        if missing_references:
            raise ValueError(
                "No Word cross-reference field was generated for table(s): "
                + ", ".join(str(number) for number in missing_references)
            )
    if caption_hits != set(reference_hits):
        raise ValueError("Not all manifest tables received a generated caption.")

    rewrite_package(
        docx_path,
        {document_name: serialize_word_xml(root)},
    )


def apply_table_notes(docx_path: Path) -> int:
    """Style up to 2 table-note paragraphs immediately following each content table."""
    document_name = "word/document.xml"
    styles_name = "word/styles.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw_doc = source_zip.read(document_name)
        has_table_note_style = False
        if styles_name in source_zip.namelist():
            styles_root = ET.fromstring(source_zip.read(styles_name))
            has_table_note_style = any(
                st.get(f"{W}type") == "paragraph" and st.get(f"{W}styleId") == "TableNote"
                for st in styles_root.findall(f"{W}style")
            )

    register_namespaces(raw_doc)
    root = ET.fromstring(raw_doc)
    body = root.find(f"{W}body")
    if body is None:
        return 0

    children = list(body)
    count = 0
    for idx, child in enumerate(children):
        if child.tag != f"{W}tbl" or not _is_content_table(child):
            continue
        notes: list[ET.Element] = []
        for offset in (1, 2):
            if idx + offset >= len(children):
                break
            sib = children[idx + offset]
            if sib.tag != f"{W}p":
                break
            if not TABLE_NOTE_RE.match(paragraph_text(sib).strip()):
                break
            notes.append(sib)

        for note_idx, note_p in enumerate(notes):
            ppr = note_p.find(f"{W}pPr")
            if ppr is None:
                ppr = ET.Element(f"{W}pPr")
                note_p.insert(0, ppr)
            if has_table_note_style:
                set_paragraph_property(ppr, "pStyle", {f"{W}val": "TableNote"})
            set_paragraph_property(
                ppr,
                "spacing",
                {
                    f"{W}before": "40" if note_idx == 0 else "0",
                    f"{W}after": "20" if note_idx + 1 < len(notes) else "120",
                    f"{W}line": "276",
                    f"{W}lineRule": "auto",
                },
            )
            set_paragraph_property(ppr, "ind", {f"{W}left": "0", f"{W}firstLine": "0"})
            set_paragraph_property(ppr, "jc", {f"{W}val": "left"})

            if not has_table_note_style:
                for run in note_p.findall(f"{W}r"):
                    rpr = run.find(f"{W}rPr")
                    if rpr is None:
                        rpr = ET.Element(f"{W}rPr")
                        run.insert(0, rpr)
                    for tag_name in ("sz", "szCs"):
                        el = rpr.find(f"{W}{tag_name}")
                        if el is None:
                            el = ET.SubElement(rpr, f"{W}{tag_name}")
                        el.set(f"{W}val", "19")
            count += 1

    if count > 0:
        rewrite_package(
            docx_path,
            {document_name: serialize_word_xml(root)},
        )
    return count


_TBL_PR_ORDER = [
    "tblStyle", "tblpPr", "tblOverlap", "bidiVisual",
    "tblStyleRowBandSize", "tblStyleColBandSize", "tblW", "jc",
    "tblCellSpacing", "tblInd", "tblBorders", "shd", "tblLayout",
    "tblCellMar", "tblLook", "tblCaption", "tblDescription",
]
_TR_PR_ORDER = [
    "cnfStyle", "divId", "gridBefore", "gridAfter", "wBefore", "wAfter",
    "cantSplit", "trHeight", "tblHeader", "tblCellSpacing", "jc", "hidden",
]
_TC_PR_ORDER = [
    "cnfStyle", "tcW", "gridSpan", "hMerge", "vMerge", "tcBorders",
    "shd", "noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark",
]
_R_PR_ORDER = [
    "rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps",
    "strike", "dstrike", "outline", "shadow", "emboss", "imprint",
    "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing",
    "w", "kern", "position", "sz", "szCs",
]


def _set_ordered_element(
    parent: ET.Element,
    order: list[str],
    name: str,
    attributes: dict[str, str] | None = None,
) -> ET.Element:
    tag = f"{W}{name}"
    element = parent.find(tag)
    if element is None:
        target_idx = order.index(name)
        insert_at = len(parent)
        for idx, child in enumerate(parent):
            local = child.tag[len(W):] if child.tag.startswith(W) else ""
            if local in order and order.index(local) > target_idx:
                insert_at = idx
                break
        element = ET.Element(tag)
        parent.insert(insert_at, element)
    if attributes is not None:
        element.attrib.clear()
        element.attrib.update(attributes)
    return element


def _scale_column_widths(raw_widths: list[int], target_width: int) -> list[int]:
    if not raw_widths:
        return [target_width]
    clean = [max(w, 1) for w in raw_widths]
    total = sum(clean)
    scaled = [max(1, round(w * target_width / total)) for w in clean]
    diff = target_width - sum(scaled)
    if diff != 0:
        widest_idx = max(range(len(scaled)), key=lambda idx: scaled[idx])
        scaled[widest_idx] = max(1, scaled[widest_idx] + diff)
    return scaled


def format_content_tables(
    docx_path: Path,
    *,
    cell_align: str = "center",
    font_size_half_pt: int | None = 21,
    style_mode: str = "three_line",
) -> int:
    """Center top-level content tables at full text width with crisp three-line borders and cell padding."""
    if style_mode == "none":
        return 0
    if style_mode != "three_line":
        raise ValueError(f"Unsupported table style_mode: {style_mode!r}")
    if cell_align not in {"center", "preserve", "left"}:
        raise ValueError(f"Unsupported table cell_align: {cell_align!r}")

    document_name = "word/document.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw = source_zip.read(document_name)
    register_namespaces(raw)
    root = ET.fromstring(raw)
    body = root.find(f"{W}body")
    if body is None:
        return 0

    content_tables = [
        child for child in list(body) if child.tag == f"{W}tbl" and _is_content_table(child)
    ]
    if not content_tables:
        return 0

    text_width = text_width_twips_from_root(root)

    for tbl in content_tables:
        tbl_pr = tbl.find(f"{W}tblPr")
        if tbl_pr is None:
            tbl_pr = ET.Element(f"{W}tblPr")
            tbl.insert(0, tbl_pr)
        _set_ordered_element(tbl_pr, _TBL_PR_ORDER, "tblW", {f"{W}w": str(text_width), f"{W}type": "dxa"})
        _set_ordered_element(tbl_pr, _TBL_PR_ORDER, "jc", {f"{W}val": "center"})
        _set_ordered_element(tbl_pr, _TBL_PR_ORDER, "tblInd", {f"{W}w": "0", f"{W}type": "dxa"})
        _set_ordered_element(tbl_pr, _TBL_PR_ORDER, "tblLayout", {f"{W}type": "fixed"})

        borders = _set_ordered_element(tbl_pr, _TBL_PR_ORDER, "tblBorders", {})
        borders.clear()
        ET.SubElement(borders, f"{W}top", {f"{W}val": "single", f"{W}sz": "12", f"{W}space": "0", f"{W}color": "000000"})
        ET.SubElement(borders, f"{W}left", {f"{W}val": "nil"})
        ET.SubElement(borders, f"{W}bottom", {f"{W}val": "single", f"{W}sz": "12", f"{W}space": "0", f"{W}color": "000000"})
        ET.SubElement(borders, f"{W}right", {f"{W}val": "nil"})
        ET.SubElement(borders, f"{W}insideH", {f"{W}val": "nil"})
        ET.SubElement(borders, f"{W}insideV", {f"{W}val": "nil"})

        cell_mar = _set_ordered_element(tbl_pr, _TBL_PR_ORDER, "tblCellMar", {})
        cell_mar.clear()
        for edge, w_val in (("top", "60"), ("left", "120"), ("bottom", "60"), ("right", "120")):
            ET.SubElement(cell_mar, f"{W}{edge}", {f"{W}w": w_val, f"{W}type": "dxa"})

        rows = tbl.findall(f"{W}tr")
        if not rows:
            continue

        grid = tbl.find(f"{W}tblGrid")
        if grid is None:
            grid = ET.Element(f"{W}tblGrid")
            tbl.insert(list(tbl).index(tbl_pr) + 1, grid)
        raw_cols = []
        for col in grid.findall(f"{W}gridCol"):
            try:
                raw_cols.append(int(col.get(f"{W}w", "0")))
            except ValueError:
                raw_cols.append(0)
        if not raw_cols or all(w <= 0 for w in raw_cols):
            first_spans = 0
            for tc in rows[0].findall(f"{W}tc"):
                gs = tc.find(f"{W}tcPr/{W}gridSpan")
                first_spans += int(gs.get(f"{W}val", "1")) if gs is not None else 1
            raw_cols = [1] * max(first_spans, 1)

        scaled_widths = _scale_column_widths(raw_cols, text_width)
        grid.clear()
        for w_val in scaled_widths:
            ET.SubElement(grid, f"{W}gridCol", {f"{W}w": str(w_val)})

        header_indices: set[int] = {0}
        for r_idx in range(1, len(rows)):
            if rows[r_idx].find(f"{W}trPr/{W}tblHeader") is not None:
                header_indices.add(r_idx)
            else:
                break
        last_header_idx = max(header_indices)

        for r_idx, tr in enumerate(rows):
            tr_pr = tr.find(f"{W}trPr")
            if tr_pr is None:
                tr_pr = ET.Element(f"{W}trPr")
                tr.insert(0, tr_pr)
            _set_ordered_element(tr_pr, _TR_PR_ORDER, "cantSplit", {})
            if r_idx in header_indices:
                _set_ordered_element(tr_pr, _TR_PR_ORDER, "tblHeader", {})

            col_cursor = 0
            is_header = r_idx in header_indices
            for tc in tr.findall(f"{W}tc"):
                tc_pr = tc.find(f"{W}tcPr")
                if tc_pr is None:
                    tc_pr = ET.Element(f"{W}tcPr")
                    tc.insert(0, tc_pr)
                gs_el = tc_pr.find(f"{W}gridSpan")
                span = max(1, int(gs_el.get(f"{W}val", "1"))) if gs_el is not None else 1
                cell_w = sum(scaled_widths[col_cursor : col_cursor + span]) or scaled_widths[min(col_cursor, len(scaled_widths) - 1)]
                col_cursor += span

                _set_ordered_element(tc_pr, _TC_PR_ORDER, "tcW", {f"{W}w": str(cell_w), f"{W}type": "dxa"})
                _set_ordered_element(tc_pr, _TC_PR_ORDER, "vAlign", {f"{W}val": "center"})
                if r_idx == last_header_idx:
                    tc_borders = _set_ordered_element(tc_pr, _TC_PR_ORDER, "tcBorders", {})
                    tc_borders.clear()
                    ET.SubElement(
                        tc_borders,
                        f"{W}bottom",
                        {f"{W}val": "single", f"{W}sz": "6", f"{W}space": "0", f"{W}color": "000000"},
                    )

                for cell_p in tc.findall(f"{W}p"):
                    ppr = cell_p.find(f"{W}pPr")
                    if ppr is None:
                        ppr = ET.Element(f"{W}pPr")
                        cell_p.insert(0, ppr)
                    existing_jc = ppr.find(f"{W}jc")
                    existing_jc_val = existing_jc.get(f"{W}val") if existing_jc is not None else None
                    if cell_align == "center":
                        target_jc = "center"
                    elif cell_align == "preserve":
                        target_jc = existing_jc_val if existing_jc_val in {"left", "right", "center"} else ("center" if is_header else "left")
                    else:
                        target_jc = "center" if is_header else "left"
                    set_paragraph_property(ppr, "jc", {f"{W}val": target_jc})
                    set_paragraph_property(ppr, "ind", {f"{W}left": "0", f"{W}firstLine": "0"})
                    set_paragraph_property(
                        ppr,
                        "spacing",
                        {f"{W}before": "40", f"{W}after": "40", f"{W}line": "276", f"{W}lineRule": "auto"},
                    )
                    for run in cell_p.iter(f"{W}r"):
                        rpr = run.find(f"{W}rPr")
                        if rpr is None:
                            rpr = ET.Element(f"{W}rPr")
                            run.insert(0, rpr)
                        if font_size_half_pt is not None:
                            _set_ordered_element(rpr, _R_PR_ORDER, "sz", {f"{W}val": str(font_size_half_pt)})
                            _set_ordered_element(rpr, _R_PR_ORDER, "szCs", {f"{W}val": str(font_size_half_pt)})
                        if is_header:
                            _set_ordered_element(rpr, _R_PR_ORDER, "b", {})
                            _set_ordered_element(rpr, _R_PR_ORDER, "bCs", {})

    rewrite_package(
        docx_path,
        {document_name: serialize_word_xml(root)},
    )
    return len(content_tables)
