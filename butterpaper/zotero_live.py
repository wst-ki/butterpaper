#!/usr/bin/env python3
"""Native Word live Zotero citation field generator backed by `bib/zotero-items.csl.json`.

Generates genuine `ADDIN ZOTERO_ITEM CSL_CITATION` Word XML fields directly from Pandoc's
JSON AST without requiring Better BibTeX `zotero.lua` or JSON-RPC at build time.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

CSL_CITATION_SCHEMA = (
    "https://github.com/citation-style-language/schema/raw/master/csl-citation.json"
)
_CJK_RE = re.compile(r"[\u3400-\u9fff]")

_LOCATOR_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("page", re.compile(r"^\s*,?\s*(?:pp?\.?)\s*([0-9]+(?:\s*[-–—−]\s*[0-9]+)?(?:\s*,\s*[0-9]+(?:\s*[-–—−]\s*[0-9]+)?)*)\s*(.*)$", re.I)),
    ("page", re.compile(r"^\s*[,，]?\s*第\s*([0-9]+(?:\s*[-–—−]\s*[0-9]+)?)\s*页\s*(.*)$")),
    ("chapter", re.compile(r"^\s*,?\s*(?:ch(?:ap)?\.?|chapter)\s*([0-9]+(?:\s*[-–—−]\s*[0-9]+)?)\s*(.*)$", re.I)),
    ("section", re.compile(r"^\s*,?\s*(?:sec(?:t)?\.?|section|§)\s*([0-9]+(?:\.[0-9]+)*(?:\s*[-–—−]\s*[0-9]+(?:\.[0-9]+)*)?)\s*(.*)$", re.I)),
    ("figure", re.compile(r"^\s*,?\s*(?:fig(?:ure)?\.?)\s*([0-9]+(?:\.[0-9]+)*)\s*(.*)$", re.I)),
    ("volume", re.compile(r"^\s*,?\s*(?:vol\.?|volume)\s*([0-9]+)\s*(.*)$", re.I)),
    ("number", re.compile(r"^\s*,?\s*(?:no\.?|number)\s*([0-9]+)\s*(.*)$", re.I)),
    ("paragraph", re.compile(r"^\s*,?\s*(?:para\.?|paragraph|¶)\s*([0-9]+)\s*(.*)$", re.I)),
]


def normalize_zotero_uri(uri: str) -> str:
    """Canonicalize Zotero item URI scheme/host to `http://zotero.org/...`."""
    return (
        str(uri)
        .strip()
        .replace("https://www.zotero.org/", "http://zotero.org/")
        .replace("https://zotero.org/", "http://zotero.org/")
        .replace("http://www.zotero.org/", "http://zotero.org/")
        .rstrip("/")
    )


def _inlines_to_plain(inlines: list | None) -> str:
    if not isinstance(inlines, list):
        return ""
    parts: list[str] = []
    for node in inlines:
        if not isinstance(node, dict):
            continue
        ntype = node.get("t")
        content = node.get("c")
        if ntype == "Str" and isinstance(content, str):
            parts.append(content)
        elif ntype == "Space":
            parts.append(" ")
        elif ntype == "SoftBreak" or ntype == "LineBreak":
            parts.append(" ")
        elif ntype == "Code" and isinstance(content, list) and len(content) >= 2:
            parts.append(str(content[1]))
        elif ntype in {"Emph", "Strong", "Underline", "Strikeout", "Superscript", "Subscript", "SmallCaps"}:
            parts.append(_inlines_to_plain(content))
        elif ntype == "Quoted" and isinstance(content, list) and len(content) >= 2:
            q = '"' if content[0].get("t") == "DoubleQuote" else "'"
            parts.append(q + _inlines_to_plain(content[1]) + q)
        elif ntype == "Span" and isinstance(content, list) and len(content) >= 2:
            parts.append(_inlines_to_plain(content[1]))
        elif ntype == "Cite" and isinstance(content, list) and len(content) >= 2:
            parts.append(_inlines_to_plain(content[1]))
    return "".join(parts)


def parse_csl_locator(suffix_text: str) -> tuple[str, str, str]:
    """Parse common CSL locator prefixes from a Pandoc citation suffix."""
    text = (suffix_text or "").replace("\u00a0", " ")
    if not text.strip():
        return "", "", ""
    for label, pattern in _LOCATOR_PATTERNS:
        match = pattern.match(text)
        if match:
            locator = re.sub(r"\s*[-–—−]\s*", "-", match.group(1).strip())
            rest = match.group(2)
            return label, locator, rest
    return "", "", text


def _single_author_display(person: dict) -> str:
    if person.get("literal"):
        return str(person["literal"]).strip()
    family = str(person.get("family") or "").strip()
    given = str(person.get("given") or "").strip()
    if _CJK_RE.search(family + given):
        return (family + given).strip()
    return family or given


def format_narrative_authors(item_data: dict) -> str:
    """Format author names for narrative `AuthorInText` (`@citekey`) citations."""
    authors = [p for p in (item_data.get("author") or []) if isinstance(p, dict)]
    if not authors:
        authors = [p for p in (item_data.get("editor") or []) if isinstance(p, dict)]
    if not authors:
        return ""
    names = [n for n in (_single_author_display(p) for p in authors) if n]
    if not names:
        return ""
    is_cjk = any(_CJK_RE.search(n) for n in names)
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]}和{names[1]}" if is_cjk else f"{names[0]} & {names[1]}"
    return f"{names[0]}等" if is_cjk else f"{names[0]} et al."


def load_zotero_items_index(csl_json_path: Path) -> dict[str, dict]:
    """Load `bib/zotero-items.csl.json` keyed by `id` (citekey), validating Zotero URIs."""
    resolved = csl_json_path.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"Zotero CSL-JSON store does not exist: {resolved}")
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Expected a JSON array in {resolved}")
    index: dict[str, dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            raise ValueError(f"Entry in {resolved} is missing required 'id' field.")
        custom = item.get("custom")
        uri = custom.get("zotero_uri") if isinstance(custom, dict) else None
        if not uri:
            raise ValueError(
                f"Entry {item_id!r} in {resolved} is missing required 'custom.zotero_uri'. "
                "Run `bp bib sync` to refresh from Zotero Local API."
            )
        index[item_id] = item
    return index


def _clean_item_data(csl_item: dict) -> dict:
    return {k: copy.deepcopy(v) for k, v in csl_item.items() if k != "custom"}


def _build_field_openxml(payload: dict, placeholder_text: str, author_prefix: str = "") -> str:
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    instr = f" ADDIN ZOTERO_ITEM CSL_CITATION {payload_json} "
    parts: list[str] = []
    if author_prefix:
        parts.append(
            f'<w:r><w:t xml:space="preserve">{xml_escape(author_prefix)}</w:t></w:r>'
        )
    parts.append('<w:r><w:fldChar w:fldCharType="begin"/></w:r>')
    parts.append(f'<w:r><w:instrText xml:space="preserve">{xml_escape(instr)}</w:instrText></w:r>')
    parts.append('<w:r><w:fldChar w:fldCharType="separate"/></w:r>')
    parts.append(
        f'<w:r><w:rPr><w:noProof/></w:rPr><w:t xml:space="preserve">{xml_escape(placeholder_text)}</w:t></w:r>'
    )
    parts.append('<w:r><w:fldChar w:fldCharType="end"/></w:r>')
    return "".join(parts)


def inject_live_zotero_fields(
    pandoc_ast: dict,
    items_by_key: dict[str, dict],
    *,
    bib_keys: set[str] | None = None,
    unsorted: bool = False,
) -> tuple[dict, dict[str, object]]:
    """Return a deep-copied Pandoc AST with `Cite` nodes replaced by live Zotero OOXML fields."""
    ast_copy = copy.deepcopy(pandoc_ast)
    missing_keys: list[str] = []
    missing_seen: set[str] = set()
    used_keys: list[str] = []
    used_seen: set[str] = set()
    field_counter = 0

    def _visit_cite(node: dict) -> dict:
        nonlocal field_counter
        citations_list = node["c"][0]
        fallback_inlines = node["c"][1]
        fallback_text = _inlines_to_plain(fallback_inlines).strip()

        local_missing = False
        citation_items: list[dict] = []
        author_prefix = ""

        for pos, cite in enumerate(citations_list):
            ck = str(cite.get("citationId") or "").strip()
            csl_item = items_by_key.get(ck)
            if csl_item is None:
                local_missing = True
                if ck not in missing_seen:
                    missing_seen.add(ck)
                    missing_keys.append(ck)
                continue
            if ck not in used_seen:
                used_seen.add(ck)
                used_keys.append(ck)

            uri = normalize_zotero_uri(str(csl_item["custom"]["zotero_uri"]))
            item_data = _clean_item_data(csl_item)
            entry: dict = {
                "id": ck,
                "uris": [uri],
                "itemData": item_data,
            }

            mode = (cite.get("citationMode") or {}).get("t")
            if mode == "SuppressAuthor":
                entry["suppress-author"] = True
            elif mode == "AuthorInText":
                narrative = format_narrative_authors(item_data)
                if pos == 0 and len(citations_list) == 1 and narrative:
                    author_prefix = narrative + " "
                    entry["suppress-author"] = True

            prefix_text = _inlines_to_plain(cite.get("citationPrefix")).replace("\u00a0", " ")
            if prefix_text:
                if not prefix_text[-1].isspace() and prefix_text[-1] not in {"(", "[", "{", "-", "–", "—", "“", "‘", "（", "【"}:
                    prefix_text += " "
                entry["prefix"] = prefix_text

            suffix_raw = _inlines_to_plain(cite.get("citationSuffix"))
            label, locator, suffix = parse_csl_locator(suffix_raw)
            if label and locator:
                entry["label"] = label
                entry["locator"] = locator
            if suffix:
                entry["suffix"] = suffix

            citation_items.append(entry)

        if local_missing:
            return node

        field_counter += 1
        placeholder = f"<Do Zotero Refresh: {fallback_text}>" if fallback_text else "<Do Zotero Refresh>"
        payload = {
            "citationID": f"bp{field_counter:06d}",
            "properties": {
                "unsorted": unsorted,
                "formattedCitation": fallback_text,
                "noteIndex": 0,
            },
            "citationItems": citation_items,
            "schema": CSL_CITATION_SCHEMA,
        }
        openxml = _build_field_openxml(payload, placeholder, author_prefix=author_prefix)
        return {"t": "RawInline", "c": ["openxml", openxml]}

    def _walk(obj):
        if isinstance(obj, dict):
            if obj.get("t") == "Cite" and isinstance(obj.get("c"), list) and len(obj["c"]) == 2:
                return _visit_cite(obj)
            return {k: _walk(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_walk(item) for item in obj]
        return obj

    transformed = _walk(ast_copy)
    if missing_keys:
        raise ValueError(
            "Missing Zotero metadata for cited key(s): "
            + ", ".join(missing_keys)
            + ". Run `bp bib sync` to update references.bib and bib/zotero-items.csl.json from Zotero."
        )

    missing_in_bib = sorted(k for k in used_keys if bib_keys is not None and k not in bib_keys)
    report: dict[str, object] = {
        "citation_fields": field_counter,
        "unique_citekeys": len(used_keys),
        "missing_in_bib": missing_in_bib,
    }
    return transformed, report
