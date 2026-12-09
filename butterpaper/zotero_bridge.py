#!/usr/bin/env python3
"""Archive Zotero body fields inside Markdown, restore them offline, and inspect DOCX structure.

Scope: inline body citations and a bibliography field contained in one paragraph
(with spanning bibliography inspection supported). Unsupported archive layouts fail explicitly.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
import uuid
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from butterpaper.docx_xml import (
    CP,
    CP_NS,
    CT,
    CT_NS,
    M,
    REL,
    REL_NS,
    VT,
    VT_NS,
    W,
    field_runs,
    find_pandoc,
    paragraph_text,
    register_namespaces,
    rewrite_package,
    serialize_opc_xml,
    serialize_word_xml,
    text_run,
)

ARCHIVE_RE = re.compile(r"\n?<!-- zotero-bridge:v1\n(.*?)\n-->\s*\Z", re.S)


def validate_code(code: str) -> str:
    match = re.fullmatch(r"\s*ADDIN ZOTERO_(ITEM CSL_CITATION|BIBL)\s+(.+?)\s*", code, re.S)
    if not match:
        raise ValueError("Only Zotero citation/bibliography ADDIN fields may be restored.")
    payload, end = json.JSONDecoder().raw_decode(match[2])
    suffix = match[2][end:].strip()
    if not isinstance(payload, dict) or suffix not in {"", "CSL_BIBLIOGRAPHY"}:
        raise ValueError("Invalid Zotero field payload/suffix.")
    kind = "citation" if match[1].startswith("ITEM") else "bibliography"
    if kind == "citation" and (not payload.get("citationID") or not payload.get("citationItems")):
        raise ValueError("Citation has no citationID or citationItems.")
    return kind


def field_records(root: ET.Element, allow_bibliography_spanning: bool = False) -> list[dict]:
    """Read simple and complex body Zotero fields without flattening split instructions."""
    records: list[dict] = []
    stack: list[dict] = []
    for paragraph in root.iter(W + "p"):
        for index, child in enumerate(paragraph):
            if child.tag in {W + "del", W + "moveFrom"}:
                continue
            if child.tag == W + "fldSimple":
                code = child.get(W + "instr", "")
                if "ZOTERO_" in code:
                    kind = validate_code(code)
                    records.append(
                        {
                            "paragraph": paragraph,
                            "start": index,
                            "end": index,
                            "field_code": code,
                            "kind": kind,
                            "cached_text": "".join(t.text or "" for t in child.iter(W + "t")),
                        }
                    )
                continue
            for node in child.iter():
                if node.tag == W + "fldChar":
                    event = node.get(W + "fldCharType")
                    if event == "begin":
                        stack.append(
                            {
                                "start": index,
                                "paragraph": paragraph,
                                "field_code": "",
                                "cached_text": "",
                                "result": False,
                            }
                        )
                    elif event == "separate" and stack:
                        stack[-1]["result"] = True
                    elif event == "end" and stack:
                        record = stack.pop()
                        if "ZOTERO_" in record["field_code"]:
                            if stack:
                                raise ValueError("Nested Zotero fields are not supported.")
                            kind = validate_code(record["field_code"])
                            if record["paragraph"] is not paragraph and kind != "bibliography":
                                raise ValueError("Cross-paragraph Zotero citations are not supported.")
                            record.update(end_paragraph=paragraph, end=index, kind=kind)
                            records.append(record)
                elif node.tag == W + "instrText" and stack and not stack[-1]["result"]:
                    stack[-1]["field_code"] += node.text or ""
                elif node.tag == W + "t" and stack and stack[-1]["result"]:
                    stack[-1]["cached_text"] += node.text or ""
        if any("ZOTERO_" in record["field_code"] for record in stack) and not allow_bibliography_spanning:
            raise ValueError("A Zotero field spans paragraphs; archive export refuses this layout.")
    if any("ZOTERO_" in record["field_code"] for record in stack):
        raise ValueError("Unclosed Zotero field.")
    return records


def _collect_all_field_instructions(root: ET.Element) -> list[str]:
    """Collect all Word field instructions (SEQ, REF, ZOTERO, etc.) for structural inspection."""
    instructions: list[str] = []
    stack: list[dict] = []
    for paragraph in root.iter(W + "p"):
        for child in paragraph:
            if child.tag in {W + "del", W + "moveFrom"}:
                continue
            if child.tag == W + "fldSimple":
                instr = (child.get(W + "instr") or "").strip()
                if instr:
                    instructions.append(instr)
                continue
            for node in child.iter():
                if node.tag == W + "fldChar":
                    event = node.get(W + "fldCharType")
                    if event == "begin":
                        stack.append({"code": "", "result": False})
                    elif event == "separate" and stack:
                        stack[-1]["result"] = True
                    elif event == "end" and stack:
                        rec = stack.pop()
                        code = rec["code"].strip()
                        if code:
                            instructions.append(code)
                elif node.tag == W + "instrText" and stack and not stack[-1]["result"]:
                    stack[-1]["code"] += node.text or ""
    return instructions


def _paragraph_style_id(paragraph: ET.Element) -> str | None:
    ppr = paragraph.find(W + "pPr")
    ps = ppr.find(W + "pStyle") if ppr is not None else None
    return ps.get(W + "val") if ps is not None else None


def inspect_docx(path: Path) -> dict:
    """Inspect Zotero fields, document preferences, figure/table/equation SEQ/REF fields, and table notes."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
        zotero_prefs: list[str] = []
        if "docProps/custom.xml" in z.namelist():
            props = ET.fromstring(z.read("docProps/custom.xml"))
            zotero_prefs = [
                p.get("name", "")
                for p in props
                if p.get("name", "").startswith("ZOTERO_PREF_")
            ]
    records = field_records(root, allow_bibliography_spanning=True)
    all_instr = _collect_all_field_instructions(root)
    bookmarks = [
        b.get(W + "name", "")
        for b in root.iter(W + "bookmarkStart")
        if b.get(W + "name")
    ]
    seq_fields = [i for i in all_instr if re.match(r"^SEQ\s+", i)]
    ref_fields = [i for i in all_instr if re.match(r"^REF\s+", i)]
    equation_tables = sum(
        1 for tbl in root.iter(W + "tbl") if tbl.find(f".//{M}oMathPara") is not None
    )
    content_tables = sum(
        1 for tbl in root.iter(W + "tbl") if tbl.find(f".//{M}oMathPara") is None
    )
    table_notes = sum(1 for p in root.iter(W + "p") if _paragraph_style_id(p) == "TableNote")
    return {
        "citation_fields": sum(r["kind"] == "citation" for r in records),
        "bibliography_fields": sum(r["kind"] == "bibliography" for r in records),
        "zotero_preferences": zotero_prefs,
        "seq_fields": len(seq_fields),
        "ref_fields": len(ref_fields),
        "figure_bookmarks": [b for b in bookmarks if b.startswith("_BPFigure")],
        "table_bookmarks": [b for b in bookmarks if b.startswith("_BPTable")],
        "equation_bookmarks": [b for b in bookmarks if b.startswith("_BPEquation")],
        "equation_tables": equation_tables,
        "content_tables": content_tables,
        "table_notes": table_notes,
        "field_codes": [r["field_code"] for r in records],
    }


def _matches_bibliography_heading(text: str, expected_heading: str) -> bool:
    normalized = re.sub(r"^\s*\d+(?:\.\d+)*[.\s、:：]*", "", text).strip().casefold()
    candidates = {
        expected_heading.strip().casefold(),
        "references",
        "参考文献",
    }
    return bool(normalized) and normalized in candidates


def complete_live_document(
    path: Path,
    style: str,
    bibliography_heading: str = "参考文献",
    *,
    bibliography_placeholder: str | None = None,
    locale: str = "zh-CN",
    heading_style: str = "Heading1",
    bibliography_style: str = "Bibliography",
) -> None:
    """BBT creates DOCX citation fields; add bibliography field and Word Zotero preferences."""
    if bibliography_placeholder is None:
        bibliography_placeholder = (
            "Run Zotero Refresh in Word to populate the bibliography."
            if locale.lower().startswith("en")
            else "请在 Word 中执行 Zotero Refresh，生成参考文献表。"
        )
    with zipfile.ZipFile(path) as z:
        raw = z.read("word/document.xml")
        register_namespaces(raw)
        root = ET.fromstring(raw)
        properties = (
            ET.fromstring(z.read("docProps/custom.xml"))
            if "docProps/custom.xml" in z.namelist()
            else []
        )
        has_preferences = any(p.get("name", "").startswith("ZOTERO_PREF_") for p in properties)
    records = field_records(root)
    bibliography_count = sum(r["kind"] == "bibliography" for r in records)
    if bibliography_count > 1:
        raise ValueError("Multiple Zotero bibliography fields.")
    if not bibliography_count:
        body = root.find(W + "body")
        index = next((i for i, child in enumerate(body) if child.tag == W + "sectPr"), len(body))

        # Reuse trailing heading if author already placed "# 参考文献" or "# References" at the end
        reuse_heading = False
        for prev in reversed(list(body)[:index]):
            if prev.tag != W + "p":
                if prev.tag == W + "tbl":
                    break
                continue
            prev_text = paragraph_text(prev).strip()
            if not prev_text:
                continue
            prev_style = _paragraph_style_id(prev)
            if (prev_style.startswith("Heading") or prev_style == heading_style) and _matches_bibliography_heading(
                prev_text, bibliography_heading
            ):
                reuse_heading = True
            break

        if not reuse_heading:
            heading = ET.Element(W + "p")
            properties_node = ET.SubElement(heading, W + "pPr")
            ET.SubElement(properties_node, W + "pStyle", {W + "val": heading_style})
            heading.append(text_run(bibliography_heading))
            body.insert(index, heading)
            index += 1

        paragraph = ET.Element(W + "p")
        properties_node = ET.SubElement(paragraph, W + "pPr")
        ET.SubElement(properties_node, W + "pStyle", {W + "val": bibliography_style})
        code = 'ADDIN ZOTERO_BIBL {"uncited":[],"omitted":[],"custom":[]} CSL_BIBLIOGRAPHY'
        paragraph.extend(field_runs(code, bibliography_placeholder, None))
        body.insert(index, paragraph)
        rewrite_package(
            path,
            {"word/document.xml": serialize_word_xml(root)},
        )
    if not has_preferences:
        data = ET.Element("data", {"data-version": "3", "zotero-version": "10.0"})
        ET.SubElement(data, "session", id=uuid.uuid4().hex[:12])
        style_id = (
            style
            if style.startswith(("http://", "https://"))
            else "http://www.zotero.org/styles/" + style
        )
        ET.SubElement(
            data,
            "style",
            id=style_id,
            locale=locale,
            hasBibliography="1",
            bibliographyStyleHasBeenSet="0",
        )
        preferences = ET.SubElement(data, "prefs")
        ET.SubElement(preferences, "pref", name="fieldType", value="Field")
        ET.SubElement(preferences, "pref", name="automaticJournalAbbreviations", value="true")
        prop = ET.Element(
            CP + "property",
            name="ZOTERO_PREF_1",
            fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}",
            pid="2",
        )
        ET.SubElement(prop, VT + "lpwstr").text = ET.tostring(data, encoding="unicode")
        restore_fields(path, {"fields": [], "custom_properties": [ET.tostring(prop, encoding="unicode")]})


def archive_docx(source: Path, target: Path, uri_keys: dict[str, str] | None = None, force: bool = False) -> dict:
    if target.exists() and not force:
        raise ValueError("Archive output exists; choose a new path or pass --force.")
    pandoc = find_pandoc()
    if not pandoc:
        raise ValueError("pandoc was not found on PATH.")
    with zipfile.ZipFile(source) as z:
        raw = z.read("word/document.xml")
        register_namespaces(raw)
        root = ET.fromstring(raw)
        records = field_records(root)
        if not records:
            raise ValueError("No active Zotero fields to archive.")
        custom: list[str] = []
        if "docProps/custom.xml" in z.namelist():
            props = ET.fromstring(z.read("docProps/custom.xml"))
            custom = [
                ET.tostring(p, encoding="unicode")
                for p in props
                if p.get("name", "").startswith("ZOTERO_PREF_")
            ]
    archive = {"schema": "zotero-md-bridge/v1", "custom_properties": custom, "fields": []}
    for index, record in enumerate(records, 1):
        identifier = f"c{index:04d}"
        if record["kind"] == "citation":
            code = record["field_code"]
            payload, _ = json.JSONDecoder().raw_decode(code[code.index("{"):])
            keys = []
            for item in payload["citationItems"]:
                uris = item.get("uris", [])
                key = next(
                    ((uri_keys or {}).get(uri.rstrip("/")) for uri in uris if (uri_keys or {}).get(uri.rstrip("/"))),
                    None,
                )
                key = key or item.get("itemData", {}).get("citation-key")
                key = key or (
                    "zotero_" + uris[0].rstrip("/").split("/")[-1]
                    if uris
                    else "zotero_" + str(item["id"])
                )
                keys.append(key)
            display = "[" + "; ".join("@" + k for k in keys) + "]"
        else:
            display = "参考文献由 Zotero 管理"
        anchor = f'[{display}]{{.zotero-citation zotero-id="{identifier}"}}'
        archive["fields"].append(
            {
                "id": identifier,
                "kind": record["kind"],
                "markdown": anchor,
                "field_code": record["field_code"],
                "cached_text": record["cached_text"],
            }
        )
        record["id"] = identifier
    # Highest offset first so multiple fields in one paragraph stay in position.
    for record in reversed(records):
        paragraph = record["paragraph"]
        for child in list(paragraph)[record["start"]: record["end"] + 1]:
            paragraph.remove(child)
        paragraph.insert(record["start"], text_run("ZOTEROBRIDGE" + record["id"] + "END"))
    with tempfile.TemporaryDirectory(prefix="zotero-md-archive-") as temporary:
        temporary_docx = Path(temporary) / "source.docx"
        temporary_docx.write_bytes(source.read_bytes())
        rewrite_package(
            temporary_docx,
            {"word/document.xml": serialize_word_xml(root)},
        )
        result = subprocess.run(
            [pandoc, str(temporary_docx), "--from=docx", "--to=markdown", "--wrap=none"],
            capture_output=True,
            text=True,
            check=True,
        )
    markdown = result.stdout
    for record in archive["fields"]:
        token = "ZOTEROBRIDGE" + record["id"] + "END"
        if markdown.count(token) != 1:
            raise ValueError("Pandoc did not preserve a unique citation position.")
        markdown = markdown.replace(token, record["markdown"])
    encoded = json.dumps(archive, ensure_ascii=False, indent=2).replace("-->", "\\u002d\\u002d>")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        markdown.rstrip() + "\n\n<!-- zotero-bridge:v1\n" + encoded + "\n-->\n",
        encoding="utf-8",
    )
    return archive


def prepare_markdown(markdown: str) -> tuple[str, dict]:
    match = ARCHIVE_RE.search(markdown)
    if not match:
        raise ValueError("No self-contained zotero-bridge:v1 archive found.")
    archive = json.loads(match[1])
    if archive.get("schema") != "zotero-md-bridge/v1" or not archive.get("fields"):
        raise ValueError("Unknown or empty Zotero Markdown archive.")
    body = markdown[: match.start()]
    seen: set[str] = set()
    citation_ids: set[str] = set()
    for record in archive["fields"]:
        identifier = record["id"]
        if not re.fullmatch(r"c\d{4,}", identifier) or identifier in seen:
            raise ValueError("Invalid/duplicate citation anchor ID.")
        seen.add(identifier)
        if validate_code(record["field_code"]) != record["kind"]:
            raise ValueError("Field kind differs from its archived instruction.")
        if record["kind"] == "citation":
            payload, _ = json.JSONDecoder().raw_decode(
                record["field_code"][record["field_code"].index("{"):]
            )
            citation_id = payload["citationID"]
            if citation_id in citation_ids:
                raise ValueError("Duplicate Zotero citationID; repeated citations need independent IDs.")
            citation_ids.add(citation_id)
        if body.count(record["markdown"]) != 1:
            raise ValueError(f"Citation anchor {identifier} is missing, duplicated or changed.")
        body = body.replace(record["markdown"], "ZOTEROBRIDGE" + identifier + "END")
    if "zotero-id=" in body:
        raise ValueError("An unregistered citation anchor remains.")
    return body, archive


def restore_fields(docx: Path, archive: dict) -> None:
    with zipfile.ZipFile(docx) as z:
        raw = z.read("word/document.xml")
        register_namespaces(raw)
        root = ET.fromstring(raw)
        existing_custom = z.read("docProps/custom.xml") if "docProps/custom.xml" in z.namelist() else None
        types_raw, rels_raw = z.read("[Content_Types].xml"), z.read("_rels/.rels")
    for record in archive["fields"]:
        validate_code(record["field_code"])
        token = "ZOTEROBRIDGE" + record["id"] + "END"
        hits = [
            (parent, run)
            for parent in root.iter()
            for run in parent
            if run.tag == W + "r" and any(token in (t.text or "") for t in run.findall(W + "t"))
        ]
        if len(hits) != 1:
            raise ValueError(f"Expected one Word placeholder for {record['id']}, got {len(hits)}.")
        parent, run = hits[0]
        nodes = run.findall(W + "t")
        if len(nodes) != 1 or any(c.tag not in {W + "rPr", W + "t"} for c in run):
            raise ValueError("Citation placeholder is split across unsupported Word runs.")
        before, after = (nodes[0].text or "").split(token, 1)
        additions = [text_run(before)] if before else []
        additions += field_runs(record["field_code"].strip(), record["cached_text"], run.find(W + "rPr"))
        additions += [text_run(after)] if after else []
        index = list(parent).index(run)
        parent.remove(run)
        for offset, node in enumerate(additions):
            parent.insert(index + offset, node)
    updates = {"word/document.xml": serialize_word_xml(root)}
    if archive["custom_properties"]:
        properties = ET.fromstring(existing_custom) if existing_custom else ET.Element(CP + "Properties")
        for old in list(properties):
            if old.get("name", "").startswith("ZOTERO_PREF_"):
                properties.remove(old)
        for serialized in archive["custom_properties"]:
            prop = ET.fromstring(serialized)
            if prop.tag != CP + "property" or not prop.get("name", "").startswith("ZOTERO_PREF_"):
                raise ValueError("Only Zotero document preferences may be restored.")
            properties.append(prop)
        for idx, prop in enumerate(properties, start=2):
            prop.set("pid", str(idx))
        updates["docProps/custom.xml"] = serialize_opc_xml(properties, CP_NS, {"vt": VT_NS})
        types, rels = ET.fromstring(types_raw), ET.fromstring(rels_raw)
        if not any(p.get("PartName") == "/docProps/custom.xml" for p in types):
            ET.SubElement(
                types,
                CT + "Override",
                PartName="/docProps/custom.xml",
                ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml",
            )
        relation_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"
        if not any(r.get("Type") == relation_type for r in rels):
            used = {r.get("Id") for r in rels}
            n = 1
            while f"rId{n}" in used:
                n += 1
            ET.SubElement(
                rels,
                REL + "Relationship",
                Id=f"rId{n}",
                Type=relation_type,
                Target="docProps/custom.xml",
            )
        updates.update(
            {
                "[Content_Types].xml": serialize_opc_xml(types, CT_NS),
                "_rels/.rels": serialize_opc_xml(rels, REL_NS),
            }
        )
    rewrite_package(docx, updates)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mapping", type=Path, help="Reference audit JSON used to recover readable citekeys")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if args.inspect:
        result = inspect_docx(args.source)
        result.pop("field_codes")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if not args.output:
        parser.error("--output is required for Markdown export")
    uri_keys: dict[str, str] = {}
    if args.mapping:
        for record in json.loads(args.mapping.read_text(encoding="utf-8"))["references"]:
            if record.get("status") == "matched" and record.get("citekey") and record.get("uri"):
                uri = record["uri"].replace("https://www.zotero.org/", "http://zotero.org/")
                uri_keys[uri] = record["citekey"]
    result = archive_docx(args.source, args.output, uri_keys, force=args.force)
    print(
        json.dumps(
            {
                "fields": len(result["fields"]),
                "custom_properties": len(result["custom_properties"]),
                "output": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
