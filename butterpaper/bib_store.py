#!/usr/bin/env python3
"""Unified in-project bibliography & Zotero metadata store for Butterpaper.

Standard layout inside a manuscript folder:
  <manuscript>/
    references.bib             # Clean, deduplicated standard BibTeX built from Zotero
    bib/
      zotero-items.csl.json    # Normalized CSL-JSON (id=citekey, custom.zotero_uri, custom.zotero_key)
      manifest.json            # Portable provenance/dedup lockfile (schema="butterpaper-bib/v1")
      overrides.json           # Optional user overrides (never overwritten by sync)
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from butterpaper.bib_dedup import (
    _pick_recommended_master,
    extract_dois,
    extract_year,
    extract_zotero_citekey,
    find_library_duplicates,
)
from butterpaper.bibtex import load_bibtex_entries
from butterpaper.chapters import assemble_chapters, split_frontmatter
from butterpaper.frontmatter import load_butterpaper_config
from butterpaper.zotero_audit import (
    CITE_BRACKET,
    CITEKEY_RE,
    PROTECTED_MD,
    _normalize_csl,
    canonical_zotero_uri,
    extract_markdown_citekeys,
    normalize_doi,
)

DEFAULT_BIB_FILENAME = "references.bib"
DEFAULT_BIB_DIRNAME = "bib"
CSL_JSON_FILENAME = "zotero-items.csl.json"
MANIFEST_FILENAME = "manifest.json"
OVERRIDES_FILENAME = "overrides.json"
MANIFEST_SCHEMA = "butterpaper-bib/v1"

_PLUGIN_NOTE_BLOCK_RE = re.compile(
    r"\[Journal\s+Scout\].*?\[/Journal\s+Scout\]", re.I | re.S
)
_PREPRINT_DOI_RE = re.compile(
    r"(?:10\.48550/arxiv\.|10\.1101/|10\.2139/ssrn\.|10\.21203/rs\.|10\.64898/)",
    re.I,
)
_BIBTEX_ESCAPE_RE = re.compile(r"(?<!\\)([%&#_])")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")

_ZOTERO_TO_CSL_TYPE = {
    "journalArticle": "article-journal",
    "conferencePaper": "paper-conference",
    "book": "book",
    "bookSection": "chapter",
    "thesis": "thesis",
    "report": "report",
    "magazineArticle": "article-magazine",
    "newspaperArticle": "article-newspaper",
    "webpage": "webpage",
    "preprint": "article",
    "dataset": "dataset",
    "manuscript": "manuscript",
    "document": "document",
    "patent": "patent",
    "computerProgram": "software",
}

_CSL_TO_ZOTERO_TYPE = {
    "article-journal": "journalArticle",
    "paper-conference": "conferencePaper",
    "book": "book",
    "chapter": "bookSection",
    "thesis": "thesis",
    "report": "report",
    "article-magazine": "magazineArticle",
    "article-newspaper": "newspaperArticle",
    "webpage": "webpage",
    "dataset": "dataset",
    "manuscript": "manuscript",
    "document": "document",
    "patent": "patent",
    "software": "computerProgram",
}

_FIELD_OVERRIDE_TO_CSL = {
    "journal": "container-title",
    "booktitle": "container-title",
    "container-title": "container-title",
    "title": "title",
    "pages": "page",
    "page": "page",
    "volume": "volume",
    "number": "issue",
    "issue": "issue",
    "doi": "DOI",
    "DOI": "DOI",
    "url": "URL",
    "URL": "URL",
    "publisher": "publisher",
    "address": "publisher-place",
    "isbn": "ISBN",
    "issn": "ISSN",
}

_BIB_STOPWORDS = {
    "a", "an", "the", "of", "in", "on", "for", "and", "or", "to", "from",
    "with", "by", "at", "as", "into", "over", "using", "based", "towards",
    "toward", "through", "via",
}


def strip_plugin_notes(text: str) -> str:
    """Remove noisy plugin metadata blocks (e.g. Journal Scout) while keeping scholarly notes."""
    if not text:
        return ""
    cleaned = _PLUGIN_NOTE_BLOCK_RE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _parse_csl_date(raw_date: str) -> dict | None:
    text = (raw_date or "").strip()
    if not text:
        return None
    m_ymd = re.search(r"\b((?:18|19|20)\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", text)
    if m_ymd:
        return {"date-parts": [[int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))]]}
    m_ym = re.search(r"\b((?:18|19|20)\d{2})[-/.](\d{1,2})\b", text)
    if m_ym:
        return {"date-parts": [[int(m_ym.group(1)), int(m_ym.group(2))]]}
    year = extract_year(text)
    if year:
        return {"date-parts": [[int(year)]]}
    return {"literal": text}


def _csl_creators(creators: list[dict], wanted_type: str) -> list[dict]:
    out: list[dict] = []
    for c in creators:
        if not isinstance(c, dict):
            continue
        if c.get("creatorType") != wanted_type:
            continue
        if c.get("name"):
            out.append({"literal": str(c["name"]).strip()})
        elif c.get("lastName") or c.get("firstName"):
            entry: dict[str, str] = {}
            if c.get("lastName"):
                entry["family"] = str(c["lastName"]).strip()
            if c.get("firstName"):
                entry["given"] = str(c["firstName"]).strip()
            out.append(entry)
    return out


def _year_from_csl(csl_item: dict) -> str:
    issued = csl_item.get("issued")
    if isinstance(issued, dict):
        parts = issued.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            return extract_year(str(parts[0][0]))
        if issued.get("literal"):
            return extract_year(str(issued["literal"]))
    return ""


def _synthesize_csl_from_data(data: dict) -> dict:
    item_type = str(data.get("itemType") or "journalArticle")
    csl: dict = {"type": _ZOTERO_TO_CSL_TYPE.get(item_type, "article")}
    if data.get("title"):
        csl["title"] = str(data["title"]).strip()
    creators = data.get("creators") if isinstance(data.get("creators"), list) else []
    authors = _csl_creators(creators, "author")
    if authors:
        csl["author"] = authors
    editors = _csl_creators(creators, "editor")
    if editors:
        csl["editor"] = editors
    issued = _parse_csl_date(str(data.get("date") or ""))
    if issued:
        csl["issued"] = issued
    container = (
        data.get("publicationTitle")
        or data.get("proceedingsTitle")
        or data.get("conferenceName")
        or data.get("bookTitle")
        or ""
    )
    if container:
        csl["container-title"] = str(container).strip()
    for zkey, ckey in (
        ("volume", "volume"),
        ("issue", "issue"),
        ("pages", "page"),
        ("DOI", "DOI"),
        ("url", "URL"),
        ("publisher", "publisher"),
        ("place", "publisher-place"),
        ("ISBN", "ISBN"),
        ("ISSN", "ISSN"),
        ("language", "language"),
        ("abstractNote", "abstract"),
        ("extra", "note"),
    ):
        val = str(data.get(zkey) or "").strip()
        if val:
            csl[ckey] = val
    return csl


def zotero_item_to_csl(
    item: dict,
    citekey: str,
    *,
    field_overrides: dict[str, str] | None = None,
) -> dict:
    """Build a normalized CSL-JSON record with `id=citekey` and `custom.zotero_uri`."""
    raw_csl = _normalize_csl(item.get("csljson"))
    data = item.get("data") or {}
    if isinstance(raw_csl, dict) and raw_csl:
        csl = json.loads(json.dumps(raw_csl))
    else:
        csl = _synthesize_csl_from_data(data)

    csl["id"] = citekey
    csl["citation-key"] = citekey

    if "note" in csl and isinstance(csl["note"], str):
        cleaned_note = strip_plugin_notes(csl["note"])
        if cleaned_note:
            csl["note"] = cleaned_note
        else:
            csl.pop("note", None)

    if field_overrides:
        for fk, fv in field_overrides.items():
            if fk == "year":
                year_str = extract_year(str(fv))
                if year_str:
                    csl["issued"] = {"date-parts": [[int(year_str)]]}
            elif fk in _FIELD_OVERRIDE_TO_CSL:
                csl[_FIELD_OVERRIDE_TO_CSL[fk]] = str(fv).strip()

    lib = item.get("library") or {}
    z_uri = canonical_zotero_uri(item)
    z_key = str(item.get("key") or "").strip()
    existing_custom = csl.get("custom") if isinstance(csl.get("custom"), dict) else {}
    custom = {
        **existing_custom,
        "zotero_key": z_key,
        "library_type": str(lib.get("type") or "user"),
        "library_id": lib.get("id"),
    }
    if z_uri:
        custom["zotero_uri"] = z_uri
    csl["custom"] = custom
    return csl


def csl_item_to_synthetic_zotero_item(csl_item: dict) -> dict:
    """Reconstruct a minimal Zotero-API-shaped dict from cached `zotero-items.csl.json`."""
    custom = csl_item.get("custom") if isinstance(csl_item.get("custom"), dict) else {}
    csl_type = str(csl_item.get("type") or "article-journal")
    z_type = _CSL_TO_ZOTERO_TYPE.get(csl_type, "journalArticle")
    creators: list[dict] = []
    for role, zrole in (("author", "author"), ("editor", "editor")):
        for person in csl_item.get(role) or []:
            if not isinstance(person, dict):
                continue
            if person.get("literal"):
                creators.append({"creatorType": zrole, "name": str(person["literal"])})
            else:
                creators.append(
                    {
                        "creatorType": zrole,
                        "lastName": str(person.get("family") or ""),
                        "firstName": str(person.get("given") or ""),
                    }
                )
    z_key = str(custom.get("zotero_key") or csl_item.get("id") or "")
    z_uri = str(custom.get("zotero_uri") or "")
    data: dict = {
        "itemType": z_type,
        "citationKey": str(csl_item.get("citation-key") or csl_item.get("id") or ""),
        "title": str(csl_item.get("title") or ""),
        "creators": creators,
        "date": _year_from_csl(csl_item),
        "publicationTitle": str(csl_item.get("container-title") or ""),
        "volume": str(csl_item.get("volume") or ""),
        "issue": str(csl_item.get("issue") or ""),
        "pages": str(csl_item.get("page") or ""),
        "DOI": str(csl_item.get("DOI") or ""),
        "url": str(csl_item.get("URL") or ""),
        "publisher": str(csl_item.get("publisher") or ""),
        "place": str(csl_item.get("publisher-place") or ""),
        "ISBN": str(csl_item.get("ISBN") or ""),
        "ISSN": str(csl_item.get("ISSN") or ""),
        "language": str(csl_item.get("language") or ""),
        "abstractNote": str(csl_item.get("abstract") or ""),
    }
    return {
        "key": z_key,
        "library": {
            "type": str(custom.get("library_type") or "user"),
            "id": custom.get("library_id"),
        },
        "links": {"alternate": {"href": z_uri}} if z_uri else {},
        "data": data,
        "csljson": {k: v for k, v in csl_item.items() if k != "custom"},
    }


def escape_bibtex_text(text: str) -> str:
    """Escape unescaped `%`, `&`, `#`, `_` characters for clean standard BibTeX."""
    return _BIBTEX_ESCAPE_RE.sub(r"\\\1", text)


def _normalize_pages(pages: str) -> str:
    text = (pages or "").strip()
    if not text:
        return ""
    return re.sub(r"(\d)\s*[-–—−]\s*(\d)", r"\1--\2", text)


def protect_title_terms(title: str, terms: list[str] | None) -> str:
    """Wrap standalone occurrences of domain terms in `{...}` without double-wrapping."""
    if not title or not terms:
        return title
    cleaned_terms = sorted(
        {t.strip() for t in terms if isinstance(t, str) and t.strip()},
        key=len,
        reverse=True,
    )
    if not cleaned_terms:
        return title
    pattern = re.compile(
        r"(?<![A-Za-z0-9])("
        + "|".join(re.escape(t) for t in cleaned_terms)
        + r")(?![A-Za-z0-9])"
    )
    # Split into brace-depth-0 plain segments vs already braced segments
    out: list[str] = []
    depth = 0
    buf: list[str] = []
    for ch in title:
        if ch == "{":
            if depth == 0 and buf:
                out.append(pattern.sub(r"{\1}", "".join(buf)))
                buf = []
            depth += 1
            out.append(ch)
        elif ch == "}":
            depth = max(0, depth - 1)
            out.append(ch)
        elif depth == 0:
            buf.append(ch)
        else:
            out.append(ch)
    if buf:
        out.append(pattern.sub(r"{\1}", "".join(buf)))
    return "".join(out)


def _format_bibtex_persons(creators: list[dict], wanted_type: str) -> str:
    names: list[str] = []
    for c in creators:
        if not isinstance(c, dict) or c.get("creatorType") != wanted_type:
            continue
        if c.get("name"):
            raw_name = str(c["name"]).strip()
            names.append("{" + escape_bibtex_text(raw_name) + "}")
        elif c.get("lastName") or c.get("firstName"):
            last = str(c.get("lastName") or "").strip()
            first = str(c.get("firstName") or "").strip()
            if last and first:
                names.append(escape_bibtex_text(f"{last}, {first}"))
            else:
                names.append(escape_bibtex_text(last or first))
    return " and ".join(names)


def _bibtex_type_for_zotero(data: dict) -> str:
    ztype = str(data.get("itemType") or "journalArticle")
    if ztype in {"journalArticle", "magazineArticle", "newspaperArticle"}:
        return "article"
    if ztype == "conferencePaper":
        return "inproceedings"
    if ztype == "book":
        return "book"
    if ztype == "bookSection":
        return "incollection"
    if ztype == "thesis":
        tt = str(data.get("thesisType") or "").lower()
        return "mastersthesis" if ("master" in tt or "硕士" in tt) else "phdthesis"
    if ztype == "report":
        return "techreport"
    return "misc"


def format_zotero_bibtex_entry(
    item: dict,
    citekey: str,
    *,
    protect_terms: list[str] | None = None,
    field_overrides: dict[str, str] | None = None,
    include_abstract: bool = False,
) -> str:
    """Render one clean standard BibTeX entry from a Zotero item (no internal/plugin fields)."""
    data = item.get("data") or {}
    csl = _normalize_csl(item.get("csljson"))
    csl = csl if isinstance(csl, dict) else {}

    ov = field_overrides or {}
    bib_type = _bibtex_type_for_zotero(data)

    raw_title = str(ov.get("title") or data.get("title") or csl.get("title") or "").strip()
    title_text = protect_title_terms(escape_bibtex_text(raw_title), protect_terms)

    creators = data.get("creators") if isinstance(data.get("creators"), list) else []
    author_str = _format_bibtex_persons(creators, "author")
    editor_str = _format_bibtex_persons(creators, "editor")
    if not author_str and isinstance(csl.get("author"), list):
        tmp_creators = [
            {"creatorType": "author", "name": p["literal"]}
            if p.get("literal")
            else {"creatorType": "author", "lastName": p.get("family", ""), "firstName": p.get("given", "")}
            for p in csl["author"]
            if isinstance(p, dict)
        ]
        author_str = _format_bibtex_persons(tmp_creators, "author")

    year = extract_year(str(ov.get("year") or data.get("date") or _year_from_csl(csl) or ""))
    venue = str(
        ov.get("journal")
        or ov.get("booktitle")
        or ov.get("container-title")
        or data.get("publicationTitle")
        or data.get("proceedingsTitle")
        or data.get("conferenceName")
        or data.get("bookTitle")
        or csl.get("container-title")
        or ""
    ).strip()
    volume = str(ov.get("volume") or data.get("volume") or csl.get("volume") or "").strip()
    number = str(ov.get("number") or ov.get("issue") or data.get("issue") or csl.get("issue") or "").strip()
    pages = _normalize_pages(str(ov.get("pages") or ov.get("page") or data.get("pages") or csl.get("page") or ""))
    publisher = str(ov.get("publisher") or data.get("publisher") or csl.get("publisher") or "").strip()
    address = str(ov.get("address") or data.get("place") or csl.get("publisher-place") or "").strip()
    institution = str(data.get("institution") or data.get("university") or "").strip()
    doi_raw = str(ov.get("doi") or ov.get("DOI") or data.get("DOI") or csl.get("DOI") or "").strip()
    doi_norm = normalize_doi(doi_raw) if doi_raw else ""
    url_raw = str(ov.get("url") or ov.get("URL") or data.get("url") or csl.get("URL") or "").strip()
    if not url_raw and doi_norm:
        url_raw = f"https://doi.org/{doi_norm}"
    isbn = str(ov.get("isbn") or data.get("ISBN") or csl.get("ISBN") or "").strip()
    issn = str(ov.get("issn") or data.get("ISSN") or csl.get("ISSN") or "").strip()
    language = str(data.get("language") or csl.get("language") or "").strip()
    abstract = str(data.get("abstractNote") or csl.get("abstract") or "").strip()

    fields: list[tuple[str, str]] = []
    if title_text:
        fields.append(("title", title_text))
    if author_str:
        fields.append(("author", author_str))
    if editor_str:
        fields.append(("editor", editor_str))
    if bib_type in {"inproceedings", "incollection"} and venue:
        fields.append(("booktitle", escape_bibtex_text(venue)))
    elif bib_type == "article" and venue:
        fields.append(("journal", escape_bibtex_text(venue)))
    if publisher:
        fields.append(("publisher", escape_bibtex_text(publisher)))
    if bib_type in {"mastersthesis", "phdthesis"} and (institution or publisher):
        fields.append(("school", escape_bibtex_text(institution or publisher)))
    elif bib_type == "techreport" and (institution or publisher):
        fields.append(("institution", escape_bibtex_text(institution or publisher)))
    if address:
        fields.append(("address", escape_bibtex_text(address)))
    if year:
        fields.append(("year", year))
    if volume:
        fields.append(("volume", escape_bibtex_text(volume)))
    if number:
        fields.append(("number", escape_bibtex_text(number)))
    if pages:
        fields.append(("pages", pages))
    if doi_norm:
        fields.append(("doi", doi_norm))
    if url_raw:
        fields.append(("url", url_raw))
    if isbn:
        fields.append(("isbn", isbn))
    if issn:
        fields.append(("issn", issn))
    if language:
        fields.append(("language", escape_bibtex_text(language)))
    if include_abstract and abstract:
        fields.append(("abstract", escape_bibtex_text(re.sub(r"\s+", " ", abstract))))

    lines = [f"@{bib_type}{{{citekey},"]
    for name, val in fields:
        lines.append(f"  {name} = {{{val}}},")
    lines.append("}")
    return "\n".join(lines)


def lint_zotero_entry(item: dict, citekey: str, csl_item: dict) -> list[str]:
    """Return quality warnings for one synced bibliographic item."""
    warnings: list[str] = []
    data = item.get("data") or {}
    item_type = str(data.get("itemType") or "").strip()
    year = _year_from_csl(csl_item) or extract_year(str(data.get("date") or ""))
    if not year:
        warnings.append("missing_year")
    if not (csl_item.get("author") or csl_item.get("editor")):
        warnings.append("missing_author")
    venue = str(csl_item.get("container-title") or data.get("publicationTitle") or "").strip()
    if item_type == "journalArticle" and not venue:
        warnings.append("missing_journal")
    doi = normalize_doi(str(csl_item.get("DOI") or data.get("DOI") or ""))
    url = str(csl_item.get("URL") or data.get("url") or "")
    if item_type == "preprint" or (doi and _PREPRINT_DOI_RE.search(doi)) or "arxiv.org/" in url.lower():
        warnings.append("preprint_entry")
    if venue.lower() == "international journal of geographical information systems":
        if (year and int(year) >= 1997) or doi.startswith("10.1080/13658816."):
            warnings.append("legacy_ijgis_name")
    custom = csl_item.get("custom") or {}
    if not custom.get("zotero_uri"):
        warnings.append("missing_zotero_uri")
    return warnings


def _fallback_citekey(item: dict) -> str:
    data = item.get("data") or {}
    z_key = str(item.get("key") or "item").strip().lower()
    creators = data.get("creators") if isinstance(data.get("creators"), list) else []
    author_token = ""
    if creators:
        first = creators[0]
        raw = str(first.get("lastName") or first.get("name") or "")
        if raw and not _CJK_RE.search(raw):
            ascii_raw = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
            author_token = re.sub(r"[^A-Za-z0-9]", "", ascii_raw)
    year = extract_year(str(data.get("date") or ""))
    title = str(data.get("title") or "")
    tword = ""
    if title and not _CJK_RE.search(title):
        ascii_t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
        for tok in re.findall(r"[A-Za-z0-9]+", ascii_t):
            low = tok.lower()
            if len(low) > 3 and low not in _BIB_STOPWORDS:
                tword = low
                break
    if author_token and year:
        return f"{author_token}{year}_{tword}" if tword else f"{author_token}{year}"
    return f"zotero_{re.sub(r'[^a-z0-9]', '', z_key) or 'item'}"


def load_overrides(overrides_path: Path) -> dict:
    if not overrides_path.is_file():
        return {"protect_terms": [], "citekey_aliases": {}, "field_overrides": {}}
    raw = json.loads(overrides_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Overrides file must be a JSON object: {overrides_path}")
    return {
        "protect_terms": [str(t) for t in (raw.get("protect_terms") or []) if str(t).strip()],
        "citekey_aliases": {
            str(k): str(v) for k, v in (raw.get("citekey_aliases") or {}).items() if k and v
        },
        "field_overrides": {
            str(k): {str(fk): str(fv) for fk, fv in v.items()}
            for k, v in (raw.get("field_overrides") or {}).items()
            if isinstance(v, dict)
        },
    }


def load_manifest(manifest_path: Path) -> dict | None:
    if not manifest_path.is_file():
        return None
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else None


def _relative_or_name(path: Path, base_dir: Path) -> str:
    try:
        return path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return path.name


def _select_group_master(
    group_items: list[dict],
    *,
    preferred_zotero_keys: set[str],
    preferred_citekeys: set[str],
) -> dict:
    preferred = [
        it
        for it in group_items
        if str(it.get("key") or "") in preferred_zotero_keys
        or extract_zotero_citekey(it.get("data", {})) in preferred_citekeys
    ]
    pool = preferred if preferred else group_items
    return _pick_recommended_master(pool)


def sync_bib_from_items(
    items: list[dict],
    *,
    base_dir: Path,
    bib_path: Path,
    bib_dir: Path,
    collections: list[dict] | None = None,
    collection_paths_by_key: dict[str, str] | None = None,
    cited_keys: list[str] | None = None,
    include_abstract: bool = False,
    dry_run: bool = False,
) -> dict[str, object]:
    """Deduplicate Zotero items and write `references.bib`, `bib/zotero-items.csl.json`, and `bib/manifest.json`."""
    overrides_path = bib_dir / OVERRIDES_FILENAME
    manifest_path = bib_dir / MANIFEST_FILENAME
    csl_json_path = bib_dir / CSL_JSON_FILENAME

    overrides = load_overrides(overrides_path)
    prev_manifest = load_manifest(manifest_path) or {}
    prev_entries = prev_manifest.get("entries") if isinstance(prev_manifest.get("entries"), dict) else {}
    prev_by_zkey: dict[str, str] = {
        str(meta.get("zotero_key")): str(ck)
        for ck, meta in prev_entries.items()
        if isinstance(meta, dict) and meta.get("zotero_key")
    }

    aliases = overrides["citekey_aliases"]
    normalized_cited: list[str] | None = None
    preferred_citekeys: set[str] = set()
    if cited_keys is not None:
        normalized_cited = []
        seen_c: set[str] = set()
        for raw_ck in cited_keys:
            resolved_ck = aliases.get(raw_ck, raw_ck)
            preferred_citekeys.add(raw_ck)
            preferred_citekeys.add(resolved_ck)
            if resolved_ck not in seen_c:
                seen_c.add(resolved_ck)
                normalized_cited.append(resolved_ck)

    regular_items = [
        it
        for it in items
        if not it.get("data", {}).get("deleted")
        and it.get("data", {}).get("itemType") not in {"attachment", "note", "annotation"}
    ]
    by_zkey = {str(it.get("key") or ""): it for it in regular_items if it.get("key")}

    # Detect semantic duplicates already in Zotero and collapse each group to one canonical master
    dup_audit = find_library_duplicates(
        regular_items,
        collection_paths_by_key=collection_paths_by_key,
        limit=max(1, len(regular_items)),
    )
    dropped_zkeys: set[str] = set()
    collapsed_groups: list[dict[str, object]] = []
    preferred_zkeys = set(prev_by_zkey.keys())

    for grp in dup_audit["groups"]:  # type: ignore[index]
        grp_zkeys = [str(x["zotero_key"]) for x in grp["items"]]
        grp_objs = [by_zkey[k] for k in grp_zkeys if k in by_zkey]
        if len(grp_objs) < 2:
            continue
        master = _select_group_master(
            grp_objs,
            preferred_zotero_keys=preferred_zkeys,
            preferred_citekeys=preferred_citekeys,
        )
        master_key = str(master["key"])
        losers = [str(it["key"]) for it in grp_objs if str(it["key"]) != master_key]
        dropped_zkeys.update(losers)
        collapsed_groups.append(
            {
                "group_id": grp["group_id"],
                "reason": grp["reason"],
                "master_zotero_key": master_key,
                "collapsed_zotero_keys": sorted(losers),
            }
        )

    canonical_items = [
        it for it in regular_items if str(it.get("key") or "") not in dropped_zkeys
    ]
    canonical_items.sort(key=lambda it: str(it.get("key") or ""))

    # Assign unique deterministic citekeys (Zotero/BBT citationKey first)
    used_citekeys: dict[str, str] = {}
    citekey_collisions: list[dict[str, str]] = []
    assigned: list[tuple[str, dict]] = []
    for it in canonical_items:
        zkey = str(it.get("key") or "")
        data = it.get("data") or {}
        base_ck = extract_zotero_citekey(data) or prev_by_zkey.get(zkey) or _fallback_citekey(it)
        ck = base_ck
        if ck in used_citekeys:
            suffix = re.sub(r"[^a-z0-9]", "", zkey.lower())[:4] or "dup"
            ck = f"{base_ck}_{suffix}"
            idx = 2
            while ck in used_citekeys:
                ck = f"{base_ck}_{suffix}_{idx}"
                idx += 1
            citekey_collisions.append(
                {"base_citekey": base_ck, "assigned_citekey": ck, "zotero_key": zkey}
            )
        used_citekeys[ck] = zkey
        assigned.append((ck, it))

    # Optional --cited-only filter
    missing_cited_keys: list[str] = []
    if normalized_cited is not None:
        wanted = set(normalized_cited)
        by_ck = {ck: it for ck, it in assigned}
        by_z = {str(it.get("key") or ""): (ck, it) for ck, it in assigned}
        filtered: list[tuple[str, dict]] = []
        seen_sel: set[str] = set()
        for target_ck in normalized_cited:
            if target_ck in by_ck and target_ck not in seen_sel:
                seen_sel.add(target_ck)
                filtered.append((target_ck, by_ck[target_ck]))
            elif target_ck in by_z and by_z[target_ck][0] not in seen_sel:
                real_ck, real_it = by_z[target_ck]
                seen_sel.add(real_ck)
                filtered.append((real_ck, real_it))
            elif target_ck not in seen_sel:
                missing_cited_keys.append(target_ck)
        # Preserve any item explicitly matched via alias
        assigned = [(ck, it) for ck, it in filtered if ck in wanted or str(it.get("key") or "") in wanted]

    assigned.sort(key=lambda pair: pair[0].lower())

    bib_entries: list[str] = []
    csl_items: list[dict] = []
    manifest_entries: dict[str, dict[str, object]] = {}
    lint_warnings: dict[str, list[str]] = {}

    for ck, it in assigned:
        zkey = str(it.get("key") or "")
        field_ov = (
            overrides["field_overrides"].get(ck)
            or overrides["field_overrides"].get(zkey)
            or {}
        )
        csl_item = zotero_item_to_csl(it, ck, field_overrides=field_ov)
        bib_entry = format_zotero_bibtex_entry(
            it,
            ck,
            protect_terms=overrides["protect_terms"],
            field_overrides=field_ov,
            include_abstract=include_abstract,
        )
        warnings = lint_zotero_entry(it, ck, csl_item)
        if warnings:
            lint_warnings[ck] = warnings
        bib_entries.append(bib_entry)
        csl_items.append(csl_item)
        custom = csl_item.get("custom") or {}
        manifest_entries[ck] = {
            "zotero_key": zkey,
            "zotero_uri": str(custom.get("zotero_uri") or ""),
            "doi": normalize_doi(str(csl_item.get("DOI") or "")),
            "year": _year_from_csl(csl_item),
            "title": str(csl_item.get("title") or ""),
            "warnings": warnings,
        }

    col_names = [str(c.get("path")) for c in (collections or []) if c.get("path")]
    manifest: dict[str, object] = {
        "schema": MANIFEST_SCHEMA,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bibliography": _relative_or_name(bib_path, base_dir),
        "csl_json": _relative_or_name(csl_json_path, base_dir),
        "collections": col_names,
        "summary": {
            "input_items": len(regular_items),
            "entries": len(assigned),
            "duplicates_collapsed": len(dropped_zkeys),
            "duplicate_groups": len(collapsed_groups),
            "citekey_collisions": len(citekey_collisions),
            "missing_cited_keys": len(missing_cited_keys),
            "entries_with_warnings": len(lint_warnings),
        },
        "duplicate_groups_collapsed": collapsed_groups,
        "citekey_collisions": citekey_collisions,
        "missing_cited_keys": missing_cited_keys,
        "entries": manifest_entries,
    }

    if not dry_run:
        bib_path.parent.mkdir(parents=True, exist_ok=True)
        bib_dir.mkdir(parents=True, exist_ok=True)
        header = (
            "% Managed by Butterpaper (`bp bib sync`) from Zotero Local API\n"
            f"% Entries: {len(bib_entries)} (duplicates collapsed: {len(dropped_zkeys)})\n\n"
        )
        body = "\n\n".join(bib_entries)
        bib_path.write_text(header + (body + "\n" if body else ""), encoding="utf-8")
        csl_json_path.write_text(
            json.dumps(csl_items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    return {
        "dry_run": dry_run,
        "bibliography": _relative_or_name(bib_path, base_dir),
        "csl_json": _relative_or_name(csl_json_path, base_dir),
        "manifest": _relative_or_name(manifest_path, base_dir),
        "summary": manifest["summary"],
        "duplicate_groups_collapsed": collapsed_groups,
        "citekey_collisions": citekey_collisions,
        "missing_cited_keys": missing_cited_keys,
        "warnings": lint_warnings,
    }


def collect_manuscript_citekeys(
    source_path: Path,
    *,
    include_matrix: bool = False,
) -> tuple[list[str], list[tuple[Path, str]]]:
    """Extract unique `[@citekey]` keys in appearance order from single or multi-chapter Markdown."""
    source = source_path.expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Markdown source does not exist: {source}")
    raw_source = source.read_text(encoding="utf-8")
    fm = load_butterpaper_config(raw_source, source.parent)
    chapters = fm.get("chapters")
    sources: list[tuple[Path, str]] = []
    if isinstance(chapters, list) and chapters:
        _, master_body = split_frontmatter(raw_source)
        _, records = assemble_chapters(source, raw_source, chapters)
        if master_body.strip():
            sources.append((source, master_body))
        for rec in records:
            rec_path = Path(str(rec["path"]))
            sources.append((rec_path, str(rec["body"])))
    else:
        _, body = split_frontmatter(raw_source)
        sources.append((source, body))

    ordered: list[str] = []
    seen: set[str] = set()
    for _, text in sources:
        for ck in extract_markdown_citekeys(text):
            if ck not in seen:
                seen.add(ck)
                ordered.append(ck)

    if include_matrix:
        from butterpaper.literature_matrix import parse_literature_matrix

        matrix_path = (
            fm["literature_matrix"]
            if isinstance(fm.get("literature_matrix"), Path)
            else (source.parent / "00-文献规划表.md").resolve()
        )
        if matrix_path.is_file():
            parsed = parse_literature_matrix(matrix_path.read_text(encoding="utf-8"))
            for entry in parsed["entries"]:  # type: ignore[index]
                ck = str(entry["citekey"])
                if ck not in seen:
                    seen.add(ck)
                    ordered.append(ck)

    return ordered, sources


def subset_bib_for_manuscript(
    source_path: Path,
    *,
    output_bib: Path,
    bib_paths: list[Path] | None = None,
    csl_in: Path | None = None,
    csl_out: Path | None = None,
    include_matrix: bool = False,
) -> dict[str, object]:
    """Extract a clean submission `.bib` (and optional `.csl.json`) strictly matching cited keys."""
    source = source_path.expanduser().resolve()
    fm = load_butterpaper_config(source.read_text(encoding="utf-8"), source.parent)
    cited_keys, _ = collect_manuscript_citekeys(source, include_matrix=include_matrix)

    if bib_paths:
        resolved_bibs = [p.expanduser().resolve() for p in bib_paths]
    elif isinstance(fm.get("bibliography"), list) and fm["bibliography"]:
        resolved_bibs = [
            p for p in fm["bibliography"] if isinstance(p, Path) and p.suffix.lower() == ".bib"
        ]
    else:
        default_bib = (source.parent / DEFAULT_BIB_FILENAME).resolve()
        resolved_bibs = [default_bib] if default_bib.is_file() else []

    if not resolved_bibs:
        raise ValueError("No source .bib file found; pass --bib <path> or set bp_bibliography.")

    entries = load_bibtex_entries(resolved_bibs)
    by_key: dict[str, dict[str, object]] = {}
    for entry in entries:
        ck = str(entry.get("citekey") or "")
        if ck and ck not in by_key:
            by_key[ck] = entry

    missing = [ck for ck in cited_keys if ck not in by_key]
    if missing:
        raise ValueError(
            "Cited key(s) missing from source .bib: " + ", ".join(missing)
        )

    selected_keys = sorted(cited_keys, key=str.lower)
    out_bib = output_bib.expanduser().resolve()
    out_bib.parent.mkdir(parents=True, exist_ok=True)
    header = f"% Subset extracted by Butterpaper (`bp bib subset`)\n% Entries: {len(selected_keys)}\n\n"
    body = "\n\n".join(str(by_key[ck]["raw"]).strip() for ck in selected_keys)
    out_bib.write_text(header + (body + "\n" if body else ""), encoding="utf-8")

    csl_written = None
    if csl_out is not None:
        bib_dir = (
            fm["bib_dir"]
            if isinstance(fm.get("bib_dir"), Path)
            else (source.parent / DEFAULT_BIB_DIRNAME).resolve()
        )
        effective_csl_in = csl_in.expanduser().resolve() if csl_in else (bib_dir / CSL_JSON_FILENAME)
        if not effective_csl_in.is_file():
            raise ValueError(f"Source CSL-JSON does not exist: {effective_csl_in}")
        raw_csl = json.loads(effective_csl_in.read_text(encoding="utf-8"))
        csl_by_id = {str(it.get("id")): it for it in raw_csl if isinstance(it, dict) and it.get("id")}
        missing_csl = [ck for ck in selected_keys if ck not in csl_by_id]
        if missing_csl:
            raise ValueError(
                "Cited key(s) missing from source CSL-JSON: " + ", ".join(missing_csl)
            )
        subset_csl = [csl_by_id[ck] for ck in selected_keys]
        out_csl = csl_out.expanduser().resolve()
        out_csl.parent.mkdir(parents=True, exist_ok=True)
        out_csl.write_text(
            json.dumps(subset_csl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        csl_written = str(out_csl)

    return {
        "source": source.name,
        "output_bib": str(out_bib),
        "output_csl": csl_written,
        "entries": len(selected_keys),
        "citekeys": selected_keys,
    }


def load_citekey_remap(map_path: Path) -> dict[str, str]:
    """Load `{old_key: new_key}` from a dedup report JSON, overrides.json, or flat JSON dict."""
    resolved = map_path.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"Remap file does not exist: {resolved}")
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Remap JSON must be an object.")
    if isinstance(raw.get("citekey_remaps"), dict):
        data = raw["citekey_remaps"]
    elif isinstance(raw.get("citekey_aliases"), dict):
        data = raw["citekey_aliases"]
    else:
        data = raw
    return {
        str(k): str(v)
        for k, v in data.items()
        if isinstance(k, str) and isinstance(v, str) and k and v and k != v
    }


def _rewrite_citekeys_in_markdown_text(text: str, remap: dict[str, str]) -> tuple[str, int]:
    """Rewrite `@oldKey` -> `@newKey` inside Pandoc citation brackets, skipping code and math."""
    protected = [m.span() for m in PROTECTED_MD.finditer(text)]
    count = 0

    def _replace_bracket(bm: re.Match[str]) -> str:
        nonlocal count
        if any(start <= bm.start() < end for start, end in protected):
            return bm.group(0)
        inner = bm.group(1)

        def _replace_key(km: re.Match[str]) -> str:
            nonlocal count
            raw_key = km.group(1)
            stripped = raw_key.rstrip(".,;:!?")
            suffix = raw_key[len(stripped):]
            if stripped in remap:
                count += 1
                return "@" + remap[stripped] + suffix
            return km.group(0)

        new_inner = CITEKEY_RE.sub(_replace_key, inner)
        return "[" + new_inner + "]"

    return CITE_BRACKET.sub(_replace_bracket, text), count


def _rewrite_citekeys_in_matrix_text(text: str, remap: dict[str, str]) -> tuple[str, int]:
    count = 0
    lines_out: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("|"):
            def _rep(m: re.Match[str]) -> str:
                nonlocal count
                old = m.group(1)
                if old in remap:
                    count += 1
                    return "@" + remap[old]
                return m.group(0)

            line = re.sub(r"@([A-Za-z0-9_][A-Za-z0-9_:.#$%&+?<>~/-]*)", _rep, line)
        lines_out.append(line)
    return "".join(lines_out), count


def rewrite_manuscript_citekeys(
    source_path: Path,
    remap: dict[str, str],
    *,
    include_matrix: bool = True,
    apply: bool = False,
) -> dict[str, object]:
    """Safely rewrite Markdown `[@old]` -> `[@new]` across source, chapters, and optional matrix."""
    source = source_path.expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Markdown source does not exist: {source}")
    raw_source = source.read_text(encoding="utf-8")
    fm = load_butterpaper_config(raw_source, source.parent)

    targets: list[tuple[Path, str]] = []
    chapters = fm.get("chapters")
    if isinstance(chapters, list) and chapters:
        targets.append((source, "markdown"))
        for ch in chapters:
            if isinstance(ch, Path) and ch.is_file():
                targets.append((ch.resolve(), "markdown"))
    else:
        targets.append((source, "markdown"))

    if include_matrix:
        matrix_path = (
            fm["literature_matrix"]
            if isinstance(fm.get("literature_matrix"), Path)
            else (source.parent / "00-文献规划表.md").resolve()
        )
        if matrix_path.is_file() and matrix_path not in {p for p, _ in targets}:
            targets.append((matrix_path, "matrix"))

    changes: list[dict[str, object]] = []
    total_replacements = 0
    for path, kind in targets:
        original = path.read_text(encoding="utf-8")
        if kind == "matrix":
            updated, n = _rewrite_citekeys_in_matrix_text(original, remap)
        else:
            updated, n = _rewrite_citekeys_in_markdown_text(original, remap)
        if n > 0:
            total_replacements += n
            changes.append(
                {
                    "file": _relative_or_name(path, source.parent),
                    "kind": kind,
                    "replacements": n,
                }
            )
            if apply:
                path.write_text(updated, encoding="utf-8")

    return {
        "applied": apply,
        "remap_rules": len(remap),
        "total_replacements": total_replacements,
        "files_changed": changes,
    }
