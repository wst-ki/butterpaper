"""Standard-library OOXML helpers shared across Butterpaper modules."""
from __future__ import annotations

import copy
import io
import os
import re
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
CP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
XML_NS = "http://www.w3.org/XML/1998/namespace"

W = f"{{{W_NS}}}"
M = f"{{{M_NS}}}"
CP = f"{{{CP_NS}}}"
CT = f"{{{CT_NS}}}"
REL = f"{{{REL_NS}}}"
VT = f"{{{VT_NS}}}"
MC = f"{{{MC_NS}}}"

TWIPS_PER_INCH = 1440.0
MM_PER_INCH = 25.4


def register_namespaces(raw: bytes) -> None:
    """Register non-synthetic XML namespaces from a raw OOXML member."""
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(raw), events=("start-ns",)):
        if not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)


def serialize_opc_xml(
    root: ET.Element,
    default_ns: str,
    extra_ns: dict[str, str] | None = None,
) -> bytes:
    """Serialize OPC XML parts ([Content_Types].xml, .rels, custom.xml, app.xml) with clean default xmlns."""
    ET.register_namespace("", default_ns)
    if extra_ns:
        for prefix, uri in extra_ns.items():
            ET.register_namespace(prefix, uri)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def serialize_word_xml(root: ET.Element) -> bytes:
    """Serialize WordprocessingML XML while pruning undeclared prefixes from mc:Ignorable."""
    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    ign_attr = f"{MC}Ignorable"
    if ign_attr not in root.attrib:
        return raw
    open_match = re.search(rb"<[^?!][^>]*>", raw)
    if not open_match:
        return raw
    declared = {
        m.group(1).decode("ascii", errors="ignore")
        for m in re.finditer(rb"xmlns:([A-Za-z0-9_\-]+)\s*=", open_match.group(0))
    }
    orig_tokens = root.attrib[ign_attr].split()
    kept_tokens = [tok for tok in orig_tokens if tok in declared]
    if kept_tokens != orig_tokens:
        if kept_tokens:
            root.set(ign_attr, " ".join(kept_tokens))
        else:
            del root.attrib[ign_attr]
        raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return raw


def rewrite_package(path: Path, updates: dict[str, bytes]) -> None:
    """Atomically replace selected members inside a DOCX zip archive."""
    tmp = path.with_name(f".{path.name}.bp.tmp")
    try:
        with zipfile.ZipFile(path, "r") as source, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as target:
            existing = set(source.namelist())
            for member in source.infolist():
                target.writestr(member, updates.get(member.filename, source.read(member.filename)))
            for name, content in updates.items():
                if name not in existing:
                    target.writestr(name, content)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def text_width_twips_from_root(document_root: ET.Element) -> int:
    """Compute printable body width in twips from word/document.xml sectPr."""
    sections = list(document_root.iter(f"{W}sectPr"))
    for section in reversed(sections):
        page = section.find(f"{W}pgSz")
        margins = section.find(f"{W}pgMar")
        if page is None or margins is None:
            continue
        try:
            page_width = int(page.attrib[f"{W}w"])
            left = int(margins.attrib.get(f"{W}left", "0"))
            right = int(margins.attrib.get(f"{W}right", "0"))
            gutter = int(margins.attrib.get(f"{W}gutter", "0"))
        except (KeyError, ValueError):
            continue
        text_width = page_width - left - right - gutter
        if text_width > 0:
            return text_width
    raise ValueError("Could not determine the DOCX text width from word/document.xml.")


def docx_text_width_twips(docx_path: Path) -> int:
    """Read printable body width in twips directly from a DOCX package (zero third-party deps)."""
    with zipfile.ZipFile(docx_path, "r") as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    return text_width_twips_from_root(root)


def docx_text_width_mm(docx_path: Path) -> float:
    """Read printable body width in millimetres directly from a DOCX package."""
    return docx_text_width_twips(docx_path) * MM_PER_INCH / TWIPS_PER_INCH


def paragraph_text(element: ET.Element) -> str:
    return "".join((text.text or "") for text in element.iter(f"{W}t"))


def text_run(text: str) -> ET.Element:
    run = ET.Element(f"{W}r")
    node = ET.SubElement(run, f"{W}t")
    node.text = text
    node.set(f"{{{XML_NS}}}space", "preserve")
    return run


def run_with_text(text: str, run_properties: ET.Element | None) -> ET.Element:
    run = ET.Element(f"{W}r")
    if run_properties is not None:
        run.append(copy.deepcopy(run_properties))
    if text:
        node = ET.SubElement(run, f"{W}t")
        if text[:1].isspace() or text[-1:].isspace():
            node.set(f"{{{XML_NS}}}space", "preserve")
        node.text = text
    return run


def field_runs(
    instruction: str, displayed: str, run_properties: ET.Element | None
) -> list[ET.Element]:
    parts: list[ET.Element] = []
    begin = run_with_text("", run_properties)
    char = ET.SubElement(begin, f"{W}fldChar")
    char.set(f"{W}fldCharType", "begin")
    parts.append(begin)

    instr = run_with_text("", run_properties)
    text = ET.SubElement(instr, f"{W}instrText")
    text.set(f"{{{XML_NS}}}space", "preserve")
    text.text = f" {instruction} "
    parts.append(instr)

    separate = run_with_text("", run_properties)
    char = ET.SubElement(separate, f"{W}fldChar")
    char.set(f"{W}fldCharType", "separate")
    parts.append(separate)

    parts.append(run_with_text(displayed, run_properties))

    end = run_with_text("", run_properties)
    char = ET.SubElement(end, f"{W}fldChar")
    char.set(f"{W}fldCharType", "end")
    parts.append(end)
    return parts


def bookmark_element(name: str, bookmark_id: int, start: bool) -> ET.Element:
    element = ET.Element(f"{W}{'bookmarkStart' if start else 'bookmarkEnd'}")
    element.set(f"{W}id", str(bookmark_id))
    if start:
        element.set(f"{W}name", name)
    return element


def set_paragraph_property(
    properties: ET.Element, name: str, attributes: dict[str, str]
) -> None:
    order = [
        "pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr",
        "widowControl", "numPr", "suppressLineNumbers", "pBdr", "shd",
        "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap",
        "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN",
        "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind",
        "contextualSpacing", "mirrorIndents", "jc", "textDirection",
        "textAlignment", "textboxTightWrap", "outlineLvl", "divId",
        "cnfStyle", "rPr", "sectPr", "pPrChange",
    ]
    tag = f"{W}{name}"
    element = properties.find(tag)
    if element is None:
        target_order = order.index(name)
        insert_at = len(properties)
        for index, child in enumerate(properties):
            child_name = child.tag[len(W):] if child.tag.startswith(W) else ""
            if child_name in order and order.index(child_name) > target_order:
                insert_at = index
                break
        element = ET.Element(tag)
        properties.insert(insert_at, element)
    element.attrib.clear()
    element.attrib.update(attributes)


def iter_plain_runs(paragraph: ET.Element):
    """Yield direct/non-field w:r elements in a paragraph, skipping anything inside Word fields."""
    depth = 0
    for child in list(paragraph):
        if child.tag in {f"{W}del", f"{W}moveFrom", f"{W}fldSimple"}:
            continue
        if child.tag == f"{W}r":
            fld_chars = [node.get(f"{W}fldCharType") for node in child.findall(f"{W}fldChar")]
            if fld_chars:
                for event in fld_chars:
                    if event == "begin":
                        depth += 1
                    elif event == "end" and depth > 0:
                        depth -= 1
                continue
            if depth == 0:
                yield child
        else:
            # Handle hyperlinks or inline containers that are not fields
            for event_node in child.iter(f"{W}fldChar"):
                event = event_node.get(f"{W}fldCharType")
                if event == "begin":
                    depth += 1
                elif event == "end" and depth > 0:
                    depth -= 1


def iter_plain_run_segments(paragraph: ET.Element) -> list[list[ET.Element]]:
    """Group contiguous non-field plain-text w:r siblings in a paragraph into segments.

    Word fields (w:fldChar / w:fldSimple), math containers, bookmarks, hyperlinks, and runs
    containing non-text elements (e.g. w:drawing, w:tab, w:br) act as segment boundaries.
    """
    segments: list[list[ET.Element]] = []
    current: list[ET.Element] = []
    depth = 0
    allowed_tags = {f"{W}rPr", f"{W}t"}

    for child in list(paragraph):
        if child.tag in {f"{W}del", f"{W}moveFrom", f"{W}fldSimple"}:
            if current:
                segments.append(current)
                current = []
            continue
        if child.tag == f"{W}r":
            fld_chars = [node.get(f"{W}fldCharType") for node in child.findall(f"{W}fldChar")]
            if fld_chars:
                for event in fld_chars:
                    if event == "begin":
                        depth += 1
                    elif event == "end" and depth > 0:
                        depth -= 1
                if current:
                    segments.append(current)
                    current = []
                continue
            is_plain = (
                depth == 0
                and bool(child.findall(f"{W}t"))
                and all(sub.tag in allowed_tags for sub in child)
            )
            if is_plain:
                current.append(child)
            elif current:
                segments.append(current)
                current = []
        else:
            for event_node in child.iter(f"{W}fldChar"):
                event = event_node.get(f"{W}fldCharType")
                if event == "begin":
                    depth += 1
                elif event == "end" and depth > 0:
                    depth -= 1
            if current:
                segments.append(current)
                current = []

    if current:
        segments.append(current)
    return segments


def replace_plain_matches_in_paragraph(paragraph: ET.Element, find_next_match) -> int:
    """Replace regex/token matches across contiguous plain w:r runs in one paragraph.

    `find_next_match(combined_text)` must return `(start, end, build_replacement)` or None,
    where `build_replacement(first_rpr, last_rpr)` returns replacement `w:r` elements.
    """
    hits = 0
    while True:
        replaced = False
        for segment in iter_plain_run_segments(paragraph):
            spans: list[tuple[int, int, ET.Element, str]] = []
            cursor = 0
            for run in segment:
                run_text = "".join(node.text or "" for node in run.findall(f"{W}t"))
                spans.append((cursor, cursor + len(run_text), run, run_text))
                cursor += len(run_text)
            combined = "".join(item[3] for item in spans)
            match_info = find_next_match(combined)
            if match_info is None:
                continue
            match_start, match_end, build_replacement = match_info
            if match_end <= match_start:
                raise ValueError("Match end must exceed match start when replacing Word runs.")

            i_first = next(idx for idx, (_, end, _, _) in enumerate(spans) if end > match_start)
            i_last = next(idx for idx, (_, end, _, _) in enumerate(spans) if end >= match_end)

            first_start, _, first_run, first_text = spans[i_first]
            last_start, _, last_run, last_text = spans[i_last]
            first_rpr = first_run.find(f"{W}rPr")
            last_rpr = last_run.find(f"{W}rPr")

            prefix_remainder = first_text[: match_start - first_start]
            suffix_remainder = last_text[match_end - last_start :]

            additions: list[ET.Element] = []
            if prefix_remainder:
                additions.append(run_with_text(prefix_remainder, first_rpr))
            additions.extend(build_replacement(first_rpr, last_rpr))
            if suffix_remainder:
                additions.append(run_with_text(suffix_remainder, last_rpr))

            insert_index = list(paragraph).index(first_run)
            for k in range(i_first, i_last + 1):
                paragraph.remove(spans[k][2])
            for offset, node in enumerate(additions):
                paragraph.insert(insert_index + offset, node)

            hits += 1
            replaced = True
            break
        if not replaced:
            break
    return hits


def find_executable(name: str, env_var: str, fallback_paths: list[str]) -> str | None:
    """Locate an external binary via env override, PATH, or common install paths."""
    override = os.environ.get(env_var)
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    direct = shutil.which(name)
    if direct:
        return direct
    for raw in fallback_paths:
        candidate = Path(raw).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def find_pandoc() -> str | None:
    return find_executable(
        "pandoc",
        "BUTTERPAPER_PANDOC",
        [
            "/opt/homebrew/bin/pandoc",
            "/usr/local/bin/pandoc",
            "/usr/bin/pandoc",
            "~/.local/bin/pandoc",
        ],
    )


def find_node() -> str | None:
    return find_executable(
        "node",
        "BUTTERPAPER_NODE",
        [
            "~/.local/share/vite-plus/bin/node",
            "/opt/homebrew/bin/node",
            "/usr/local/bin/node",
            "~/.local/bin/node",
        ],
    )
