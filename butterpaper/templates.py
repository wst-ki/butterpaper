"""Inspect and compile arbitrary Word (.dotx/.docx) publisher templates into Butterpaper profiles."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from butterpaper.docx_xml import (
    CT,
    CT_NS,
    MM_PER_INCH,
    REL,
    REL_NS,
    TWIPS_PER_INCH,
    VT_NS,
    W,
    register_namespaces,
    serialize_opc_xml,
    serialize_word_xml,
    text_width_twips_from_root,
)

DC_NS = "http://purl.org/dc/elements/1.1/"
CORE_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
EP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
DC = f"{{{DC_NS}}}"
CORE_CP = f"{{{CORE_CP_NS}}}"
EP = f"{{{EP_NS}}}"

TEMPLATE_MAIN_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
DOCUMENT_MAIN_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"

STRIP_PACKAGE_PARTS = {
    "word/attachedToolbars.bin",
    "word/customizations.xml",
    "word/_rels/customizations.xml.rels",
}

_PANDOC_ROLE_ORDER = [
    "Title",
    "Subtitle",
    "Author",
    "Abstract",
    "Heading1",
    "Heading2",
    "Heading3",
    "Heading4",
    "FirstParagraph",
    "BodyText",
    "BlockText",
    "TableCaption",
    "ImageCaption",
    "Bibliography",
    "FootnoteText",
]

_ROLE_CANDIDATES: dict[str, list[str]] = {
    "Title": ["Title", "Articletitle", "PaperTitle", "ManuscriptTitle", "DocumentTitle", "Title1"],
    "Subtitle": ["Subtitle", "ArticleSubtitle", "PaperSubtitle"],
    "Author": ["Author", "Authornames", "Authors", "AuthorList", "AuthorName"],
    "Abstract": ["Abstract", "AbstractText", "AbstractBody"],
    "Heading1": ["Heading1", "heading 1"],
    "Heading2": ["Heading2", "heading 2"],
    "Heading3": ["Heading3", "heading 3"],
    "Heading4": ["Heading4", "heading 4"],
    "BlockText": ["BlockText", "Displayedquotation", "BlockQuote", "Quotation", "Quote", "Extract"],
    "TableCaption": ["TableCaption", "Tabletitle", "TableCaption1", "TableTitle", "TableHead"],
    "ImageCaption": ["ImageCaption", "Figurecaption", "Figcaption", "FigureTitle", "FigureCaption"],
    "Bibliography": ["Bibliography", "References", "Reference", "ReferenceList", "RefList", "BibEntry"],
    "FootnoteText": ["FootnoteText", "Footnotes", "Footnote", "footnote text"],
}

_EXTRA_SEMANTIC_NORMALIZED = {
    "affiliation",
    "affiliations",
    "correspondencedetails",
    "correspondence",
    "keywords",
    "subjectcodes",
    "acknowledgements",
    "acknowledgments",
    "notesoncontributors",
    "displayedequation",
    "receiveddates",
    "funding",
    "disclosure",
    "conflictsofinterest",
    "heading4paragraph",
    "runninghead",
    "authornotes",
    "highlights",
    "highlight",
    "graphicalabstract",
}

_CJK_FONT_HINTS = ("simsun", "simhei", "kaiti", "fangsong", "noto sans cjk", "source han", "pingfang", "宋体", "黑体", "微软雅黑", "楷体")


def _norm_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _int_attr(element: ET.Element | None, attr: str) -> int | None:
    if element is None:
        return None
    raw = element.get(attr)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_style_entry(st: ET.Element) -> dict[str, object]:
    stype = st.get(f"{W}type") or ""
    sid = st.get(f"{W}styleId") or ""
    name_el = st.find(f"{W}name")
    sname = name_el.get(f"{W}val") if name_el is not None else sid
    based_el = st.find(f"{W}basedOn")
    based = based_el.get(f"{W}val") if based_el is not None else ""

    ppr = st.find(f"{W}pPr")
    rpr = st.find(f"{W}rPr")

    jc_el = ppr.find(f"{W}jc") if ppr is not None else None
    jc = jc_el.get(f"{W}val") if jc_el is not None else None

    indent: dict[str, int] = {}
    ind_el = ppr.find(f"{W}ind") if ppr is not None else None
    if ind_el is not None:
        for k, v in ind_el.attrib.items():
            short = k.split("}")[-1]
            try:
                indent[short] = int(v)
            except ValueError:
                pass

    spacing: dict[str, str] = {}
    sp_el = ppr.find(f"{W}spacing") if ppr is not None else None
    if sp_el is not None:
        spacing = {k.split("}")[-1]: v for k, v in sp_el.attrib.items()}

    font: dict[str, str] = {}
    size_pt: float | None = None
    bold = False
    italic = False
    if rpr is not None:
        rf = rpr.find(f"{W}rFonts")
        if rf is not None:
            font = {k.split("}")[-1]: v for k, v in rf.attrib.items()}
        sz = _int_attr(rpr.find(f"{W}sz"), f"{W}val")
        if sz is not None:
            size_pt = sz / 2.0
        bold = rpr.find(f"{W}b") is not None
        italic = rpr.find(f"{W}i") is not None

    return {
        "type": stype,
        "style_id": sid,
        "name": sname,
        "based_on": based,
        "font": font,
        "size_pt": size_pt,
        "bold": bold,
        "italic": italic,
        "jc": jc,
        "indent": indent,
        "spacing": spacing,
        "has_numbering": ppr.find(f"{W}numPr") is not None if ppr is not None else False,
    }


def _find_style_id(para_styles: list[dict[str, object]], candidates: list[str]) -> str | None:
    by_exact_id = {str(s["style_id"]): str(s["style_id"]) for s in para_styles}
    by_lower_id = {str(s["style_id"]).lower(): str(s["style_id"]) for s in para_styles}
    by_norm_id = {_norm_key(str(s["style_id"])): str(s["style_id"]) for s in para_styles}
    by_norm_name = {_norm_key(str(s["name"])): str(s["style_id"]) for s in para_styles}

    for cand in candidates:
        if cand in by_exact_id:
            return by_exact_id[cand]
    for cand in candidates:
        low = cand.lower()
        if low in by_lower_id:
            return by_lower_id[low]
    for cand in candidates:
        nk = _norm_key(cand)
        if nk in by_norm_id:
            return by_norm_id[nk]
        if nk in by_norm_name:
            return by_norm_name[nk]
    return None


def _detect_locale(doc_defaults: dict[str, str], sample_structure: list[dict[str, str]]) -> str:
    lang = (doc_defaults.get("lang") or "").strip()
    if lang.lower().startswith("zh"):
        return "zh-CN"
    if lang.lower().startswith("en"):
        return lang
    fonts_combined = " ".join(
        [doc_defaults.get("latin_font", ""), doc_defaults.get("east_asia_font", "")]
    ).lower()
    if any(hint in fonts_combined for hint in _CJK_FONT_HINTS):
        return "zh-CN"
    sample_text = " ".join(item["text"] for item in sample_structure)
    if any("\u4e00" <= ch <= "\u9fff" for ch in sample_text):
        return "zh-CN"
    if doc_defaults.get("latin_font"):
        return "en-US"
    return "zh-CN"


def inspect_template(source: Path) -> dict[str, object]:
    """Inspect an arbitrary .dotx or .docx Word template without modifying it."""
    if not source.is_file():
        raise ValueError(f"Word template does not exist: {source}")
    if source.suffix.lower() in {".dotm", ".docm"}:
        raise ValueError(
            f"Macro-enabled Word templates ({source.suffix}) are not supported; save as .dotx or .docx first."
        )
    try:
        z = zipfile.ZipFile(source, "r")
    except zipfile.BadZipFile as error:
        raise ValueError(f"Invalid OOXML package: {source}") from error

    with z:
        names = set(z.namelist())
        if "word/vbaProject.bin" in names:
            raise ValueError(
                f"Template contains VBA macros (word/vbaProject.bin), which are rejected: {source.name}"
            )
        missing = [m for m in ("[Content_Types].xml", "word/document.xml", "word/styles.xml") if m not in names]
        if missing:
            raise ValueError(f"Template is missing required OOXML parts {missing}: {source.name}")

        ct_text = z.read("[Content_Types].xml").decode("utf-8", errors="replace")
        source_type = "dotx" if (TEMPLATE_MAIN_CT in ct_text or source.suffix.lower() == ".dotx") else "docx"

        doc_root = ET.fromstring(z.read("word/document.xml"))
        styles_root = ET.fromstring(z.read("word/styles.xml"))

    text_width_twips = text_width_twips_from_root(doc_root)
    text_width_mm = round(text_width_twips / TWIPS_PER_INCH * MM_PER_INCH, 2)

    sections = list(doc_root.iter(f"{W}sectPr"))
    sect = sections[-1] if sections else None
    pg_sz = sect.find(f"{W}pgSz") if sect is not None else None
    pg_mar = sect.find(f"{W}pgMar") if sect is not None else None
    page_info: dict[str, object] = {
        "width_twips": _int_attr(pg_sz, f"{W}w"),
        "height_twips": _int_attr(pg_sz, f"{W}h"),
        "margins_twips": {
            edge: _int_attr(pg_mar, f"{W}{edge}")
            for edge in ("top", "bottom", "left", "right", "header", "footer")
            if _int_attr(pg_mar, f"{W}{edge}") is not None
        },
        "text_width_twips": text_width_twips,
        "text_width_mm": text_width_mm,
    }

    doc_defaults: dict[str, str] = {"latin_font": "", "east_asia_font": "", "lang": ""}
    dd = styles_root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
    if dd is not None:
        rf = dd.find(f"{W}rFonts")
        if rf is not None:
            doc_defaults["latin_font"] = rf.get(f"{W}ascii") or rf.get(f"{W}hAnsi") or ""
            doc_defaults["east_asia_font"] = rf.get(f"{W}eastAsia") or ""
        lg = dd.find(f"{W}lang")
        if lg is not None:
            doc_defaults["lang"] = lg.get(f"{W}val") or ""

    styles: list[dict[str, object]] = []
    for st in styles_root.findall(f"{W}style"):
        if st.get(f"{W}type") in {"paragraph", "table"}:
            styles.append(_parse_style_entry(st))

    para_styles = [s for s in styles if s["type"] == "paragraph" and s["style_id"]]
    para_by_id = {str(s["style_id"]): s for s in para_styles}

    sample_structure: list[dict[str, str]] = []
    body = doc_root.find(f"{W}body")
    if body is not None:
        for child in list(body):
            if child.tag != f"{W}p":
                continue
            txt = "".join(t.text or "" for t in child.iter(f"{W}t")).strip()
            if not txt:
                continue
            ps = child.find(f"{W}pPr/{W}pStyle")
            sid = ps.get(f"{W}val") if ps is not None else "Normal"
            sample_structure.append({"style_id": str(sid), "text": txt[:120]})

    suggested_style_map: dict[str, str] = {}
    for role, candidates in _ROLE_CANDIDATES.items():
        found = _find_style_id(para_styles, candidates)
        if found:
            suggested_style_map[role] = found

    # Special handling for FirstParagraph vs BodyText distinction (e.g. TF Paragraph vs Newparagraph)
    if "FirstParagraph" in para_by_id:
        suggested_style_map["FirstParagraph"] = "FirstParagraph"
        body_hit = _find_style_id(para_styles, ["BodyText", "Newparagraph", "Body", "MainText", "TextBody", "Normal"])
        if body_hit:
            suggested_style_map["BodyText"] = body_hit
    else:
        para_style = _find_style_id(para_styles, ["Paragraph", "BodyTextFirst", "TextFirst"])
        body_indented = _find_style_id(
            para_styles,
            ["BodyText", "Newparagraph", "Body", "MainText", "TextBody", "BodyTextIndent"],
        )
        if para_style and body_indented:
            suggested_style_map["FirstParagraph"] = para_style
            suggested_style_map["BodyText"] = body_indented
        elif body_indented:
            suggested_style_map["BodyText"] = body_indented
            suggested_style_map["FirstParagraph"] = body_indented
        elif para_style:
            suggested_style_map["FirstParagraph"] = para_style
            suggested_style_map["BodyText"] = para_style
        elif "Normal" in para_by_id:
            suggested_style_map["FirstParagraph"] = "Normal"
            suggested_style_map["BodyText"] = "Normal"

    # Keep canonical Pandoc role ordering
    ordered_map = {role: suggested_style_map[role] for role in _PANDOC_ROLE_ORDER if role in suggested_style_map}
    unmapped_roles = [role for role in _PANDOC_ROLE_ORDER if role not in ordered_map]

    mapped_targets = set(ordered_map.values())
    extra_semantic_styles: list[dict[str, str]] = []
    for st in para_styles:
        sid = str(st["style_id"])
        sname = str(st["name"])
        if sid in mapped_targets:
            continue
        if _norm_key(sid) in _EXTRA_SEMANTIC_NORMALIZED or _norm_key(sname) in _EXTRA_SEMANTIC_NORMALIZED:
            extra_semantic_styles.append({"style_id": sid, "name": sname})

    detected_locale = _detect_locale(doc_defaults, sample_structure)
    fp_target = ordered_map.get("FirstParagraph")
    bt_target = ordered_map.get("BodyText")
    fp_indent = para_by_id.get(fp_target, {}).get("indent", {}) if fp_target else {}
    fp_has_firstline = isinstance(fp_indent, dict) and fp_indent.get("firstLine", 0) > 0
    if (fp_target and bt_target and fp_target != bt_target and not fp_has_firstline) or detected_locale.lower().startswith("en"):
        rec_first_indent = "preserve_template"
    else:
        rec_first_indent = "match_body"

    return {
        "source_name": source.name,
        "source_type": source_type,
        "page": page_info,
        "doc_defaults": doc_defaults,
        "detected_locale": detected_locale,
        "styles": styles,
        "sample_structure": sample_structure,
        "suggested_style_map": ordered_map,
        "unmapped_roles": unmapped_roles,
        "extra_semantic_styles": extra_semantic_styles,
        "recommended_first_paragraph_indent": rec_first_indent,
    }


def _ensure_helper_styles(styles_root: ET.Element, doc_defaults: dict[str, str], is_english: bool) -> None:
    by_id = {st.get(f"{W}styleId"): st for st in styles_root.findall(f"{W}style") if st.get(f"{W}styleId")}
    latin_font = doc_defaults.get("latin_font") or "Times New Roman"
    east_asia_font = doc_defaults.get("east_asia_font") or latin_font

    def _add_rpr_font_and_size(parent: ET.Element, half_pt: int, *, bold: bool = False) -> None:
        rpr = ET.SubElement(parent, f"{W}rPr")
        rf = ET.SubElement(rpr, f"{W}rFonts")
        rf.set(f"{W}ascii", latin_font)
        rf.set(f"{W}hAnsi", latin_font)
        rf.set(f"{W}eastAsia", east_asia_font)
        rf.set(f"{W}cs", latin_font)
        if bold:
            ET.SubElement(rpr, f"{W}b")
            ET.SubElement(rpr, f"{W}bCs")
        ET.SubElement(rpr, f"{W}sz", {f"{W}val": str(half_pt)})
        ET.SubElement(rpr, f"{W}szCs", {f"{W}val": str(half_pt)})

    for fig_id, fig_name, keep_next in (
        ("CaptionedFigure", "Captioned Figure", True),
        ("Figure", "Figure", False),
    ):
        if fig_id in by_id:
            continue
        st = ET.SubElement(
            styles_root,
            f"{W}style",
            {f"{W}type": "paragraph", f"{W}customStyle": "1", f"{W}styleId": fig_id},
        )
        ET.SubElement(st, f"{W}name", {f"{W}val": fig_name})
        ET.SubElement(st, f"{W}basedOn", {f"{W}val": "Normal"})
        ppr = ET.SubElement(st, f"{W}pPr")
        if keep_next:
            ET.SubElement(ppr, f"{W}keepNext")
        ET.SubElement(ppr, f"{W}spacing", {f"{W}before": "120", f"{W}after": "60", f"{W}line": "240", f"{W}lineRule": "auto"})
        ET.SubElement(ppr, f"{W}ind", {f"{W}left": "0", f"{W}firstLine": "0"})
        ET.SubElement(ppr, f"{W}jc", {f"{W}val": "center"})

    if "TableNote" not in by_id:
        tn = ET.SubElement(
            styles_root,
            f"{W}style",
            {f"{W}type": "paragraph", f"{W}customStyle": "1", f"{W}styleId": "TableNote"},
        )
        ET.SubElement(tn, f"{W}name", {f"{W}val": "Table Note"})
        ET.SubElement(tn, f"{W}basedOn", {f"{W}val": "Normal"})
        ppr = ET.SubElement(tn, f"{W}pPr")
        ET.SubElement(ppr, f"{W}spacing", {f"{W}before": "40", f"{W}after": "120", f"{W}line": "276", f"{W}lineRule": "auto"})
        ET.SubElement(ppr, f"{W}ind", {f"{W}left": "0", f"{W}firstLine": "0"})
        ET.SubElement(ppr, f"{W}jc", {f"{W}val": "left"})
        _add_rpr_font_and_size(tn, 19)

    if "AbstractTitle" not in by_id and "Abstract" in by_id:
        at = ET.SubElement(
            styles_root,
            f"{W}style",
            {f"{W}type": "paragraph", f"{W}customStyle": "1", f"{W}styleId": "AbstractTitle"},
        )
        ET.SubElement(at, f"{W}name", {f"{W}val": "Abstract Title"})
        ET.SubElement(at, f"{W}basedOn", {f"{W}val": "Abstract"})
        ppr = ET.SubElement(at, f"{W}pPr")
        ET.SubElement(ppr, f"{W}keepNext")
        ET.SubElement(ppr, f"{W}spacing", {f"{W}before": "240", f"{W}after": "60", f"{W}line": "276", f"{W}lineRule": "auto"})
        ET.SubElement(ppr, f"{W}ind", {f"{W}left": "0", f"{W}firstLine": "0"})
        _add_rpr_font_and_size(at, 22 if is_english else 24, bold=True)

    if "Compact" not in by_id:
        cp = ET.SubElement(
            styles_root,
            f"{W}style",
            {f"{W}type": "paragraph", f"{W}customStyle": "1", f"{W}styleId": "Compact"},
        )
        ET.SubElement(cp, f"{W}name", {f"{W}val": "Compact"})
        ET.SubElement(cp, f"{W}basedOn", {f"{W}val": "Normal"})
        ppr = ET.SubElement(cp, f"{W}pPr")
        ET.SubElement(ppr, f"{W}spacing", {f"{W}before": "40", f"{W}after": "40", f"{W}line": "276", f"{W}lineRule": "auto"})
        ET.SubElement(ppr, f"{W}ind", {f"{W}left": "0", f"{W}firstLine": "0"})


def _build_reference_docx(
    source: Path,
    target_docx: Path,
    *,
    profile_name: str,
    doc_defaults: dict[str, str],
    is_english: bool,
) -> None:
    target_docx.parent.mkdir(parents=True, exist_ok=True)
    skip_rel_targets = {Path(p).name for p in STRIP_PACKAGE_PARTS}
    skip_ct_parts = {f"/{p}" for p in STRIP_PACKAGE_PARTS}

    with zipfile.ZipFile(source, "r") as zin, zipfile.ZipFile(target_docx, "w", zipfile.ZIP_DEFLATED) as zout:
        for member in zin.infolist():
            if member.filename in STRIP_PACKAGE_PARTS:
                continue
            data = zin.read(member.filename)

            if member.filename == "[Content_Types].xml":
                register_namespaces(data)
                ct_root = ET.fromstring(data)
                for node in list(ct_root):
                    part_name = node.get("PartName", "")
                    if part_name in skip_ct_parts:
                        ct_root.remove(node)
                        continue
                    if part_name == "/word/document.xml" and node.get("ContentType") == TEMPLATE_MAIN_CT:
                        node.set("ContentType", DOCUMENT_MAIN_CT)
                data = serialize_opc_xml(ct_root, CT_NS)

            elif member.filename == "word/_rels/document.xml.rels":
                register_namespaces(data)
                rels_root = ET.fromstring(data)
                for rel in list(rels_root):
                    target = (rel.get("Target") or "").lstrip("/")
                    if target in skip_rel_targets or f"word/{target}" in STRIP_PACKAGE_PARTS:
                        rels_root.remove(rel)
                data = serialize_opc_xml(rels_root, REL_NS)

            elif member.filename == "word/document.xml":
                register_namespaces(data)
                doc_root = ET.fromstring(data)
                body = doc_root.find(f"{W}body")
                if body is not None:
                    sect = body.find(f"{W}sectPr")
                    for child in list(body):
                        body.remove(child)
                    ET.SubElement(body, f"{W}p")
                    if sect is not None:
                        body.append(sect)
                data = serialize_word_xml(doc_root)

            elif member.filename == "docProps/app.xml":
                register_namespaces(data)
                app_root = ET.fromstring(data)
                tpl_el = app_root.find(f"{EP}Template")
                if tpl_el is not None:
                    tpl_el.text = "Normal.dotm"
                data = serialize_opc_xml(app_root, EP_NS, {"vt": VT_NS})

            elif member.filename == "docProps/core.xml":
                register_namespaces(data)
                core_root = ET.fromstring(data)
                for tag_name in (f"{DC}creator", f"{CORE_CP}lastModifiedBy", f"{CORE_CP}lastPrinted"):
                    el = core_root.find(tag_name)
                    if el is not None:
                        core_root.remove(el)
                title_el = core_root.find(f"{DC}title")
                if title_el is None:
                    title_el = ET.SubElement(core_root, f"{DC}title")
                title_el.text = profile_name
                data = ET.tostring(core_root, encoding="utf-8", xml_declaration=True)

            elif member.filename == "word/styles.xml":
                register_namespaces(data)
                styles_root = ET.fromstring(data)
                _ensure_helper_styles(styles_root, doc_defaults, is_english)
                data = serialize_word_xml(styles_root)

            zout.writestr(member, data)


def _render_starter_md(
    *,
    profile_name: str,
    locale: str,
    zotero_style: str,
    style_map: dict[str, str],
    extra_semantic_styles: list[dict[str, str]],
) -> str:
    is_en = locale.lower().startswith("en")
    extra_by_norm = {_norm_key(item["style_id"]): item["name"] for item in extra_semantic_styles}
    has_affil_or_corr = any(
        k in extra_by_norm
        for k in ("affiliation", "affiliations", "correspondencedetails", "correspondence")
    )
    use_body_abstract = has_affil_or_corr and ("Abstract" in style_map)

    lines: list[str] = [
        "---",
        f'title: {"Sample Journal Manuscript Title" if is_en else "示例论文主标题"}',
    ]
    if "Subtitle" in style_map:
        lines.append(f'subtitle: {"Prepared with Butterpaper Template Adapter" if is_en else "基于 Butterpaper 模板适配器生成"}')
    lines.extend(
        [
            "author:",
            f'  - {"Author Name a* and Second Author b" if is_en else "第一作者 a*，第二作者 b"}',
        ]
    )
    if not use_body_abstract:
        lines.append(
            f'abstract: {"Provide your structured abstract here following the journal guidelines." if is_en else "在此填写符合期刊规范的论文摘要。"}'
        )
    lines.extend(
        [
            f"bp_profile: {profile_name}",
            "bp_mode: live",
            f"bp_zotero_style: {zotero_style}",
            "bp_force: true",
            "---",
            "",
        ]
    )

    def _emit_div(norm_keys: tuple[str, ...], text: str) -> None:
        for nk in norm_keys:
            if nk in extra_by_norm:
                style_label = extra_by_norm[nk]
                lines.extend([f'::: {{custom-style="{style_label}"}}', text, ":::", ""])
                return

    if is_en:
        _emit_div(("affiliation", "affiliations"), "a Department, University, City, Country; b Department, University, City, Country")
        _emit_div(("correspondencedetails", "correspondence"), "CONTACT Author Name. Email: author@example.edu")
        if use_body_abstract:
            lines.extend(
                [
                    '::: {custom-style="Abstract"}',
                    "Provide your structured abstract here following the journal guidelines.",
                    ":::",
                    "",
                ]
            )
        _emit_div(("keywords",), "Keywords: reproducible publishing; GIS; Markdown; Zotero")
        _emit_div(("subjectcodes",), "Subject classification codes: optional classification code")
        lines.extend(
            [
                "# Introduction",
                "",
                "First paragraph after a heading uses the template's non-indented first paragraph style [@citekey2024].",
                "",
                "Subsequent paragraphs automatically use the body paragraph style (such as indented paragraphs when defined by the journal).",
                "",
                "> Example displayed quotation paragraph for extended excerpts.",
                "",
                "# Methods and Results",
                "",
                "Linear formulation is given in Eq. (1), workflow overview in Fig. 1, and benchmark summary in Table 1.",
                "",
                "$$",
                r"y = \alpha x + \beta \tag{1}",
                "$$",
                "",
                "![Schematic diagram](assets/demo-fig1.png){width=110mm}",
                "Figure 1. Replace with your figure caption.",
                "",
                "Table 1. Summary of evaluation metrics.",
                "",
                "| Metric | Value | Unit |",
                "| :---: | :---: | :---: |",
                "| Accuracy | 98.5 | % |",
                "| Runtime | 1.2 | s |",
                "",
                "Note: Add table notes or data sources here.",
                "",
            ]
        )
        _emit_div(("acknowledgements", "acknowledgments"), "Acknowledge funding grants and anonymous reviewers after double-blind peer review.")
        _emit_div(("notesoncontributors",), "Author biographical notes if required by the journal.")
        lines.extend(["# References", ""])
    else:
        _emit_div(("affiliation", "affiliations"), "a 作者单位全称，城市 邮编")
        _emit_div(("correspondencedetails", "correspondence"), "*通信作者：author@example.edu")
        if use_body_abstract:
            lines.extend(
                [
                    '::: {custom-style="Abstract"}',
                    "在此填写符合期刊规范的论文摘要。",
                    ":::",
                    "",
                ]
            )
        _emit_div(("keywords",), "关键词：可复现写作；Markdown；Zotero；确定性排版")
        lines.extend(
            [
                "# 1 引言",
                "",
                "章节首段将自动应用模板的首段样式 [@citekey2024]。",
                "",
                "后续自然段应用模板的正文段落样式。",
                "",
                "# 2 方法与结果",
                "",
                "线性模型见式（1），流程见图1，核心指标汇总见表1。",
                "",
                "$$",
                r"y = \alpha x + \beta \tag{1}",
                "$$",
                "",
                "![示例图](assets/demo-fig1.png){width=110mm}",
                "图1 示例流程图",
                "",
                "表1 示例指标汇总",
                "",
                "| 指标 | 数值 | 单位 |",
                "| :---: | :---: | :---: |",
                "| 一致性 | 100.0 | % |",
                "| 耗时 | 1.2 | s |",
                "",
                "注：指标说明或数据来源。",
                "",
            ]
        )
        _emit_div(("acknowledgements", "acknowledgments"), "基金项目与致谢说明。")
        lines.extend(["# 参考文献", ""])

    return "\n".join(lines)


def adapt_template(
    source: Path,
    out_dir: Path,
    *,
    name: str | None = None,
    style_map_override: dict[str, str] | None = None,
    zotero_style: str | None = None,
    csl: Path | None = None,
    table_cell_align: str = "center",
    table_mode: str = "three_line",
    force: bool = False,
) -> dict[str, object]:
    """Compile a user-supplied .dotx/.docx Word template into a Butterpaper format profile."""
    if table_cell_align not in {"center", "preserve", "left"}:
        raise ValueError(f"Unsupported table_cell_align: {table_cell_align!r}")
    if table_mode not in {"three_line", "none"}:
        raise ValueError(f"Unsupported table_mode: {table_mode!r}")

    profile_name = name or out_dir.name
    ref_out = out_dir / "reference.docx"
    meta_out = out_dir / "profile.json"
    starter_out = out_dir / "starter.md"

    if not force:
        for existing in (ref_out, meta_out, starter_out):
            if existing.exists():
                raise ValueError(f"Target profile file already exists (use --force to overwrite): {existing}")

    report = inspect_template(source)
    valid_para_styles = {
        str(s["style_id"])
        for s in report["styles"]  # type: ignore[index]
        if s["type"] == "paragraph" and s["style_id"]
    }

    suggested = dict(report["suggested_style_map"])  # type: ignore[arg-type]
    if style_map_override:
        for k, v in style_map_override.items():
            if v not in valid_para_styles:
                raise ValueError(
                    f"style_map override for {k!r} references unknown paragraph styleId {v!r} in {source.name}."
                )
        style_map = {**suggested, **style_map_override}
    else:
        style_map = suggested

    locale = str(report["detected_locale"])
    is_en = locale.lower().startswith("en")
    doc_defaults = dict(report["doc_defaults"])  # type: ignore[arg-type]

    default_zotero_style = zotero_style or ("chicago-author-date" if is_en else "butterpaper-gbt7714-numeric-superscript")
    out_dir.mkdir(parents=True, exist_ok=True)

    _build_reference_docx(
        source,
        ref_out,
        profile_name=profile_name,
        doc_defaults=doc_defaults,
        is_english=is_en,
    )

    csl_rel = ""
    if csl is not None:
        resolved_csl = csl.expanduser().resolve()
        if not resolved_csl.is_file():
            raise ValueError(f"CSL file does not exist: {resolved_csl}")
        copied_csl = out_dir / resolved_csl.name
        if copied_csl.resolve() != resolved_csl:
            shutil.copyfile(resolved_csl, copied_csl)
        csl_rel = copied_csl.name

    latin_font = doc_defaults.get("latin_font") or "Times New Roman"
    east_asia_font = doc_defaults.get("east_asia_font") or latin_font
    bib_heading = "References" if is_en else "参考文献"
    bib_placeholder = (
        "Run Zotero Refresh in Word to populate the bibliography."
        if is_en
        else "请在 Word 中执行 Zotero Refresh，生成参考文献表。"
    )
    first_indent = str(report["recommended_first_paragraph_indent"])
    extra_styles = list(report["extra_semantic_styles"])  # type: ignore[arg-type]

    profile_payload: dict[str, object] = {
        "name": profile_name,
        "description": f"Adapted Butterpaper profile generated from {source.name} ({locale}).",
        "source_template": source.name,
        "locale": locale,
        "first_paragraph_indent": first_indent,
        "bibliography_heading": bib_heading,
        "bibliography_placeholder": bib_placeholder,
        "page": report["page"],
        "typography": {
            "latin_font": latin_font,
            "east_asia_font": east_asia_font,
        },
        "style_map": style_map,
        "extra_semantic_styles": extra_styles,
        "table": {
            "mode": table_mode,
            "cell_align": table_cell_align,
            "font_size_pt": 10.5,
        },
        "default_zotero_style": default_zotero_style,
        "default_csl": csl_rel,
    }
    meta_out.write_text(json.dumps(profile_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    starter_out.write_text(
        _render_starter_md(
            profile_name=profile_name,
            locale=locale,
            zotero_style=default_zotero_style,
            style_map=style_map,
            extra_semantic_styles=extra_styles,
        ),
        encoding="utf-8",
    )

    return {
        "profile_name": profile_name,
        "profile_dir": str(out_dir),
        "reference_docx": str(ref_out),
        "profile_json": str(meta_out),
        "starter_md": str(starter_out),
        "locale": locale,
        "first_paragraph_indent": first_indent,
        "style_map": style_map,
        "extra_semantic_styles": extra_styles,
        "unmapped_roles": report["unmapped_roles"],
    }
