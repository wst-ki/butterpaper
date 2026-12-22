#!/usr/bin/env python3
"""Deterministic Markdown-to-DOCX converter with fixed profiles, figures, tables, equations, and Zotero fields."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from butterpaper.chapters import assemble_chapters
from butterpaper.docx_xml import (
    CP,
    CP_NS,
    M,
    VT_NS,
    W,
    bookmark_element,
    docx_text_width_mm,
    field_runs,
    find_pandoc,
    paragraph_text,
    register_namespaces,
    replace_plain_matches_in_paragraph,
    rewrite_package,
    run_with_text,
    serialize_opc_xml,
    serialize_word_xml,
    set_paragraph_property,
    text_width_twips_from_root,
)
from butterpaper.frontmatter import load_butterpaper_config
from butterpaper.inline_assets import extract_inline_figures, extract_inline_tables
from butterpaper.profiles import DEFAULT_CSL_PATH, DEFAULT_PROFILE, get_profile, resolve_reference_docx
from butterpaper.tables import (
    add_table_fields,
    apply_table_notes,
    format_content_tables,
    load_table_manifest,
    prepare_table_anchors_in_markdown,
)
from butterpaper.zotero_filter import resolve_zotero_filter


def equation_tags(markdown: str) -> list[str | None]:
    """Return one optional visible label for each standalone $$...$$ block."""
    blocks: list[str] = []
    current: list[str] | None = None
    fence: tuple[str, int] | None = None

    for line in markdown.splitlines():
        fence_match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if current is None and fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = (marker[0], len(marker))
            elif marker[0] == fence[0] and len(marker) >= fence[1]:
                fence = None
            continue
        if fence is not None:
            continue

        if current is None:
            if line.strip() == "$$":
                current = []
            else:
                single_line = re.fullmatch(r"\s*\$\$(.*?)\$\$\s*", line)
                if single_line:
                    blocks.append(single_line.group(1))
        elif line.strip() == "$$":
            blocks.append("\n".join(current))
            current = None
        else:
            current.append(line)

    if current is not None:
        raise ValueError("Markdown contains an unclosed standalone $$ math block.")

    labels: list[str | None] = []
    tag_pattern = re.compile(r"\\tag(\*)?\s*\{([^{}]+)\}")
    for block in blocks:
        match = tag_pattern.search(block)
        if not match:
            labels.append(None)
            continue
        value = match.group(2).strip()
        labels.append(value if match.group(1) else f"({value})")
    return labels


def _equation_paragraph(source: ET.Element, alignment: str) -> ET.Element:
    paragraph = copy.deepcopy(source)
    properties = paragraph.find(f"{W}pPr")
    if properties is None:
        properties = ET.Element(f"{W}pPr")
        paragraph.insert(0, properties)
    tabs = properties.find(f"{W}tabs")
    if tabs is not None:
        properties.remove(tabs)
    set_paragraph_property(
        properties,
        "spacing",
        {f"{W}before": "80", f"{W}after": "80", f"{W}line": "240", f"{W}lineRule": "auto"},
    )
    set_paragraph_property(
        properties,
        "ind",
        {f"{W}left": "0", f"{W}right": "0", f"{W}firstLine": "0"},
    )
    set_paragraph_property(properties, "jc", {f"{W}val": alignment})
    return paragraph


def _equation_number_rpr(
    latin_font: str = "Times New Roman",
    east_asia_font: str = "宋体",
    size_half_pt: int = 24,
) -> ET.Element:
    rpr = ET.Element(f"{W}rPr")
    rfonts = ET.SubElement(rpr, f"{W}rFonts")
    rfonts.set(f"{W}ascii", latin_font)
    rfonts.set(f"{W}hAnsi", latin_font)
    rfonts.set(f"{W}eastAsia", east_asia_font)
    rfonts.set(f"{W}cs", latin_font)
    ET.SubElement(rpr, f"{W}sz", {f"{W}val": str(size_half_pt)})
    ET.SubElement(rpr, f"{W}szCs", {f"{W}val": str(size_half_pt)})
    return rpr


def _numbered_equation_table(
    paragraph: ET.Element,
    label: str,
    text_width: int,
    label_width: int,
    *,
    bookmark_name: str | None = None,
    bookmark_id: int | None = None,
    seq_number: int | None = None,
    sequence: str = "Equation",
    latin_font: str = "Times New Roman",
    east_asia_font: str = "宋体",
) -> ET.Element:
    center_width = text_width - 2 * label_width
    if center_width <= 0:
        raise ValueError("Equation number leaves no room for the formula column.")

    table = ET.Element(f"{W}tbl")
    properties = ET.SubElement(table, f"{W}tblPr")
    table_width = ET.SubElement(properties, f"{W}tblW")
    table_width.set(f"{W}w", str(text_width))
    table_width.set(f"{W}type", "dxa")
    table_alignment = ET.SubElement(properties, f"{W}jc")
    table_alignment.set(f"{W}val", "center")
    borders = ET.SubElement(properties, f"{W}tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = ET.SubElement(borders, f"{W}{edge}")
        border.set(f"{W}val", "nil")
    layout = ET.SubElement(properties, f"{W}tblLayout")
    layout.set(f"{W}type", "fixed")
    margins = ET.SubElement(properties, f"{W}tblCellMar")
    for edge in ("top", "left", "bottom", "right"):
        margin = ET.SubElement(margins, f"{W}{edge}")
        margin.set(f"{W}w", "0")
        margin.set(f"{W}type", "dxa")

    widths = (label_width, center_width, label_width)
    grid = ET.SubElement(table, f"{W}tblGrid")
    for width in widths:
        column = ET.SubElement(grid, f"{W}gridCol")
        column.set(f"{W}w", str(width))

    row = ET.SubElement(table, f"{W}tr")
    for index, width in enumerate(widths):
        cell = ET.SubElement(row, f"{W}tc")
        cell_properties = ET.SubElement(cell, f"{W}tcPr")
        cell_width = ET.SubElement(cell_properties, f"{W}tcW")
        cell_width.set(f"{W}w", str(width))
        cell_width.set(f"{W}type", "dxa")
        cell_borders = ET.SubElement(cell_properties, f"{W}tcBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            border = ET.SubElement(cell_borders, f"{W}{edge}")
            border.set(f"{W}val", "nil")
        if index == 0:
            ET.SubElement(cell, f"{W}p")
        elif index == 1:
            formula_paragraph = _equation_paragraph(paragraph, "center")
            cell.append(formula_paragraph)
        else:
            vertical_alignment = ET.SubElement(cell_properties, f"{W}vAlign")
            vertical_alignment.set(f"{W}val", "center")
            number_paragraph = _equation_paragraph(paragraph, "right")
            for child in list(number_paragraph):
                if child.tag != f"{W}pPr":
                    number_paragraph.remove(child)
            num_rpr = _equation_number_rpr(latin_font=latin_font, east_asia_font=east_asia_font)
            if bookmark_name and bookmark_id is not None and seq_number is not None:
                for part in (
                    run_with_text("(", num_rpr),
                    bookmark_element(bookmark_name, bookmark_id, True),
                    *field_runs(f"SEQ {sequence} \\* ARABIC", str(seq_number), num_rpr),
                    bookmark_element(bookmark_name, bookmark_id, False),
                    run_with_text(")", num_rpr),
                ):
                    number_paragraph.append(part)
            else:
                number_paragraph.append(run_with_text(label, num_rpr))
            cell.append(number_paragraph)
    return table


def align_first_paragraph_style(styles: ET.Element) -> bool:
    """Use BodyText indentation for Pandoc's automatically assigned FirstParagraph style."""
    by_id = {style.get(W + "styleId"): style for style in styles.findall(W + "style")}
    first, body = by_id.get("FirstParagraph"), by_id.get("BodyText")
    if first is None or body is None:
        return False
    base = first.find(W + "basedOn")
    if base is None or base.get(W + "val") != "BodyText":
        return False
    properties = first.find(W + "pPr")
    if properties is None:
        return False
    ind = properties.find(W + "ind")
    if ind is None:
        return False
    properties.remove(ind)
    return True


def align_first_paragraph_indent(docx_path: Path) -> None:
    """Fix FirstParagraph style without changing prose, fields, or paragraph-level formatting."""
    member = "word/styles.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw = source_zip.read(member)
    register_namespaces(raw)
    styles = ET.fromstring(raw)
    if not align_first_paragraph_style(styles):
        return
    patched = serialize_word_xml(styles)
    rewrite_package(docx_path, {member: patched})


def _equation_reference_pattern(number: int) -> re.Pattern[str]:
    return re.compile(
        rf"(?P<prefix>公式|式|Equations?|Eqs?\.)(?P<space>\s*)"
        rf"(?:(?P<open>[（(])(?P<inner>\s*){number}(?P<trail>\s*)(?P<close>[）)])|{number}(?!\d))"
    )


def restore_equation_tags(
    docx_path: Path,
    labels: list[str | None],
    *,
    auto_refs: bool = True,
    latin_font: str = "Times New Roman",
    east_asia_font: str = "宋体",
) -> None:
    """Restore equation labels omitted by Pandoc's DOCX writer and add SEQ/REF fields for integer tags."""
    if not any(labels):
        return

    document_name = "word/document.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        document_xml = source_zip.read(document_name)
    register_namespaces(document_xml)
    root = ET.fromstring(document_xml)
    math_paragraphs = [
        paragraph
        for paragraph in root.iter(f"{W}p")
        if paragraph.find(f"{M}oMathPara") is not None
    ]
    if len(math_paragraphs) != len(labels):
        raise ValueError(
            "Cannot safely match Markdown equation tags to DOCX equations: "
            f"found {len(labels)} standalone $$ blocks but "
            f"{len(math_paragraphs)} Word display-math paragraphs."
        )

    bookmarks = [element for element in root.iter(f"{W}bookmarkStart")]
    used_ids = [int(item.get(f"{W}id", "0")) for item in bookmarks]
    next_id = max(used_ids, default=0) + 1
    used_names = {item.get(f"{W}name", "") for item in bookmarks}

    text_width = text_width_twips_from_root(root)
    longest_label = max((len(label) for label in labels if label), default=4)
    label_width = max(480, 120 * longest_label)
    parents = {child: parent for parent in root.iter() for child in parent}

    seq_numbers: list[int] = []
    seen_seq_numbers: set[int] = set()
    for paragraph, label in zip(math_paragraphs, labels):
        if label is None:
            continue
        parent = parents.get(paragraph)
        if parent is None or parent.tag != f"{W}body":
            raise ValueError("Numbered display equations must be top-level blocks.")
        index = list(parent).index(paragraph)

        int_match = re.fullmatch(r"\(([1-9]\d*)\)", label) if auto_refs else None
        if int_match:
            seq_num = int(int_match.group(1))
            if seq_num in seen_seq_numbers:
                raise ValueError(f"Duplicate integer equation number in document: {seq_num}.")
            seen_seq_numbers.add(seq_num)
            bookmark_name = f"_BPEquation{seq_num}"
            if bookmark_name in used_names:
                raise ValueError(f"Word bookmark already exists: {bookmark_name}")
            used_names.add(bookmark_name)
            bookmark_id = next_id
            next_id += 1
            seq_numbers.append(seq_num)
            table = _numbered_equation_table(
                paragraph,
                label,
                text_width,
                label_width,
                bookmark_name=bookmark_name,
                bookmark_id=bookmark_id,
                seq_number=seq_num,
                latin_font=latin_font,
                east_asia_font=east_asia_font,
            )
        else:
            table = _numbered_equation_table(
                paragraph,
                label,
                text_width,
                label_width,
                latin_font=latin_font,
                east_asia_font=east_asia_font,
            )
        parent.remove(paragraph)
        parent.insert(index, table)

    if auto_refs and seq_numbers:
        eq_paragraphs = {
            p
            for tbl in root.iter(f"{W}tbl")
            if tbl.find(f".//{M}oMathPara") is not None
            for p in tbl.iter(f"{W}p")
        }
        patterns = [(num, _equation_reference_pattern(num)) for num in seq_numbers]

        def _find_next_equation_match(combined: str):
            candidates: list[tuple[int, int, re.Match[str]]] = []
            for num, pattern in patterns:
                match = pattern.search(combined)
                if match:
                    candidates.append((match.start(), num, match))
            if not candidates:
                return None
            _, num, match = min(candidates, key=lambda item: item[0])
            lead = (
                match.group("prefix")
                + match.group("space")
                + (match.group("open") or "")
                + (match.group("inner") or "")
            )
            tail = (match.group("trail") or "") + (match.group("close") or "")

            def _build(first_rpr: ET.Element | None, last_rpr: ET.Element | None) -> list[ET.Element]:
                parts = [
                    run_with_text(lead, first_rpr),
                    *field_runs(f"REF _BPEquation{num} \\h \\* MERGEFORMAT", str(num), first_rpr),
                ]
                if tail:
                    parts.append(run_with_text(tail, last_rpr))
                return parts

            return match.start(), match.end(), _build

        for paragraph in list(root.iter(f"{W}p")):
            if paragraph in eq_paragraphs:
                continue
            replace_plain_matches_in_paragraph(paragraph, _find_next_equation_match)

    patched_xml = serialize_word_xml(root)
    rewrite_package(docx_path, {document_name: patched_xml})


def load_figure_manifest(path: Path, text_width_mm: float) -> list[dict[str, object]]:
    """Load and validate reusable figure/caption/cross-reference metadata."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read figure manifest {path}: {error}") from error
    rows = payload.get("figures") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("Figure manifest must contain a non-empty 'figures' array.")

    figures: list[dict[str, object]] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each figure manifest entry must be a JSON object.")
        number = row.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError("Each figure needs a positive integer 'number'.")
        if number in seen:
            raise ValueError(f"Duplicate figure number in manifest: {number}.")
        seen.add(number)
        image_value = row.get("image")
        caption = row.get("caption")
        title_en = row.get("title_en")
        if not isinstance(image_value, str) or not image_value.strip():
            raise ValueError(f"Figure {number} needs an 'image' path.")
        if not isinstance(caption, str) or not caption.strip():
            raise ValueError(f"Figure {number} needs non-empty caption text.")
        if title_en is not None and (not isinstance(title_en, str) or not title_en.strip()):
            raise ValueError(f"Figure {number} title_en must be non-empty text when provided.")
        image = (path.parent / image_value).expanduser().resolve()
        if not image.is_file():
            raise ValueError(f"Figure {number} image does not exist: {image}")
        width_value = row.get("width_mm", text_width_mm)
        if not isinstance(width_value, (int, float)) or isinstance(width_value, bool) or width_value <= 0:
            raise ValueError(f"Figure {number} width_mm must be a positive number.")
        width_mm = min(float(width_value), text_width_mm)
        prefixes = row.get("reference_prefixes", ["图", "Fig.", "Figure"])
        if (
            not isinstance(prefixes, list)
            or not prefixes
            or not all(isinstance(prefix, str) and prefix for prefix in prefixes)
        ):
            raise ValueError(
                f"Figure {number} reference_prefixes must be a non-empty string array."
            )
        label = row.get("caption_label", "图")
        english_label = row.get("english_caption_label", "Fig.")
        sequence = row.get("sequence", "Figure")
        if not isinstance(label, str) or not label:
            raise ValueError(f"Figure {number} caption_label must be a non-empty string.")
        if not isinstance(english_label, str) or not english_label:
            raise ValueError(f"Figure {number} english_caption_label must be a non-empty string.")
        if not isinstance(sequence, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", sequence):
            raise ValueError(f"Figure {number} sequence must be a Word sequence name.")
        figures.append(
            {
                "number": number,
                "image": image,
                "caption": caption.strip(),
                "title_en": title_en.strip() if isinstance(title_en, str) else None,
                "width_mm": width_mm,
                "reference_prefixes": prefixes,
                "caption_label": label,
                "english_caption_label": english_label,
                "sequence": sequence,
            }
        )
    figures.sort(key=lambda figure: int(figure["number"]))
    sequences = {str(figure["sequence"]) for figure in figures}
    if len(sequences) != 1:
        raise ValueError("All figures in one manifest must use the same sequence name.")
    return figures


def _figure_reference_pattern(figure: dict[str, object]) -> re.Pattern[str]:
    prefixes = sorted(figure["reference_prefixes"], key=len, reverse=True)
    alternatives = "|".join(re.escape(prefix) for prefix in prefixes)
    number = int(figure["number"])
    return re.compile(rf"(?P<prefix>{alternatives})(?P<space>\s*){number}(?!\d)")


def add_figures_to_markdown(markdown: str, figures: list[dict[str, object]]) -> str:
    """Insert figure images after their first prose reference, without editing source."""
    lines = markdown.splitlines()
    output: list[str] = []
    block: list[str] = []
    fence: tuple[str, int] | None = None
    in_math = False
    seen: set[int] = set()
    by_number = {int(figure["number"]): figure for figure in figures}

    def flush_block() -> None:
        nonlocal block
        if not block:
            return
        value = "\n".join(block)
        stripped = value.lstrip()
        is_prose = not re.match(r"(?:#{1,6}\s|>|[-+*]\s|\d+\.\s|\||:::|Table:|:\s)", stripped)
        if is_prose:
            matches: list[tuple[int, int]] = []
            for figure in figures:
                number = int(figure["number"])
                if number in seen:
                    continue
                match = _figure_reference_pattern(figure).search(value)
                if match:
                    matches.append((match.start(), number))
            output.extend(block)
            for _, number in sorted(matches):
                figure = by_number[number]
                image_path = Path(figure["image"]).as_posix()
                width = float(figure["width_mm"])
                output.extend(
                    [
                        "",
                        f"![DOCX_FIGURE_CAPTION_{number}]({image_path}){{width={width:g}mm}}",
                    ]
                )
                seen.add(number)
        else:
            output.extend(block)
        block = []

    for line in lines:
        fence_match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fence is None and not in_math and fence_match:
            flush_block()
            marker = fence_match.group(1)
            fence = (marker[0], len(marker))
            output.append(line)
            continue
        if fence is not None:
            output.append(line)
            close = re.match(r"^\s*(`{3,}|~{3,})\s*$", line)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= fence[1]:
                fence = None
            continue
        if line.strip() == "$$":
            flush_block()
            in_math = not in_math
            output.append(line)
            continue
        if in_math:
            output.append(line)
            continue
        if re.match(r"^\s*#{1,6}\s", line):
            flush_block()
            output.append(line)
            continue
        if not line.strip():
            flush_block()
            output.append(line)
        else:
            block.append(line)
    flush_block()

    missing = sorted(set(by_number) - seen)
    if missing:
        raise ValueError(
            "No first prose reference found for figure(s): "
            + ", ".join(str(number) for number in missing)
        )
    return "\n".join(output) + ("\n" if markdown.endswith("\n") else "")


def add_figure_fields(
    docx_path: Path,
    figures: list[dict[str, object]],
    require_references: bool = True,
    strict_numbers: set[int] | None = None,
) -> None:
    """Turn caption markers and prose references into Word SEQ/REF fields."""
    document_name = "word/document.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw = source_zip.read(document_name)
    register_namespaces(raw)
    root = ET.fromstring(raw)
    paragraphs = list(root.iter(f"{W}p"))
    bookmarks = [element for element in root.iter(f"{W}bookmarkStart")]
    used_ids = [int(item.get(f"{W}id", "0")) for item in bookmarks]
    next_id = max(used_ids, default=0) + 1
    used_names = {item.get(f"{W}name", "") for item in bookmarks}
    sequence = str(figures[0]["sequence"])
    caption_paragraphs_set: set[ET.Element] = set()
    caption_hits: set[int] = set()
    reference_hits = {int(figure["number"]): 0 for figure in figures}

    for figure in figures:
        number = int(figure["number"])
        marker = f"DOCX_FIGURE_CAPTION_{number}"
        caption_paragraphs = [p for p in paragraphs if paragraph_text(p) == marker]
        if len(caption_paragraphs) != 1:
            raise ValueError(
                f"Expected one generated caption marker for figure {number}; "
                f"found {len(caption_paragraphs)}."
            )
        caption = caption_paragraphs[0]
        caption_run = next(
            (run for run in caption.iter(f"{W}r") if marker in paragraph_text(run)),
            None,
        )
        if caption_run is None:
            raise ValueError(f"Could not locate caption text run for figure {number}.")
        run_properties = caption_run.find(f"{W}rPr")
        parent = next((candidate for candidate in caption.iter() if caption_run in list(candidate)), None)
        if parent is None:
            raise ValueError(f"Could not locate caption run parent for figure {number}.")
        insertion_index = list(parent).index(caption_run)
        parent.remove(caption_run)
        bookmark_name = f"_BPFigure{number}"
        if bookmark_name in used_names:
            raise ValueError(f"Word bookmark already exists: {bookmark_name}")
        bookmark_id = next_id
        next_id += 1
        used_names.add(bookmark_name)
        fig_label = str(figure["caption_label"])
        fig_caption = str(figure["caption"])
        fig_lead = f"{fig_label} " if fig_label.isascii() else fig_label
        fig_trail = f". {fig_caption}" if fig_label.isascii() else f" {fig_caption}"
        caption_parts: list[ET.Element] = [
            run_with_text(fig_lead, run_properties),
            bookmark_element(bookmark_name, bookmark_id, True),
            *field_runs(f"SEQ {sequence} \\* ARABIC", str(number), run_properties),
            bookmark_element(bookmark_name, bookmark_id, False),
            run_with_text(fig_trail, run_properties),
        ]
        for offset, part in enumerate(caption_parts):
            parent.insert(insertion_index + offset, part)
        caption_paragraphs_set.add(caption)
        caption_hits.add(number)

        title_en = figure.get("title_en")
        if title_en:
            caption_parent = next(
                (candidate for candidate in root.iter() if caption in list(candidate)),
                None,
            )
            if caption_parent is None:
                raise ValueError(f"Could not locate caption paragraph parent for figure {number}.")
            english_caption = copy.deepcopy(caption)
            cap_ppr = caption.find(f"{W}pPr")
            if cap_ppr is None:
                cap_ppr = ET.Element(f"{W}pPr")
                caption.insert(0, cap_ppr)
            set_paragraph_property(cap_ppr, "keepNext", {})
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
                run_with_text(f"{figure['english_caption_label']} ", english_properties),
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

    def _find_next_figure_match(combined: str):
        candidates: list[tuple[int, int, re.Match[str]]] = []
        for figure in figures:
            match = _figure_reference_pattern(figure).search(combined)
            if match:
                candidates.append((match.start(), int(figure["number"]), match))
        if not candidates:
            return None
        _, number, match = min(candidates, key=lambda item: item[0])
        prefix_text = match.group("prefix") + match.group("space")

        def _build(first_rpr: ET.Element | None, _last_rpr: ET.Element | None) -> list[ET.Element]:
            reference_hits[number] += 1
            return [
                run_with_text(prefix_text, first_rpr),
                *field_runs(f"REF _BPFigure{number} \\h \\* MERGEFORMAT", str(number), first_rpr),
            ]

        return match.start(), match.end(), _build

    for paragraph in list(root.iter(f"{W}p")):
        if paragraph in caption_paragraphs_set:
            continue
        replace_plain_matches_in_paragraph(paragraph, _find_next_figure_match)

    if strict_numbers is not None:
        missing_references = [
            number for number, count in reference_hits.items()
            if count == 0 and number in strict_numbers
        ]
    elif require_references:
        missing_references = [number for number, count in reference_hits.items() if count == 0]
    else:
        missing_references = []
    if missing_references:
        raise ValueError(
            "No Word cross-reference field was generated for figure(s): "
            + ", ".join(str(number) for number in missing_references)
        )
    if caption_hits != set(reference_hits):
        raise ValueError("Not all manifest figures received a generated caption.")

    rewrite_package(
        docx_path,
        {document_name: serialize_word_xml(root)},
    )


def build_parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Convert UTF-8 Markdown to DOCX using Butterpaper's fixed format profile pipeline."
    )
    result.add_argument("input", nargs="?", type=Path, help="Markdown source file")
    result.add_argument("--output", "-o", type=Path, help="DOCX output path (default: YAML bp_output or input with .docx suffix)")
    result.add_argument(
        "--profile",
        default=None,
        help=f"Built-in format profile name (default: YAML bp_profile or {DEFAULT_PROFILE})",
    )
    result.add_argument(
        "--reference-doc",
        type=Path,
        help="Explicit Pandoc reference.docx path (overrides --profile / YAML)",
    )
    result.add_argument("--bibliography", action="append", type=Path, default=[], help="BibTeX/CSL JSON bibliography; repeatable")
    result.add_argument("--csl", type=Path, help="CSL citation style file for static Pandoc --citeproc")
    result.add_argument("--toc", action="store_true", help="Add a table of contents")
    result.add_argument("--toc-depth", type=int, choices=range(1, 7), default=None, help="TOC heading depth (default: 3)")
    result.add_argument("--number-sections", action="store_true", help="Number section headings")
    result.add_argument("--figure-manifest", type=Path, help="JSON figure map for images, bilingual captions, and Word SEQ/REF fields")
    result.add_argument("--table-manifest", type=Path, help="JSON table map for bilingual captions and Word SEQ/REF fields")
    result.add_argument("--no-auto-refs", action="store_true", help="Disable automatic SEQ/REF conversion for inline Obsidian figures and tables")
    result.add_argument("--plain", action="store_true", help="Force plain/static conversion even if YAML sets bp_mode: live|restore")
    result.add_argument("--zotero-live", action="store_true", help="Generate live Zotero Word fields (uses bib/zotero-items.csl.json when present, or pinned zotero.lua)")
    result.add_argument(
        "--zotero-live-backend",
        choices=("auto", "manifest", "bbt"),
        default=None,
        help="Live citation backend: manifest (bib/zotero-items.csl.json), bbt (zotero.lua), or auto (default)",
    )
    result.add_argument("--zotero-items", type=Path, help="Path to Zotero CSL-JSON store (default: <bib_dir>/zotero-items.csl.json)")
    result.add_argument("--zotero-filter", type=Path, help="Path to Better BibTeX zotero.lua (auto-resolved & SHA256-verified if omitted)")
    result.add_argument("--allow-unverified-filter", action="store_true", help="Allow a zotero.lua whose SHA256 differs from filter-origin.json")
    result.add_argument("--zotero-style", default=None, help="Installed Zotero CSL style ID for live citations (default: YAML bp_zotero_style or apa)")
    result.add_argument("--zotero-cache", action="store_true", help="Auto-render visible live citation caches using a matching installed CSL style")
    result.add_argument("--zotero-cache-csl", type=Path, help="Render visible live citation and bibliography caches using this matching CSL file")
    result.add_argument("--zotero-cache-items", type=Path, help="Audited CSL JSON metadata for --zotero-cache-csl (defaults to bib/zotero-items.csl.json in manifest mode)")
    result.add_argument("--zotero-restore", action="store_true", help="Restore fields from self-contained Markdown made by `butterpaper archive`")
    result.add_argument("--no-frontmatter", action="store_true", help="Ignore bp_* / butterpaper YAML front matter build settings")
    result.add_argument(
        "--compare-with",
        type=Path,
        help="After building, run native Word Compare (macOS) against this original .docx to emit a tracked-changes DOCX",
    )
    result.add_argument(
        "--compare-output",
        type=Path,
        help="Output path for --compare-with tracked-changes DOCX (default: <output_stem>_compared.docx)",
    )
    result.add_argument(
        "--compare-author",
        default="Author",
        help="Author name recorded on --compare-with Track Changes markup (default: 'Author')",
    )
    result.add_argument(
        "--compare-detect-format-changes",
        action="store_true",
        help="Include formatting-only differences in --compare-with output",
    )
    result.add_argument("--force", action="store_true", help="Replace an existing output DOCX")
    return result


def absolute(path: Path) -> Path:
    return path.expanduser().resolve()


def _prepare_pandoc_csl(csl_path: Path, tmp_dir: Path) -> tuple[Path, Path | None]:
    """Normalize CSL-M dual-<layout> styles into a single-<layout> temp CSL for Pandoc --citeproc."""
    csl_ns = "http://purl.org/net/xbiblio/csl"
    raw = csl_path.read_bytes()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return csl_path, None

    changed = False
    for section_name in ("citation", "bibliography"):
        section = root.find(f"{{{csl_ns}}}{section_name}")
        if section is None:
            continue
        layouts = section.findall(f"{{{csl_ns}}}layout")
        if len(layouts) <= 1:
            continue
        keep = next((el for el in layouts if not el.get("locale")), layouts[-1])
        for el in layouts:
            if el is not keep:
                section.remove(el)
        changed = True

    if not changed:
        return csl_path, None

    ET.register_namespace("", csl_ns)
    serialized = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with tempfile.NamedTemporaryFile(
        prefix=".bp-csl-",
        suffix=".csl",
        dir=tmp_dir,
        delete=False,
    ) as handle:
        handle.write(serialized)
        tmp_path = Path(handle.name)
    return tmp_path, tmp_path


def _normalize_bibliography_tabs(docx_path: Path) -> int:
    """Replace literal '\\t' characters in Pandoc Bibliography paragraphs with Word <w:tab/> elements."""
    document_name = "word/document.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw = source_zip.read(document_name)
    register_namespaces(raw)
    root = ET.fromstring(raw)

    converted = 0
    for paragraph in root.iter(f"{W}p"):
        ppr = paragraph.find(f"{W}pPr")
        ps = ppr.find(f"{W}pStyle") if ppr is not None else None
        if ps is None or ps.get(f"{W}val") != "Bibliography":
            continue
        children = list(paragraph)
        new_children: list[ET.Element] = []
        changed_para = False
        for child in children:
            if child.tag != f"{W}r":
                new_children.append(child)
                continue
            texts = child.findall(f"{W}t")
            if len(texts) != 1 or any(sub.tag not in {f"{W}rPr", f"{W}t"} for sub in child):
                new_children.append(child)
                continue
            txt = texts[0].text or ""
            if "\t" not in txt:
                new_children.append(child)
                continue

            changed_para = True
            rpr = child.find(f"{W}rPr")
            parts = txt.split("\t")
            for idx_part, part in enumerate(parts):
                if idx_part == 0:
                    # Strip redundant space-only run immediately preceding literal \t
                    trimmed = part.rstrip(" ")
                    if trimmed:
                        new_children.append(run_with_text(trimmed, rpr))
                    elif (
                        not part
                        and new_children
                        and new_children[-1].tag == f"{W}r"
                        and len(new_children[-1].findall(f"{W}t")) == 1
                        and (new_children[-1].find(f"{W}t").text or "") == " "
                    ):
                        new_children.pop()
                elif part:
                    new_children.append(run_with_text(part, rpr))
                if idx_part < len(parts) - 1:
                    tab_run = ET.Element(f"{W}r")
                    if rpr is not None:
                        tab_run.append(copy.deepcopy(rpr))
                    ET.SubElement(tab_run, f"{W}tab")
                    new_children.append(tab_run)
        if changed_para:
            paragraph[:] = new_children
            converted += 1

    if converted > 0:
        rewrite_package(
            docx_path,
            {document_name: serialize_word_xml(root)},
        )
    return converted


def apply_profile_style_map(docx_path: Path, style_map: dict[str, str]) -> int:
    """Remap Pandoc paragraph styleIds in word/document.xml to native template styleIds."""
    if not style_map:
        return 0
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        doc_raw = source_zip.read("word/document.xml")
        styles_raw = source_zip.read("word/styles.xml")
    register_namespaces(doc_raw)
    root = ET.fromstring(doc_raw)
    styles_root = ET.fromstring(styles_raw)
    valid_para_styles = {
        st.get(f"{W}styleId")
        for st in styles_root.findall(f"{W}style")
        if st.get(f"{W}type") == "paragraph" and st.get(f"{W}styleId")
    }
    remapped = 0
    for paragraph in root.iter(f"{W}p"):
        ppr = paragraph.find(f"{W}pPr")
        ps = ppr.find(f"{W}pStyle") if ppr is not None else None
        if ps is None:
            continue
        old_style = ps.get(f"{W}val") or ""
        target_style = style_map.get(old_style)
        if not target_style or target_style == old_style or target_style not in valid_para_styles:
            continue
        ps.set(f"{W}val", target_style)
        if old_style == "TableCaption":
            set_paragraph_property(ppr, "keepNext", {})
        remapped += 1
    if remapped > 0:
        rewrite_package(
            docx_path,
            {"word/document.xml": serialize_word_xml(root)},
        )
    return remapped


_BOOKMARK_FIELD_REF_RE = re.compile(
    r'(?:\bREF|\bPAGEREF|\bNOTEREF|\bHYPERLINK\s+\\l)\s+"?([A-Za-z0-9_.\-]+)"?'
)


def strip_unreferenced_visible_bookmarks(docx_path: Path) -> int:
    """Remove unreferenced Pandoc heading bookmarks (not starting with '_') that render as stray '[' in Word."""
    document_name = "word/document.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        raw = source_zip.read(document_name)
    register_namespaces(raw)
    root = ET.fromstring(raw)

    referenced: set[str] = set()
    for hl in root.iter(f"{W}hyperlink"):
        anchor = hl.get(f"{W}anchor")
        if anchor:
            referenced.add(anchor)
    for instr in root.iter(f"{W}instrText"):
        if instr.text:
            referenced.update(_BOOKMARK_FIELD_REF_RE.findall(instr.text))
    for fld in root.iter(f"{W}fldSimple"):
        instr = fld.get(f"{W}instr")
        if instr:
            referenced.update(_BOOKMARK_FIELD_REF_RE.findall(instr))

    remove_ids: set[str] = set()
    for bm in root.iter(f"{W}bookmarkStart"):
        name = bm.get(f"{W}name", "")
        bm_id = bm.get(f"{W}id")
        if bm_id is None or name.startswith("_") or name in referenced:
            continue
        remove_ids.add(bm_id)

    if not remove_ids:
        return 0

    for parent in root.iter():
        for child in list(parent):
            if child.tag in {f"{W}bookmarkStart", f"{W}bookmarkEnd"} and child.get(f"{W}id") in remove_ids:
                parent.remove(child)

    rewrite_package(
        docx_path,
        {document_name: serialize_word_xml(root)},
    )
    return len(remove_ids)


def sanitize_custom_properties(docx_path: Path) -> int:
    """Strip Pandoc-leaked bp_* / bibliography / csl custom properties while keeping ZOTERO_PREF_*."""
    custom_member = "docProps/custom.xml"
    with zipfile.ZipFile(docx_path, "r") as source_zip:
        if custom_member not in source_zip.namelist():
            return 0
        raw = source_zip.read(custom_member)
    register_namespaces(raw)
    props = ET.fromstring(raw)
    removed = 0
    for prop in list(props):
        name = prop.get("name", "")
        if name.startswith("ZOTERO_PREF_"):
            continue
        if name.startswith("bp_") or name in {"bibliography", "csl"}:
            props.remove(prop)
            removed += 1

    needs_renumber = any(
        prop.get("pid") != str(idx)
        for idx, prop in enumerate(props, start=2)
    )
    for idx, prop in enumerate(props, start=2):
        prop.set("pid", str(idx))

    raw_text = raw.decode("utf-8", errors="replace")
    has_synthetic_ns = "ns0:" in raw_text or "ns1:" in raw_text
    if removed > 0 or needs_renumber or has_synthetic_ns:
        rewrite_package(
            docx_path,
            {custom_member: serialize_opc_xml(props, CP_NS, {"vt": VT_NS})},
        )
    return removed


def run_build(args: argparse.Namespace) -> int:
    if args.input is None:
        build_parser().print_help()
        return 0

    source = absolute(args.input)
    if not source.is_file():
        print(f"Markdown input does not exist: {source}", file=sys.stderr)
        return 2

    try:
        source_markdown = source.read_text(encoding="utf-8")
        fm = {} if args.no_frontmatter else load_butterpaper_config(source_markdown, source.parent)
    except (OSError, ValueError) as error:
        print(f"Could not read Markdown front matter: {error}", file=sys.stderr)
        return 2

    # Merge priority: explicit CLI args > YAML Front Matter > defaults
    effective_profile = args.profile if args.profile is not None else str(fm.get("profile", DEFAULT_PROFILE))
    effective_ref_doc = args.reference_doc if args.reference_doc is not None else fm.get("reference_doc")
    active_profile_meta: dict[str, object] = {}
    active_profile_info: dict[str, object] = {}
    try:
        reference_docx = resolve_reference_docx(
            profile=effective_profile,
            reference_doc=effective_ref_doc if isinstance(effective_ref_doc, Path) else None,
            base_dir=source.parent,
        )
        try:
            active_profile_info = get_profile(effective_profile, base_dir=source.parent)
            if isinstance(active_profile_info.get("metadata"), dict):
                active_profile_meta = dict(active_profile_info["metadata"])
        except ValueError:
            active_profile_meta = {}
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2

    if args.output is not None:
        target = absolute(args.output)
    elif isinstance(fm.get("output"), Path):
        target = fm["output"]
    else:
        target = source.with_suffix(".docx")

    effective_force = bool(args.force or fm.get("force", False))
    if source == target:
        print("Input and output paths must be different.", file=sys.stderr)
        return 2
    if target == reference_docx.resolve():
        print("Output path cannot replace the template reference.docx.", file=sys.stderr)
        return 2
    if target.exists() and not effective_force:
        print(f"Output already exists (use --force to replace it): {target}", file=sys.stderr)
        return 2

    raw_compare_with = getattr(args, "compare_with", None)
    raw_compare_output = getattr(args, "compare_output", None)
    compare_author = str(getattr(args, "compare_author", "Author") or "Author")
    compare_detect_fmt = bool(getattr(args, "compare_detect_format_changes", False))
    if (raw_compare_output is not None or compare_detect_fmt) and raw_compare_with is None:
        print(
            "--compare-output and --compare-detect-format-changes require --compare-with.",
            file=sys.stderr,
        )
        return 2

    compare_with_path: Path | None = None
    compare_target: Path | None = None
    if raw_compare_with is not None:
        compare_with_path = absolute(raw_compare_with)
        if not compare_with_path.is_file():
            print(f"--compare-with DOCX does not exist: {compare_with_path}", file=sys.stderr)
            return 2
        if compare_with_path.suffix.lower() != ".docx":
            print(f"--compare-with must be a .docx file: {compare_with_path}", file=sys.stderr)
            return 2
        compare_target = (
            absolute(raw_compare_output)
            if raw_compare_output is not None
            else target.with_name(f"{target.stem}_compared.docx")
        )
        if compare_target.suffix.lower() != ".docx":
            print(f"--compare-output must end with .docx: {compare_target}", file=sys.stderr)
            return 2
        if compare_target in {target, compare_with_path}:
            print(
                "--compare-output must differ from both built output and --compare-with.",
                file=sys.stderr,
            )
            return 2
        if compare_with_path == target:
            print("--compare-with path must differ from the built output path.", file=sys.stderr)
            return 2
        if compare_target.exists() and not effective_force:
            print(
                f"Comparison output already exists (use --force to replace it): {compare_target}",
                file=sys.stderr,
            )
            return 2

    pandoc = find_pandoc()
    if not pandoc:
        print("pandoc was not found on PATH (or BUTTERPAPER_PANDOC).", file=sys.stderr)
        return 2

    cli_bibliography = [absolute(path) for path in args.bibliography]
    cli_csl = absolute(args.csl) if args.csl else None
    figure_manifest = (
        absolute(args.figure_manifest)
        if args.figure_manifest is not None
        else (fm["figure_manifest"] if isinstance(fm.get("figure_manifest"), Path) else None)
    )
    table_manifest = (
        absolute(args.table_manifest)
        if args.table_manifest is not None
        else (fm["table_manifest"] if isinstance(fm.get("table_manifest"), Path) else None)
    )

    # Resolve execution mode (CLI explicit flags override YAML bp_mode)
    if args.plain and (args.zotero_live or args.zotero_restore):
        print("--plain cannot be combined with --zotero-live or --zotero-restore.", file=sys.stderr)
        return 2
    if args.zotero_live and args.zotero_restore:
        print("--zotero-live cannot be combined with --zotero-restore.", file=sys.stderr)
        return 2

    if args.plain or (cli_bibliography or cli_csl) and not (args.zotero_live or args.zotero_restore):
        zotero_live = False
        zotero_restore = False
    elif args.zotero_live:
        zotero_live = True
        zotero_restore = False
    elif args.zotero_restore:
        zotero_live = False
        zotero_restore = True
    else:
        fm_mode = str(fm.get("mode", "plain"))
        zotero_live = fm_mode == "live"
        zotero_restore = fm_mode == "restore"

    if (zotero_live or zotero_restore) and (cli_bibliography or cli_csl):
        print("Live/archived Zotero citations cannot be combined with --bibliography or --csl.", file=sys.stderr)
        return 2

    if not zotero_live and not zotero_restore:
        fm_bibs = fm.get("bibliography") if isinstance(fm.get("bibliography"), list) else []
        bibliography = cli_bibliography if cli_bibliography else [p for p in fm_bibs if isinstance(p, Path)]
        fm_csl = fm.get("csl") if isinstance(fm.get("csl"), Path) else None
        csl = cli_csl if cli_csl is not None else fm_csl
        if bibliography and csl is None:
            profile_csl = active_profile_info.get("default_csl_path")
            csl = (
                Path(profile_csl)
                if isinstance(profile_csl, Path) and profile_csl.is_file()
                else DEFAULT_CSL_PATH
            )
    else:
        # YAML bp_bibliography / bp_csl only apply to plain/static builds so one 00-总控.md works in both modes.
        bibliography = []
        csl = None

    extra_asset_dirs = (
        [p for p in fm["asset_dirs"] if isinstance(p, Path)]
        if isinstance(fm.get("asset_dirs"), list)
        else []
    )

    default_zotero_style = str(
        active_profile_meta.get("default_zotero_style")
        or active_profile_info.get("default_zotero_style")
        or "apa"
    )
    zotero_style = (
        args.zotero_style
        if args.zotero_style is not None
        else str(fm.get("zotero_style", default_zotero_style))
    )
    profile_locale = str(active_profile_meta.get("locale") or "zh-CN")
    default_indent_policy = (
        "preserve_template" if profile_locale.lower().startswith("en") else "match_body"
    )
    first_para_indent_policy = str(
        active_profile_meta.get("first_paragraph_indent") or default_indent_policy
    )
    bib_heading = str(
        active_profile_meta.get("bibliography_heading")
        or ("References" if profile_locale.lower().startswith("en") else "参考文献")
    )
    bib_placeholder = active_profile_meta.get("bibliography_placeholder")
    bib_placeholder_str = str(bib_placeholder) if isinstance(bib_placeholder, str) and bib_placeholder else None

    table_cfg = active_profile_meta.get("table") if isinstance(active_profile_meta.get("table"), dict) else {}
    table_mode = str(table_cfg.get("mode") or "three_line")
    table_cell_align = str(table_cfg.get("cell_align") or "center")
    raw_table_pt = table_cfg.get("font_size_pt", 10.5)
    table_font_half_pt = int(round(float(raw_table_pt) * 2)) if raw_table_pt is not None else None

    typo_cfg = active_profile_meta.get("typography") if isinstance(active_profile_meta.get("typography"), dict) else {}
    latin_font = str(typo_cfg.get("latin_font") or "Times New Roman")
    east_asia_font = str(
        typo_cfg.get("east_asia_font")
        or (latin_font if profile_locale.lower().startswith("en") else "宋体")
    )
    raw_style_map = active_profile_meta.get("style_map") if isinstance(active_profile_meta.get("style_map"), dict) else {}
    style_map = {str(k): str(v) for k, v in raw_style_map.items() if k and v}
    raw_filter_arg = (
        args.zotero_filter
        if args.zotero_filter is not None
        else (fm["zotero_filter"] if isinstance(fm.get("zotero_filter"), Path) else None)
    )
    bib_dir = (
        fm["bib_dir"]
        if isinstance(fm.get("bib_dir"), Path)
        else (source.parent / "bib").resolve()
    )
    default_store_items = bib_dir / "zotero-items.csl.json"
    explicit_zotero_items = (
        absolute(args.zotero_items)
        if getattr(args, "zotero_items", None) is not None
        else (fm["zotero_items"] if isinstance(fm.get("zotero_items"), Path) else None)
    )
    cache_csl = (
        absolute(args.zotero_cache_csl)
        if args.zotero_cache_csl is not None
        else (fm["zotero_cache_csl"] if (zotero_live and isinstance(fm.get("zotero_cache_csl"), Path)) else None)
    )
    cache_items = (
        absolute(args.zotero_cache_items)
        if args.zotero_cache_items is not None
        else (fm["zotero_cache_items"] if (zotero_live and isinstance(fm.get("zotero_cache_items"), Path)) else None)
    )
    zotero_items_path: Path | None = (
        explicit_zotero_items
        or cache_items
        or (default_store_items if default_store_items.is_file() else None)
    )
    requested_backend = (
        args.zotero_live_backend
        if getattr(args, "zotero_live_backend", None) is not None
        else str(fm.get("zotero_live_backend", "auto"))
    )
    effective_auto_cache = bool(getattr(args, "zotero_cache", False) or fm.get("zotero_cache", False))
    effective_toc = bool(args.toc or fm.get("toc", False))
    effective_toc_depth = args.toc_depth if args.toc_depth is not None else int(fm.get("toc_depth", 3))
    effective_number_sections = bool(args.number_sections or fm.get("number_sections", False))

    if args.zotero_filter and not zotero_live:
        print("--zotero-filter requires --zotero-live.", file=sys.stderr)
        return 2
    if cache_csl and not zotero_live:
        print("--zotero-cache-csl requires --zotero-live.", file=sys.stderr)
        return 2
    if cache_items and not zotero_live:
        print("--zotero-cache-items requires --zotero-live.", file=sys.stderr)
        return 2

    live_backend: str | None = None
    zotero_filter: Path | None = None
    if zotero_live:
        if requested_backend == "bbt" or (requested_backend == "auto" and raw_filter_arg is not None):
            live_backend = "bbt"
        elif requested_backend == "manifest":
            live_backend = "manifest"
            if zotero_items_path is None or not zotero_items_path.is_file():
                print(
                    "Manifest live backend requires bib/zotero-items.csl.json (or --zotero-items <path>). "
                    "Run `bp bib sync` with Zotero open first.",
                    file=sys.stderr,
                )
                return 2
        else:
            if zotero_items_path is not None and zotero_items_path.is_file():
                live_backend = "manifest"
            else:
                live_backend = "bbt"

        if live_backend == "manifest":
            if cache_csl and cache_items is None:
                cache_items = zotero_items_path
            if effective_auto_cache and cache_csl is None:
                expected_id = (
                    zotero_style
                    if zotero_style.startswith(("http://", "https://"))
                    else "http://www.zotero.org/styles/" + zotero_style
                )
                csl_ns = "{http://purl.org/net/xbiblio/csl}"
                csl_candidates: list[Path] = []
                if isinstance(fm.get("csl"), Path):
                    csl_candidates.append(fm["csl"])
                csl_candidates.append(Path.home() / "Zotero" / "styles" / f"{zotero_style}.csl")
                prof_csl = active_profile_info.get("default_csl_path")
                if isinstance(prof_csl, Path):
                    csl_candidates.append(prof_csl)
                csl_candidates.append(DEFAULT_CSL_PATH)
                for cand in csl_candidates:
                    if not cand.is_file():
                        continue
                    try:
                        cand_id = ET.parse(cand).getroot().findtext(f"{csl_ns}info/{csl_ns}id")
                    except ET.ParseError:
                        continue
                    if cand_id and cand_id.strip() == expected_id:
                        cache_csl = cand.resolve()
                        cache_items = cache_items or zotero_items_path
                        break
        else:
            try:
                zotero_filter, _ = resolve_zotero_filter(
                    explicit_path=raw_filter_arg,
                    allow_unverified=args.allow_unverified_filter,
                )
            except ValueError as error:
                print(
                    str(error)
                    + " Alternatively, run `bp bib sync` to build bib/zotero-items.csl.json for the built-in manifest live backend.",
                    file=sys.stderr,
                )
                return 2

    if bool(cache_csl) != bool(cache_items):
        print("--zotero-cache-csl and --zotero-cache-items must be used together with --zotero-live.", file=sys.stderr)
        return 2

    missing = [
        path
        for path in [
            *bibliography,
            *([csl] if csl else []),
            *([figure_manifest] if figure_manifest else []),
            *([table_manifest] if table_manifest else []),
            *([cache_csl, cache_items] if cache_csl and cache_items else []),
            *([zotero_items_path] if (zotero_live and live_backend == "manifest" and zotero_items_path) else []),
        ]
        if not path.is_file()
    ]
    if missing:
        for path in missing:
            print(f"Input asset does not exist: {path}", file=sys.stderr)
        return 2

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    temporary_markdown: Path | None = None
    temporary_csl: Path | None = None
    temporary_ast: Path | None = None
    try:
        archive = None
        if zotero_restore:
            from butterpaper.zotero_bridge import prepare_markdown
            source_markdown, archive = prepare_markdown(source_markdown)
        else:
            chapter_paths = fm.get("chapters")
            if isinstance(chapter_paths, list) and chapter_paths:
                source_markdown, _ = assemble_chapters(
                    source,
                    source_markdown,
                    chapter_paths,
                    extra_asset_dirs=extra_asset_dirs,
                )
        labels = equation_tags(source_markdown)

        effective_auto_refs = (not args.no_auto_refs) and bool(fm.get("auto_refs", True))
        figures: list[dict[str, object]] = []
        strict_figure_numbers: set[int] = set()
        tables: list[dict[str, object]] = []
        table_explicit_anchors = False
        table_require_refs = True
        transformed_markdown = source_markdown

        text_width_mm: float | None = None
        if figure_manifest:
            text_width_mm = docx_text_width_mm(reference_docx)
            manifest_figures = load_figure_manifest(figure_manifest, text_width_mm)
            strict_figure_numbers = {int(f["number"]) for f in manifest_figures}
            transformed_markdown = add_figures_to_markdown(transformed_markdown, manifest_figures)
            figures.extend(manifest_figures)

        if effective_auto_refs:
            if text_width_mm is None:
                text_width_mm = docx_text_width_mm(reference_docx)
            transformed_markdown, inline_figures = extract_inline_figures(
                transformed_markdown,
                source.parent,
                text_width_mm,
                reserved_numbers=strict_figure_numbers,
                extra_asset_dirs=extra_asset_dirs,
            )
            if inline_figures:
                figures.extend(inline_figures)
                figures.sort(key=lambda item: int(item["number"]))

        if table_manifest:
            tables = load_table_manifest(table_manifest)
            transformed_markdown, table_explicit_anchors = prepare_table_anchors_in_markdown(
                transformed_markdown, tables
            )
            table_require_refs = True
        elif effective_auto_refs:
            transformed_markdown, inline_tables = extract_inline_tables(transformed_markdown)
            if inline_tables:
                tables = inline_tables
                table_explicit_anchors = True
                table_require_refs = False

        pandoc_input = source
        if transformed_markdown != source_markdown or archive is not None or (
            not zotero_restore and isinstance(fm.get("chapters"), list) and fm.get("chapters")
        ):
            with tempfile.NamedTemporaryFile(
                prefix=f".{target.stem}.",
                suffix=".md",
                dir=target.parent,
                mode="w",
                encoding="utf-8",
                delete=False,
            ) as handle:
                handle.write(transformed_markdown)
                temporary_markdown = Path(handle.name)
            pandoc_input = temporary_markdown

        with tempfile.NamedTemporaryFile(
            prefix=f".{target.stem}.",
            suffix=".docx",
            dir=target.parent,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)

        resource_paths = [str(source.parent)]
        for extra_dir in (
            source.parent / "assets",
            source.parent / "figures",
            source.parent / "images",
            *extra_asset_dirs,
        ):
            if extra_dir.is_dir() and str(extra_dir) not in resource_paths:
                resource_paths.append(str(extra_dir))

        command = [
            pandoc,
            str(pandoc_input),
            "--from=markdown+fenced_divs+tex_math_dollars",
            "--to=docx",
            "--standalone",
            f"--reference-doc={reference_docx}",
            f"--resource-path={os.pathsep.join(resource_paths)}",
            f"--output={temporary}",
        ]
        expected_zotero_citations = None
        parsed_ast = None
        if zotero_live:
            parsed = subprocess.run(
                [pandoc, str(pandoc_input), "--from=markdown+fenced_divs+tex_math_dollars", "--to=json"],
                capture_output=True,
                text=True,
                check=True,
            )
            parsed_ast = json.loads(parsed.stdout)

            def count_cites(node) -> int:
                if isinstance(node, dict):
                    return int(node.get("t") == "Cite") + sum(count_cites(child) for child in node.values())
                if isinstance(node, list):
                    return sum(count_cites(child) for child in node)
                return 0

            expected_zotero_citations = count_cites(parsed_ast.get("blocks", []))
            if not expected_zotero_citations:
                raise ValueError("No Pandoc [@citekey] citations were found for live Zotero conversion.")
            if live_backend == "manifest":
                from butterpaper.bibtex import load_bibtex_files
                from butterpaper.zotero_live import inject_live_zotero_fields, load_zotero_items_index

                assert zotero_items_path is not None
                items_index = load_zotero_items_index(zotero_items_path)
                bib_keys: set[str] | None = None
                fm_bibs = fm.get("bibliography") if isinstance(fm.get("bibliography"), list) else []
                sibling_bib = source.parent / "references.bib"
                candidate_bibs = [p for p in fm_bibs if isinstance(p, Path) and p.is_file()]
                if not candidate_bibs and sibling_bib.is_file():
                    candidate_bibs = [sibling_bib]
                if candidate_bibs:
                    bib_keys = set(load_bibtex_files(candidate_bibs)["keys"])  # type: ignore[arg-type]

                live_ast, live_report = inject_live_zotero_fields(
                    parsed_ast,
                    items_index,
                    bib_keys=bib_keys,
                )
                if live_report.get("missing_in_bib"):
                    print(
                        "Warning: cited key(s) present in Zotero CSL-JSON but missing from references.bib: "
                        + ", ".join(live_report["missing_in_bib"]),  # type: ignore[arg-type]
                        file=sys.stderr,
                    )
                with tempfile.NamedTemporaryFile(
                    prefix=f".{target.stem}.",
                    suffix=".ast.json",
                    dir=target.parent,
                    mode="w",
                    encoding="utf-8",
                    delete=False,
                ) as handle:
                    json.dump(live_ast, handle, ensure_ascii=False)
                    temporary_ast = Path(handle.name)
                command = [
                    pandoc,
                    str(temporary_ast),
                    "--from=json",
                    "--to=docx",
                    "--standalone",
                    f"--reference-doc={reference_docx}",
                    f"--resource-path={os.pathsep.join(resource_paths)}",
                    f"--output={temporary}",
                ]
            else:
                command.extend(
                    [
                        f"--lua-filter={zotero_filter}",
                        f"--metadata=zotero_csl_style:{zotero_style}",
                    ]
                )
        elif not zotero_restore:
            command.append("--citeproc")

        for bib in bibliography:
            command.append(f"--bibliography={bib}")
        if csl:
            effective_pandoc_csl, temporary_csl = _prepare_pandoc_csl(csl, target.parent)
            command.append(f"--csl={effective_pandoc_csl}")
        if effective_toc:
            command.extend(["--toc", f"--toc-depth={effective_toc_depth}"])
        if effective_number_sections:
            command.append("--number-sections")

        completed = subprocess.run(command, check=False)
        if completed.returncode:
            return completed.returncode
        if not temporary.is_file() or temporary.stat().st_size == 0:
            print("Pandoc returned success without producing a DOCX.", file=sys.stderr)
            return 1

        if expected_zotero_citations is not None:
            from butterpaper.zotero_bridge import complete_live_document, inspect_docx

            inspection = inspect_docx(temporary)
            if inspection["citation_fields"] != expected_zotero_citations:
                raise ValueError(
                    f"Expected {expected_zotero_citations} live Zotero citation fields; "
                    f"found {inspection['citation_fields']}. Check installed CSL style and missing citekeys."
                )
            complete_live_document(
                temporary,
                zotero_style,
                bibliography_heading=bib_heading,
                bibliography_placeholder=bib_placeholder_str,
                locale=profile_locale,
            )
            inspection = inspect_docx(temporary)
            if inspection["bibliography_fields"] != 1:
                raise ValueError("The live citation document must have one Zotero bibliography field.")
            if cache_csl and cache_items and parsed_ast is not None:
                from butterpaper.zotero_cache import populate_cache

                cache_report = populate_cache(
                    temporary,
                    parsed_ast,
                    cache_csl,
                    cache_items,
                    pandoc,
                    reference_docx=reference_docx,
                    locale=profile_locale,
                )
                print("Zotero visible cache: " + json.dumps(cache_report, ensure_ascii=False))

        # Order matters: figures & tables run BEFORE numbered equation layout tables are inserted.
        if figures:
            add_figure_fields(
                temporary,
                figures,
                require_references=bool(strict_figure_numbers),
                strict_numbers=strict_figure_numbers,
            )
        if tables:
            add_table_fields(
                temporary,
                tables,
                explicit_anchors=table_explicit_anchors,
                require_references=table_require_refs,
            )
        format_content_tables(
            temporary,
            cell_align=table_cell_align,
            font_size_half_pt=table_font_half_pt,
            style_mode=table_mode,
        )
        apply_table_notes(temporary)
        restore_equation_tags(
            temporary,
            labels,
            auto_refs=effective_auto_refs,
            latin_font=latin_font,
            east_asia_font=east_asia_font,
        )
        if bibliography and not zotero_live and not zotero_restore:
            _normalize_bibliography_tabs(temporary)
        if archive:
            from butterpaper.zotero_bridge import restore_fields
            restore_fields(temporary, archive)
        if first_para_indent_policy == "match_body":
            align_first_paragraph_indent(temporary)
        if style_map:
            apply_profile_style_map(temporary, style_map)
        strip_unreferenced_visible_bookmarks(temporary)
        sanitize_custom_properties(temporary)

        with zipfile.ZipFile(temporary) as package:
            bad_member = package.testzip()
            if bad_member or "word/document.xml" not in package.namelist():
                print(
                    f"Pandoc output failed DOCX package validation: {bad_member or 'missing document.xml'}",
                    file=sys.stderr,
                )
                return 1

        if target.exists() and not effective_force:
            print(f"Output appeared during conversion; refusing to replace it: {target}", file=sys.stderr)
            return 2
        temporary.replace(target)
        print(target)
        if compare_with_path is not None:
            from butterpaper.compare import compare_docx

            cmp_report = compare_docx(
                compare_with_path,
                target,
                compare_target,
                author=compare_author,
                detect_format_changes=compare_detect_fmt,
                force=effective_force,
            )
            print("Comparison DOCX: " + json.dumps(cmp_report, ensure_ascii=False))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        zipfile.BadZipFile,
        ET.ParseError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ) as error:
        print(f"DOCX conversion failed: {error}", file=sys.stderr)
        return 1
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
        if temporary_markdown and temporary_markdown.exists():
            temporary_markdown.unlink()
        if temporary_csl and temporary_csl.exists():
            temporary_csl.unlink()
        if temporary_ast and temporary_ast.exists():
            temporary_ast.unlink()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_build(args)


if __name__ == "__main__":
    raise SystemExit(main())
