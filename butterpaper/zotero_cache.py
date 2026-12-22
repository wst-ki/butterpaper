"""Render visible caches for live Zotero fields with citeproc.js; Pandoc converts HTML to runs."""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

from butterpaper.docx_xml import (
    W,
    field_runs,
    find_node,
    register_namespaces,
    rewrite_package,
    serialize_word_xml,
)
from butterpaper.zotero_bridge import field_records

PACKAGE_ROOT = Path(__file__).resolve().parent
RENDER_SCRIPT = PACKAGE_ROOT / "js" / "render_zotero_csl.js"
DEFAULT_MAC_OMNI_JA = Path("/Applications/Zotero.app/Contents/Resources/app/omni.ja")


def validate_item_identity(cluster: list[dict], payload: dict, expected_items: dict) -> None:
    def normalize(uri: str) -> str:
        return (
            uri.replace("https://www.zotero.org/", "http://zotero.org/")
            .replace("https://zotero.org/", "http://zotero.org/")
            .replace("http://www.zotero.org/", "http://zotero.org/")
            .rstrip("/")
        )

    actual = payload["citationItems"]
    if len(cluster) != len(actual):
        raise ValueError("Audited metadata and live citation item count differ.")
    for cite, live in zip(cluster, actual):
        expected = expected_items[cite["citationId"]]
        uri = expected.get("custom", {}).get("zotero_uri")
        if not uri or normalize(uri) not in {normalize(u) for u in live.get("uris", [])}:
            raise ValueError("Audited Zotero URI differs from the live citation item identity.")
        if live["itemData"].get("title") != expected.get("title"):
            raise ValueError("Audited metadata and live citation title differ.")


def populate_cache(
    docx: Path,
    ast: dict,
    style: Path,
    bibliography: Path,
    pandoc: str,
    reference_docx: Path,
    omni_ja: Path | None = None,
    *,
    locale: str = "zh-CN",
) -> dict:
    ns = "{http://purl.org/net/xbiblio/csl}"
    csl = ET.parse(style).getroot()
    style_id = csl.findtext(ns + "info/" + ns + "id")
    if not style_id or csl.find(ns + "citation") is None:
        raise ValueError("Cache requires an independent CSL style with an ID.")
    with zipfile.ZipFile(docx) as z:
        pre_root = ET.fromstring(z.read("word/document.xml"))
    pre_fields = [f for f in field_records(pre_root) if f["kind"] == "citation"]
    payloads = [
        json.JSONDecoder().raw_decode(f["field_code"][f["field_code"].index("{"):])[0]
        for f in pre_fields
    ]
    citations: list[list[dict]] = []

    def collect(node) -> None:
        if isinstance(node, dict):
            if node.get("t") == "Cite":
                citations.append(node["c"][0])
                return
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(ast["blocks"])
    if len(citations) != len(payloads):
        raise ValueError("Live citation count differs from parsed Markdown.")
    expected_items = {
        item["id"]: item for item in json.loads(bibliography.read_text(encoding="utf-8"))
    }
    for cluster, payload in zip(citations, payloads):
        validate_item_identity(cluster, payload, expected_items)

    bundle = omni_ja or Path(os.environ.get("BUTTERPAPER_ZOTERO_OMNI", str(DEFAULT_MAC_OMNI_JA)))
    if not bundle.is_file():
        raise ValueError(
            f"Visible caches currently require the local macOS Zotero omni.ja bundle (not found: {bundle})."
        )
    node = find_node()
    if not node:
        raise ValueError("Node.js is required for the bundled Zotero citeproc renderer.")

    with tempfile.TemporaryDirectory(prefix="zotero-csl-cache-") as directory:
        engine_path = Path(directory) / "citeproc.js"
        with zipfile.ZipFile(bundle) as z:
            engine_path.write_bytes(z.read("chrome/content/zotero/xpcom/citeproc.js"))
            locales = {
                Path(name).name[8:-4]: z.read(name).decode("utf-8")
                for name in z.namelist()
                if name.startswith("chrome/content/zotero/locale/csl/locales-")
                and name.endswith(".xml")
            }
        result = subprocess.run(
            [node, str(RENDER_SCRIPT), str(engine_path)],
            input=json.dumps(
                {
                    "citations": payloads,
                    "style": style.read_text(encoding="utf-8"),
                    "locales": locales,
                    "locale": locale,
                }
            ),
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise ValueError("Zotero citeproc rendering failed: " + result.stderr[-2000:])
        rendered = json.loads(result.stdout)
        # One paragraph per bibliography entry; retain inline emphasis and Unicode.
        html_entries = [
            re.sub(
                r"</?div[^>]*>",
                "",
                re.sub(r'</div>\s*<div class="csl-right-inline">', " ", entry),
            ).strip()
            for entry in rendered["bibliography"]
        ]
        html = "".join("<p>" + entry + "</p>" for entry in rendered["citations"] + html_entries)
        donor = Path(directory) / "cache.docx"
        subprocess.run(
            [
                pandoc,
                "--from=html",
                "--to=docx",
                "--reference-doc=" + str(reference_docx),
                "--output=" + str(donor),
            ],
            input=html,
            text=True,
            check=True,
        )
        with zipfile.ZipFile(donor) as z:
            donor_root = ET.fromstring(z.read("word/document.xml"))

    paragraphs = donor_root.find(W + "body").findall(W + "p")
    if len(paragraphs) != len(citations) + len(html_entries):
        raise ValueError("HTML bibliography/citation paragraph count differs from Zotero rendering.")
    # Transplanted runs must not carry relationships to the temporary donor package.
    relationship_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    if any(
        key.startswith(relationship_ns)
        for p in paragraphs
        for element in p.iter()
        for key in element.attrib
    ):
        raise ValueError("Citation cache contains linked content requiring unsupported donor relationships.")

    with zipfile.ZipFile(docx) as z:
        raw = z.read("word/document.xml")
        register_namespaces(raw)
        root = ET.fromstring(raw)
        custom = ET.fromstring(z.read("docProps/custom.xml"))
    fields = field_records(root)
    live = [f for f in fields if f["kind"] == "citation"]
    bibliography_fields = [f for f in fields if f["kind"] == "bibliography"]
    if len(live) != len(citations) or len(bibliography_fields) != 1:
        raise ValueError("Live field count does not match the CSL render.")

    cache_texts: list[str] = []
    # Work backwards so offsets stay valid for multiple clusters in a paragraph.
    for index in range(len(live) - 1, -1, -1):
        field, donor_p = live[index], paragraphs[index]
        code = field["field_code"]
        payload = json.JSONDecoder().raw_decode(code[code.index("{"):])[0]
        visible = "".join(t.text or "" for t in donor_p.iter(W + "t"))
        html_cite = rendered["citations"][index]
        properties = payload.setdefault("properties", {})
        properties["formattedCitation"] = html_cite
        properties["plainCitation"] = visible
        properties.pop("dontUpdate", None)
        new_code = " ADDIN ZOTERO_ITEM CSL_CITATION " + json.dumps(payload, ensure_ascii=False) + " "
        runs = field_runs(new_code, "", None)
        result_runs = [copy.deepcopy(child) for child in donor_p if child.tag != W + "pPr"]
        additions = runs[:3] + result_runs + runs[-1:]
        paragraph = field["paragraph"]
        for child in list(paragraph)[field["start"]: field["end"] + 1]:
            paragraph.remove(child)
        for offset, child in enumerate(additions):
            paragraph.insert(field["start"] + offset, child)
        cache_texts.insert(0, visible)

    bib = bibliography_fields[0]
    body = root.find(W + "body")
    old_p = bib["paragraph"]
    location = list(body).index(old_p)
    bib_paragraphs = [copy.deepcopy(p) for p in paragraphs[len(citations):]]
    boundary = field_runs(bib["field_code"], "", None)
    for offset, run in enumerate(boundary[:3]):
        bib_paragraphs[0].insert(
            1 + offset if bib_paragraphs[0].find(W + "pPr") is not None else offset,
            run,
        )
    bib_paragraphs[-1].append(boundary[-1])
    for p in bib_paragraphs:
        props = p.find(W + "pPr")
        if props is None:
            props = ET.Element(W + "pPr")
            p.insert(0, props)
        pstyle = props.find(W + "pStyle")
        if pstyle is None:
            pstyle = ET.SubElement(props, W + "pStyle")
        pstyle.set(W + "val", "Bibliography")
    body.remove(old_p)
    for offset, p in enumerate(bib_paragraphs):
        body.insert(location + offset, p)

    preference_nodes = [next(iter(p)) for p in custom if p.get("name", "").startswith("ZOTERO_PREF_")]
    preference_string = "".join(n.text or "" for n in preference_nodes)
    prefs = ET.fromstring(preference_string)
    if prefs.find("style").get("id") != style_id:
        raise ValueError("Cached CSL style ID differs from the live Word document style.")

    rewrite_package(
        docx,
        {"word/document.xml": serialize_word_xml(root)},
    )
    return {
        "citation_groups": len(live),
        "bibliography_entries": len(bib_paragraphs),
        "citation_texts": cache_texts,
        "engine_version": rendered["engine_version"],
    }
