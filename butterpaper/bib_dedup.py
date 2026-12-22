#!/usr/bin/env python3
"""Pre-import BibTeX deduplication and read-only Zotero duplicate auditing."""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import urllib.error
import urllib.parse
from collections import defaultdict
from pathlib import Path

from butterpaper.bibtex import load_bibtex_entries
from butterpaper.zotero_audit import (
    fetch_library_items,
    normalize_doi,
    normalize_title,
)

_CNKI_SUFFIX_RE = re.compile(r"\s*[-–—]\s*(?:中国知网|CNKI)\s*$", re.I)
_DOI_IN_TEXT_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+", re.I)
_YEAR_RE = re.compile(r"(?<!\d)((?:18|19|20)\d{2})(?!\d)")
_EXTRA_CITEKEY_RE = re.compile(r"(?im)^citation\s*key\s*:\s*(\S+)\s*$")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")

_BOOK_TYPES = {"book", "inbook", "incollection", "collection", "proceedings"}
_TITLE_SIM_THRESHOLD = 0.75
_FUZZY_TITLE_MIN_LEN = 24
_FUZZY_TITLE_THRESHOLD = 0.92


def clean_title_for_match(text: str) -> str:
    """Strip CNKI/author suffixes, apply NFKC + casefold, and retain alphanumeric tokens only."""
    cleaned = _CNKI_SUFFIX_RE.sub("", (text or "").strip())
    return normalize_title(cleaned)


def extract_dois(*texts: str) -> set[str]:
    """Extract normalized DOIs from primary DOI fields as well as url/extra/note text."""
    found: set[str] = set()
    for raw in texts:
        if not raw:
            continue
        decoded = urllib.parse.unquote(str(raw))
        for match in _DOI_IN_TEXT_RE.findall(decoded):
            candidate = normalize_doi(match.rstrip(".,;:)】]\"'"))
            if candidate and candidate.startswith("10.") and "/" in candidate:
                found.add(candidate)
    return found


def extract_isbn(text: str, item_type: str = "") -> str:
    """Return a validated ISBN-10 or ISBN-13 for book-like items, else empty string."""
    if item_type and item_type.lower() not in _BOOK_TYPES:
        return ""
    cleaned = re.sub(r"[\s-]", "", text or "").upper()
    for candidate in re.findall(r"97[89][0-9]{10}|[0-9]{9}[0-9X]", cleaned):
        if len(candidate) == 10:
            total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(candidate))
            if total % 11 == 0:
                return candidate
        else:
            total = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(candidate))
            if total % 10 == 0:
                return candidate
    return ""


def extract_year(text: str) -> str:
    """Return first 4-digit publication year (1800-2099) found in text."""
    match = _YEAR_RE.search(text or "")
    return match.group(1) if match else ""


def _split_bibtex_authors(author_str: str) -> list[str]:
    if not author_str:
        return []
    parts = re.split(r"\s+and\s+", author_str.strip(), flags=re.I)
    return [p.strip() for p in parts if p.strip()]


_NAME_PARTICLE_RE = re.compile(
    r"^(?:(?:van|von|der|den|de|del|della|di|da|du|la|le|el)\s+)+", re.I
)


def _normalize_surname_token(raw_surname: str) -> str:
    stripped = _NAME_PARTICLE_RE.sub("", raw_surname.strip())
    return clean_title_for_match(stripped) or clean_title_for_match(raw_surname)


def _single_author_surname_and_initial(raw_name: str) -> tuple[str, str]:
    name = raw_name.strip()
    if not name:
        return "", ""
    if _CJK_RE.search(name):
        token = clean_title_for_match(name)
        return token, ""
    if "," in name:
        last, first = name.split(",", 1)
        last_n = _normalize_surname_token(last)
        first_n = clean_title_for_match(first)
        return last_n, (first_n[:1] if first_n else "")
    pieces = name.split()
    if len(pieces) == 1:
        return _normalize_surname_token(pieces[0]), ""
    last_n = _normalize_surname_token(pieces[-1])
    first_n = clean_title_for_match(pieces[0])
    return last_n, (first_n[:1] if first_n else "")


def extract_first_author_token(author_or_creators: object) -> str:
    """Return normalized first-author surname (or full CJK name) from BibTeX string or Zotero creators."""
    if isinstance(author_or_creators, str):
        authors = _split_bibtex_authors(author_or_creators)
        if not authors:
            return ""
        surname, _ = _single_author_surname_and_initial(authors[0])
        return surname
    if isinstance(author_or_creators, list):
        creators = [c for c in author_or_creators if isinstance(c, dict) and c.get("creatorType") == "author"]
        if not creators:
            creators = [c for c in author_or_creators if isinstance(c, dict)]
        if not creators:
            return ""
        first = creators[0]
        if first.get("lastName"):
            ln = _normalize_surname_token(str(first["lastName"]))
            if ln:
                return ln
        if first.get("name"):
            surname, _ = _single_author_surname_and_initial(str(first["name"]))
            return surname
    return ""


def extract_author_tokens(creators: list[dict]) -> set[tuple[str, str]]:
    """Return `(normalized_surname_or_name, first_initial)` pairs for Zotero creator lists."""
    tokens: set[tuple[str, str]] = set()
    for creator in creators:
        if not isinstance(creator, dict):
            continue
        if creator.get("name"):
            surname, initial = _single_author_surname_and_initial(str(creator["name"]))
        else:
            last_n = clean_title_for_match(str(creator.get("lastName", "")))
            first_n = clean_title_for_match(str(creator.get("firstName", "")))
            surname, initial = last_n, (first_n[:1] if first_n else "")
        if surname:
            tokens.add((surname, initial))
    return tokens


def extract_zotero_citekey(data: dict) -> str:
    """Read Better BibTeX citekey from `data.citationKey` or `Citation Key:` line in `data.extra`."""
    direct = str(data.get("citationKey") or "").strip()
    if direct:
        return direct
    extra = str(data.get("extra") or "")
    match = _EXTRA_CITEKEY_RE.search(extra)
    return match.group(1).strip() if match else ""


def _title_similarity(norm_a: str, norm_b: str) -> float:
    if not norm_a or not norm_b:
        return 1.0
    return difflib.SequenceMatcher(None, norm_a, norm_b, autojunk=False).ratio()


def _years_compatible(year_a: str, year_b: str) -> bool:
    if not year_a or not year_b:
        return True
    try:
        return abs(int(year_a) - int(year_b)) <= 1
    except ValueError:
        return year_a == year_b


def _entry_richness(entry: dict[str, object]) -> tuple[int, int, int]:
    fields = entry.get("fields") if isinstance(entry.get("fields"), dict) else {}
    non_empty = sum(1 for v in fields.values() if str(v).strip())
    has_doi = 1 if extract_dois(str(entry.get("doi", "")), str(entry.get("url", "")), str(entry.get("extra", "")), str(entry.get("note", ""))) else 0
    return (has_doi, non_empty, -int(entry.get("line", 0)))


def _bibtex_item_type(entry_type: str) -> str:
    et = entry_type.lower()
    if et in {"book", "inbook", "incollection", "collection", "proceedings"}:
        return "book"
    return et


def bibtex_entries_to_library_items(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    """Convert parsed BibTeX entries into Zotero-like item dicts for offline `--against` dedup."""
    items: list[dict[str, object]] = []
    for idx, entry in enumerate(entries):
        citekey = str(entry.get("citekey", ""))
        authors_raw = _split_bibtex_authors(str(entry.get("author", "")))
        creators: list[dict[str, str]] = []
        for raw_name in authors_raw:
            if _CJK_RE.search(raw_name):
                creators.append({"creatorType": "author", "name": raw_name})
            elif "," in raw_name:
                last, first = raw_name.split(",", 1)
                creators.append({"creatorType": "author", "lastName": last.strip(), "firstName": first.strip()})
            else:
                pieces = raw_name.split()
                if len(pieces) >= 2:
                    creators.append({"creatorType": "author", "lastName": pieces[-1], "firstName": " ".join(pieces[:-1])})
                else:
                    creators.append({"creatorType": "author", "name": raw_name})
        items.append(
            {
                "key": f"BIB:{citekey or idx}",
                "data": {
                    "itemType": _bibtex_item_type(str(entry.get("entry_type", ""))),
                    "title": str(entry.get("title", "")),
                    "DOI": str(entry.get("doi", "")),
                    "url": str(entry.get("url", "")),
                    "extra": str(entry.get("extra", "")),
                    "date": str(entry.get("year", "")),
                    "ISBN": str(entry.get("isbn", "")),
                    "ISSN": str(entry.get("issn", "")),
                    "publicationTitle": str(entry.get("journal", "")),
                    "citationKey": citekey,
                    "creators": creators,
                    "collections": [],
                },
            }
        )
    return items


def dedup_batch(
    entries: list[dict[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Collapse duplicate records inside incoming BibTeX files before library matching.

    Returns `(unique_entries, batch_duplicates, batch_conflicts)`.
    """
    if not entries:
        return [], [], []

    kept: list[dict[str, object]] = []
    kept_meta: list[dict[str, object]] = []
    batch_duplicates: list[dict[str, object]] = []
    batch_conflicts: list[dict[str, object]] = []

    by_citekey: dict[str, int] = {}
    by_doi: dict[str, int] = {}
    by_title: dict[str, list[int]] = defaultdict(list)

    for entry in entries:
        ck = str(entry.get("citekey", ""))
        ck_low = ck.lower()
        title_raw = str(entry.get("title", ""))
        norm_title = clean_title_for_match(title_raw)
        dois = extract_dois(
            str(entry.get("doi", "")),
            str(entry.get("url", "")),
            str(entry.get("extra", "")),
            str(entry.get("note", "")),
        )
        year = str(entry.get("year", ""))
        first_author = extract_first_author_token(str(entry.get("author", "")))

        matched_idx: int | None = None
        match_reason = ""
        conflict_reason = ""

        # 1. Exact citekey (case-insensitive)
        if ck_low and ck_low in by_citekey:
            cand_idx = by_citekey[ck_low]
            cand_title = str(kept_meta[cand_idx]["norm_title"])
            if norm_title and cand_title and _title_similarity(norm_title, cand_title) < _TITLE_SIM_THRESHOLD:
                conflict_reason = "batch_citekey_title_conflict"
            else:
                matched_idx = cand_idx
                match_reason = "citekey"

        # 2. Shared DOI
        if matched_idx is None and not conflict_reason:
            for d in sorted(dois):
                if d in by_doi:
                    cand_idx = by_doi[d]
                    cand_title = str(kept_meta[cand_idx]["norm_title"])
                    if norm_title and cand_title and _title_similarity(norm_title, cand_title) < _TITLE_SIM_THRESHOLD:
                        conflict_reason = "batch_doi_title_conflict"
                    else:
                        matched_idx = cand_idx
                        match_reason = "doi"
                    break

        # 3. Exact normalized title with compatible year, author, and DOI
        if matched_idx is None and not conflict_reason and norm_title:
            for cand_idx in by_title.get(norm_title, []):
                meta = kept_meta[cand_idx]
                cand_dois: set[str] = meta["dois"]  # type: ignore[assignment]
                cand_year = str(meta["year"])
                cand_author = str(meta["first_author"])
                if dois and cand_dois and not (dois & cand_dois):
                    conflict_reason = "batch_title_doi_conflict"
                    continue
                if year and cand_year and not _years_compatible(year, cand_year):
                    continue
                if first_author and cand_author and first_author != cand_author:
                    continue
                matched_idx = cand_idx
                conflict_reason = ""
                match_reason = "normalized_title"
                break

        if conflict_reason:
            batch_conflicts.append(
                {
                    "input_citekey": ck,
                    "title": title_raw,
                    "doi": sorted(dois)[0] if dois else "",
                    "year": year,
                    "file": entry.get("file"),
                    "line": entry.get("line"),
                    "reason": conflict_reason,
                    "entry": entry,
                }
            )
            continue

        if matched_idx is not None:
            existing_entry = kept[matched_idx]
            if _entry_richness(entry) > _entry_richness(existing_entry):
                dropped = existing_entry
                kept[matched_idx] = entry
                kept_meta[matched_idx] = {
                    "norm_title": norm_title or kept_meta[matched_idx]["norm_title"],
                    "dois": set(kept_meta[matched_idx]["dois"]) | dois,  # type: ignore[arg-type]
                    "year": year or kept_meta[matched_idx]["year"],
                    "first_author": first_author or kept_meta[matched_idx]["first_author"],
                }
                for d in dois:
                    by_doi.setdefault(d, matched_idx)
                if ck_low:
                    by_citekey.setdefault(ck_low, matched_idx)
                batch_duplicates.append(
                    {
                        "kept_citekey": str(entry.get("citekey", "")),
                        "dropped_citekey": str(dropped.get("citekey", "")),
                        "title": title_raw or str(dropped.get("title", "")),
                        "reason": match_reason,
                        "dropped_file": dropped.get("file"),
                        "dropped_line": dropped.get("line"),
                    }
                )
            else:
                kept_meta[matched_idx]["dois"] = set(kept_meta[matched_idx]["dois"]) | dois  # type: ignore[arg-type]
                for d in dois:
                    by_doi.setdefault(d, matched_idx)
                batch_duplicates.append(
                    {
                        "kept_citekey": str(existing_entry.get("citekey", "")),
                        "dropped_citekey": ck,
                        "title": title_raw or str(existing_entry.get("title", "")),
                        "reason": match_reason,
                        "dropped_file": entry.get("file"),
                        "dropped_line": entry.get("line"),
                    }
                )
            continue

        new_idx = len(kept)
        kept.append(entry)
        kept_meta.append(
            {
                "norm_title": norm_title,
                "dois": set(dois),
                "year": year,
                "first_author": first_author,
            }
        )
        if ck_low:
            by_citekey[ck_low] = new_idx
        for d in dois:
            by_doi[d] = new_idx
        if norm_title:
            by_title[norm_title].append(new_idx)

    return kept, batch_duplicates, batch_conflicts


def _summarize_library_item(item: dict, col_paths: dict[str, str]) -> dict[str, object]:
    data = item.get("data", {})
    col_keys = list(data.get("collections") or [])
    return {
        "zotero_key": item.get("key", ""),
        "citekey": extract_zotero_citekey(data),
        "title": str(data.get("title") or ""),
        "doi": sorted(extract_dois(str(data.get("DOI", "")), str(data.get("url", "")), str(data.get("extra", ""))))[:1] or [""],
        "year": extract_year(str(data.get("date") or "")),
        "collections": [col_paths.get(k, k) for k in col_keys],
        "collection_keys": col_keys,
    }


def dedup_entries_against_library(
    entries: list[dict[str, object]],
    library_items: list[dict],
    *,
    collection_paths_by_key: dict[str, str] | None = None,
    target_collection_key: str | None = None,
) -> dict[str, object]:
    """Classify incoming BibTeX entries into `new`, `existing`, and `review` against library items."""
    col_paths = collection_paths_by_key or {}
    unique_entries, batch_duplicates, batch_conflicts = dedup_batch(entries)

    by_doi: dict[str, list[dict]] = defaultdict(list)
    by_isbn: dict[str, list[dict]] = defaultdict(list)
    by_title: dict[str, list[dict]] = defaultdict(list)
    by_citekey: dict[str, list[dict]] = defaultdict(list)

    for item in library_items:
        data = item.get("data", {})
        if data.get("deleted") or data.get("itemType") in {"attachment", "note", "annotation"}:
            continue
        for d in extract_dois(str(data.get("DOI", "")), str(data.get("url", "")), str(data.get("extra", ""))):
            by_doi[d].append(item)
        isbn = extract_isbn(str(data.get("ISBN", "")), str(data.get("itemType", "")))
        if isbn:
            by_isbn[isbn].append(item)
        norm_t = clean_title_for_match(str(data.get("title", "")))
        if norm_t:
            by_title[norm_t].append(item)
        ck = extract_zotero_citekey(data)
        if ck:
            by_citekey[ck.lower()].append(item)

    new_records: list[dict[str, object]] = []
    new_entries: list[dict[str, object]] = []
    existing_records: list[dict[str, object]] = []
    review_records: list[dict[str, object]] = []
    review_entries: list[dict[str, object]] = []
    citekey_remaps: dict[str, str] = {}

    for conflict in batch_conflicts:
        entry = conflict.pop("entry")
        review_records.append(conflict)
        review_entries.append(entry)

    def _add_review(entry: dict[str, object], reason: str, candidates: list[dict] | None = None, detail: str = "") -> None:
        dois = sorted(
            extract_dois(
                str(entry.get("doi", "")),
                str(entry.get("url", "")),
                str(entry.get("extra", "")),
                str(entry.get("note", "")),
            )
        )
        rec: dict[str, object] = {
            "input_citekey": str(entry.get("citekey", "")),
            "title": str(entry.get("title", "")),
            "doi": dois[0] if dois else "",
            "year": str(entry.get("year", "")),
            "file": entry.get("file"),
            "line": entry.get("line"),
            "reason": reason,
        }
        if detail:
            rec["detail"] = detail
        if candidates:
            rec["candidates"] = [
                {
                    "zotero_key": c.get("key", ""),
                    "citekey": extract_zotero_citekey(c.get("data", {})),
                    "title": str(c.get("data", {}).get("title", "")),
                    "year": extract_year(str(c.get("data", {}).get("date", ""))),
                }
                for c in candidates
            ]
        review_records.append(rec)
        review_entries.append(entry)

    for entry in unique_entries:
        ck = str(entry.get("citekey", ""))
        title_raw = str(entry.get("title", ""))
        norm_t = clean_title_for_match(title_raw)
        dois = extract_dois(
            str(entry.get("doi", "")),
            str(entry.get("url", "")),
            str(entry.get("extra", "")),
            str(entry.get("note", "")),
        )
        isbn = extract_isbn(str(entry.get("isbn", "")), _bibtex_item_type(str(entry.get("entry_type", ""))))
        year = str(entry.get("year", ""))
        first_author = extract_first_author_token(str(entry.get("author", "")))

        doi_hits_map: dict[str, dict] = {}
        for d in dois:
            for item in by_doi.get(d, []):
                doi_hits_map[str(item.get("key", ""))] = item
        isbn_hits_map: dict[str, dict] = {}
        if isbn:
            for item in by_isbn.get(isbn, []):
                isbn_hits_map[str(item.get("key", ""))] = item
        title_hits_map: dict[str, dict] = {
            str(item.get("key", "")): item for item in by_title.get(norm_t, [])
        } if norm_t else {}
        ck_hits_map: dict[str, dict] = {
            str(item.get("key", "")): item for item in by_citekey.get(ck.lower(), [])
        } if ck else {}

        id_hits = {**doi_hits_map, **isbn_hits_map}
        all_primary_hits = {**id_hits, **title_hits_map}

        if len(all_primary_hits) > 1:
            _add_review(entry, "multiple_library_candidates", list(all_primary_hits.values()))
            continue

        matched_item: dict | None = None
        match_method = ""

        if len(doi_hits_map) == 1:
            cand = next(iter(doi_hits_map.values()))
            cand_norm_t = clean_title_for_match(str(cand.get("data", {}).get("title", "")))
            if norm_t and cand_norm_t and _title_similarity(norm_t, cand_norm_t) < _TITLE_SIM_THRESHOLD:
                _add_review(entry, "doi_title_conflict", [cand])
                continue
            matched_item = cand
            match_method = "doi"
        elif len(isbn_hits_map) == 1:
            cand = next(iter(isbn_hits_map.values()))
            cand_norm_t = clean_title_for_match(str(cand.get("data", {}).get("title", "")))
            if norm_t and cand_norm_t and _title_similarity(norm_t, cand_norm_t) < _TITLE_SIM_THRESHOLD:
                _add_review(entry, "isbn_title_conflict", [cand])
                continue
            matched_item = cand
            match_method = "isbn"
        elif len(title_hits_map) == 1:
            cand = next(iter(title_hits_map.values()))
            cdata = cand.get("data", {})
            cand_dois = extract_dois(str(cdata.get("DOI", "")), str(cdata.get("url", "")), str(cdata.get("extra", "")))
            cand_year = extract_year(str(cdata.get("date", "")))
            cand_author = extract_first_author_token(cdata.get("creators", []))
            cand_ck = extract_zotero_citekey(cdata)

            if dois and cand_dois and not (dois & cand_dois):
                _add_review(entry, "doi_conflict", [cand])
                continue
            if year and cand_year and not _years_compatible(year, cand_year):
                _add_review(entry, "year_conflict", [cand])
                continue
            if first_author and cand_author and first_author != cand_author:
                _add_review(entry, "author_conflict", [cand])
                continue

            corroborators: list[str] = []
            if year and cand_year and _years_compatible(year, cand_year):
                corroborators.append("year")
            if first_author and cand_author and first_author == cand_author:
                corroborators.append("author")
            if ck and cand_ck and ck.lower() == cand_ck.lower():
                corroborators.append("citekey")

            if not corroborators:
                _add_review(entry, "title_only_uncorroborated", [cand])
                continue
            matched_item = cand
            match_method = "title+" + "+".join(corroborators)

        if matched_item is not None:
            mdata = matched_item.get("data", {})
            z_ck = extract_zotero_citekey(mdata)
            col_keys = list(mdata.get("collections") or [])
            rec: dict[str, object] = {
                "input_citekey": ck,
                "title": title_raw,
                "doi": sorted(dois)[0] if dois else "",
                "year": year,
                "zotero_key": str(matched_item.get("key", "")),
                "zotero_citekey": z_ck,
                "zotero_title": str(mdata.get("title", "")),
                "collections": [col_paths.get(k, k) for k in col_keys],
                "match_method": match_method,
            }
            if target_collection_key is not None:
                rec["in_target_collection"] = target_collection_key in col_keys
            if z_ck and ck and z_ck != ck:
                citekey_remaps[ck] = z_ck
            existing_records.append(rec)
            continue

        # Citekey collision against a different paper in the library
        if ck_hits_map:
            _add_review(entry, "citekey_collision_different_title", list(ck_hits_map.values()))
            continue

        # Fuzzy near-title guard for long titles
        if len(norm_t) >= _FUZZY_TITLE_MIN_LEN:
            fuzzy_hits: list[dict] = []
            max_len_diff = max(5, int(len(norm_t) * 0.08))
            for other_t, items_list in by_title.items():
                if abs(len(other_t) - len(norm_t)) > max_len_diff:
                    continue
                if other_t[:9] != norm_t[:9] and other_t[-12:] != norm_t[-12:]:
                    continue
                if _title_similarity(other_t, norm_t) >= _FUZZY_TITLE_THRESHOLD:
                    fuzzy_hits.extend(items_list)
            if fuzzy_hits:
                seen_keys: set[str] = set()
                deduped_fuzzy = []
                for it in fuzzy_hits:
                    k = str(it.get("key", ""))
                    if k not in seen_keys:
                        seen_keys.add(k)
                        deduped_fuzzy.append(it)
                _add_review(entry, "fuzzy_title_candidate", deduped_fuzzy[:5])
                continue

        new_records.append(
            {
                "input_citekey": ck,
                "title": title_raw,
                "doi": sorted(dois)[0] if dois else "",
                "year": year,
                "file": entry.get("file"),
                "line": entry.get("line"),
            }
        )
        new_entries.append(entry)

    return {
        "summary": {
            "input_entries": len(entries),
            "batch_duplicates": len(batch_duplicates),
            "unique_candidates": len(unique_entries) + len(batch_conflicts),
            "new": len(new_records),
            "existing": len(existing_records),
            "review": len(review_records),
            "citekey_remaps": len(citekey_remaps),
        },
        "new": new_records,
        "existing": existing_records,
        "review": review_records,
        "batch_duplicates": batch_duplicates,
        "citekey_remaps": citekey_remaps,
        "_new_entries": new_entries,
        "_review_entries": review_entries,
    }


def _master_rank_key(item: dict) -> tuple[int, int, int, int, str]:
    data = item.get("data", {})
    has_ck = 1 if extract_zotero_citekey(data) else 0
    has_doi = 1 if extract_dois(str(data.get("DOI", "")), str(data.get("url", "")), str(data.get("extra", ""))) else 0
    col_count = len(data.get("collections") or [])
    filled = sum(
        1
        for k, v in data.items()
        if k not in {"key", "version", "dateAdded", "dateModified", "collections", "tags", "relations"}
        and bool(v)
    )
    # Invert dateAdded lexically by picking earliest string via negative char codes helper later
    date_added = str(data.get("dateAdded") or "9999-99-99")
    return (has_ck, has_doi, col_count, filled, date_added)


def _pick_recommended_master(group_items: list[dict]) -> dict:
    def _sort_key(item: dict):
        has_ck, has_doi, col_count, filled, date_added = _master_rank_key(item)
        return (-has_ck, -has_doi, -col_count, -filled, date_added, str(item.get("key", "")))

    return min(group_items, key=_sort_key)


def find_library_duplicates(
    library_items: list[dict],
    *,
    collection_paths_by_key: dict[str, str] | None = None,
    limit: int = 50,
) -> dict[str, object]:
    """Read-only duplicate group detection over Zotero regular bibliographic items."""
    col_paths = collection_paths_by_key or {}
    items = {
        str(it["key"]): it
        for it in library_items
        if not it.get("data", {}).get("deleted")
        and it.get("data", {}).get("itemType") not in {"attachment", "note", "annotation"}
    }
    parent = {k: k for k in items}

    def root(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    by_doi: dict[str, list[str]] = defaultdict(list)
    by_isbn: dict[str, list[str]] = defaultdict(list)
    by_title: dict[str, list[str]] = defaultdict(list)
    info: dict[str, tuple[set[str], str, str, set[tuple[str, str]]]] = {}

    for key, item in items.items():
        data = item.get("data", {})
        dois = extract_dois(str(data.get("DOI", "")), str(data.get("url", "")), str(data.get("extra", "")))
        isbn = extract_isbn(str(data.get("ISBN", "")), str(data.get("itemType", "")))
        year = extract_year(str(data.get("date", "")))
        authors = extract_author_tokens(data.get("creators", []) if isinstance(data.get("creators"), list) else [])
        norm_t = clean_title_for_match(str(data.get("title", "")))
        info[key] = (dois, isbn, year, authors)

        for d in dois:
            for other in by_doi[d]:
                parent[root(key)] = root(other)
            by_doi[d].append(key)

        if isbn:
            for other in by_isbn[isbn]:
                parent[root(key)] = root(other)
            by_isbn[isbn].append(key)

        if norm_t:
            for other in by_title[norm_t]:
                o_dois, o_isbn, o_year, o_authors = info[other]
                if dois and o_dois and not (dois & o_dois):
                    continue
                if isbn and o_isbn and isbn != o_isbn:
                    continue
                if year and o_year and not _years_compatible(year, o_year):
                    continue
                if (authors or o_authors) and not (authors & o_authors):
                    continue
                parent[root(key)] = root(other)
            by_title[norm_t].append(key)

    partition: dict[str, list[str]] = defaultdict(list)
    for key in items:
        partition[root(key)].append(key)

    groups_keys = [sorted(ks) for ks in partition.values() if len(ks) > 1]
    groups_keys.sort(key=lambda ks: (-len(ks), ks[0]))

    groups_out: list[dict[str, object]] = []
    for idx, ks in enumerate(groups_keys[:limit], start=1):
        group_items = [items[k] for k in ks]
        master = _pick_recommended_master(group_items)
        # Determine primary match reason
        all_dois = [info[k][0] for k in ks]
        non_empty_dois = [d for d in all_dois if d]
        has_shared_doi = (
            len(set.union(*non_empty_dois)) < sum(len(d) for d in non_empty_dois)
            if len(non_empty_dois) >= 2
            else False
        )
        common_isbn = set(info[k][1] for k in ks if info[k][1])
        if has_shared_doi:
            reason = "doi"
        elif len(common_isbn) == 1 and sum(1 for k in ks if info[k][1]) >= 2:
            reason = "isbn"
        else:
            reason = "normalized_title"

        groups_out.append(
            {
                "group_id": f"dup_{idx}",
                "reason": reason,
                "recommended_master": str(master["key"]),
                "items": [
                    {
                        "zotero_key": str(it["key"]),
                        "citekey": extract_zotero_citekey(it.get("data", {})),
                        "title": str(it.get("data", {}).get("title", "")),
                        "doi": sorted(info[str(it["key"])][0])[0] if info[str(it["key"])][0] else "",
                        "year": info[str(it["key"])][2],
                        "collections": [
                            col_paths.get(ck, ck) for ck in (it.get("data", {}).get("collections") or [])
                        ],
                        "date_added": str(it.get("data", {}).get("dateAdded", "")),
                    }
                    for it in group_items
                ],
            }
        )

    return {
        "read_only": True,
        "total_items": len(items),
        "total_groups": len(groups_keys),
        "returned_groups": len(groups_out),
        "total_duplicate_items": sum(len(ks) - 1 for ks in groups_keys),
        "groups": groups_out,
    }


def _write_bib_file(path: Path, entries: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n\n".join(str(e["raw"]).strip() for e in entries)
    content = (body + "\n") if body else ""
    path.write_text(content, encoding="utf-8")


def _strip_private(report: dict[str, object]) -> dict[str, object]:
    return {k: v for k, v in report.items() if not k.startswith("_")}


def _cmd_dedup(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper bib dedup",
        description="Deduplicate incoming .bib files before Zotero import (read-only against Zotero Local API).",
    )
    parser.add_argument("bib_files", nargs="+", type=Path, help="Incoming .bib file(s)")
    parser.add_argument("--against", type=Path, action="append", default=[], help="Offline baseline .bib file(s)")
    parser.add_argument("--no-zotero", action="store_true", help="Skip Zotero Local API (intra-batch and/or --against only)")
    parser.add_argument("--zotero", action="store_true", help="Explicitly query Zotero Local API even when --against is provided")
    parser.add_argument("--collection", action="append", default=None, help="Optional Zotero collection path to scope matching")
    parser.add_argument("--api-base", default="http://127.0.0.1:23119/api/")
    parser.add_argument("--out-new", type=Path, help="Write clean truly-new entries verbatim to this .bib path")
    parser.add_argument("--out-review", type=Path, help="Write ambiguous/conflicting entries verbatim to this .bib path")
    parser.add_argument("--report", type=Path, help="Write full JSON report to this path")
    parser.add_argument("--strict", action="store_true", help="Exit 1 when any entries require manual review")
    parser.add_argument("--force", action="store_true", help="Overwrite existing output files")
    args = parser.parse_args(argv)

    for out_path in (args.out_new, args.out_review, args.report):
        if out_path is not None and out_path.exists() and not args.force:
            print(f"Output already exists (use --force to replace it): {out_path}", file=sys.stderr)
            return 2

    try:
        incoming = load_bibtex_entries(args.bib_files)
    except (OSError, ValueError) as error:
        print(f"Failed to read incoming BibTeX: {error}", file=sys.stderr)
        return 1

    library_items: list[dict] = []
    col_paths: dict[str, str] = {}
    selected_cols: list[dict] = []
    target_col_key: str | None = None

    if args.against:
        try:
            baseline_entries = load_bibtex_entries(args.against)
            library_items.extend(bibtex_entries_to_library_items(baseline_entries))
        except (OSError, ValueError) as error:
            print(f"Failed to read baseline BibTeX: {error}", file=sys.stderr)
            return 1

    use_zotero = (not args.no_zotero) and (args.zotero or not args.against)
    if use_zotero:
        try:
            z_items, selected_cols, col_paths = fetch_library_items(
                args.api_base,
                collection_paths=args.collection,
                include_csl=False,
            )
            library_items.extend(z_items)
            if args.collection and len(selected_cols) == 1:
                target_col_key = selected_cols[0].get("key")
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
            print(
                f"Could not reach Zotero Local API at {args.api_base}: {error}. "
                "Start Zotero with Local API enabled, or pass --no-zotero / --against <existing.bib>.",
                file=sys.stderr,
            )
            return 1

    result = dedup_entries_against_library(
        incoming,
        library_items,
        collection_paths_by_key=col_paths,
        target_collection_key=target_col_key,
    )
    new_entries: list[dict[str, object]] = result["_new_entries"]  # type: ignore[assignment]
    review_entries: list[dict[str, object]] = result["_review_entries"]  # type: ignore[assignment]
    public_report = {
        "read_only": True,
        "zotero_queried": use_zotero,
        "collections": selected_cols,
        "baseline_files": [str(p.expanduser().resolve()) for p in args.against],
        **_strip_private(result),
    }

    if args.out_new is not None:
        _write_bib_file(args.out_new, new_entries)
    if args.out_review is not None:
        _write_bib_file(args.out_review, review_entries)
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(public_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(public_report, ensure_ascii=False, indent=2))
    if args.strict and public_report["summary"]["review"] > 0:  # type: ignore[index]
        return 1
    return 0


def _cmd_duplicates(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper bib duplicates",
        description="Read-only duplicate group audit across Zotero personal library (or scoped collections).",
    )
    parser.add_argument("--collection", action="append", default=None, help="Optional Zotero collection path(s)")
    parser.add_argument("--api-base", default="http://127.0.0.1:23119/api/")
    parser.add_argument("--limit", type=int, default=50, help="Maximum duplicate groups to return (default: 50)")
    parser.add_argument("--report", type=Path, help="Optional JSON report output path")
    parser.add_argument("--force", action="store_true", help="Overwrite existing report file")
    args = parser.parse_args(argv)

    if args.report is not None and args.report.exists() and not args.force:
        print(f"Output already exists (use --force to replace it): {args.report}", file=sys.stderr)
        return 2
    if args.limit < 1:
        print("--limit must be a positive integer.", file=sys.stderr)
        return 2

    try:
        items, selected_cols, col_paths = fetch_library_items(
            args.api_base,
            collection_paths=args.collection,
            include_csl=False,
        )
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
        print(
            f"Could not reach Zotero Local API at {args.api_base}: {error}. "
            "Ensure Zotero is running with Local API enabled.",
            file=sys.stderr,
        )
        return 1

    report = {
        "api_base": args.api_base,
        "collections": selected_cols,
        **find_library_duplicates(items, collection_paths_by_key=col_paths, limit=args.limit),
    }
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_sync(argv: list[str]) -> int:
    from butterpaper.bib_store import (
        CSL_JSON_FILENAME,
        DEFAULT_BIB_DIRNAME,
        DEFAULT_BIB_FILENAME,
        collect_manuscript_citekeys,
        csl_item_to_synthetic_zotero_item,
        sync_bib_from_items,
    )
    from butterpaper.frontmatter import load_butterpaper_config

    parser = argparse.ArgumentParser(
        prog="butterpaper bib sync",
        description="Build and deduplicate project references.bib + bib/zotero-items.csl.json from Zotero.",
    )
    parser.add_argument("source", nargs="?", type=Path, help="Optional master/chapter Markdown (reads bp_zotero_collection, bp_bibliography, bp_bib_dir)")
    parser.add_argument("--collection", action="append", default=None, help="Zotero collection path (repeatable)")
    parser.add_argument("--recursive", action="store_true", help="Include descendant Zotero sub-collections")
    parser.add_argument("--all-library", action="store_true", help="Sync from the entire personal Zotero library")
    parser.add_argument("--cited-only", action="store_true", help="Only keep entries cited in source Markdown (and optionally matrix)")
    parser.add_argument("--include-matrix", action="store_true", help="Include citekeys from 00-文献规划表.md when --cited-only is set")
    parser.add_argument("--bib", type=Path, help=f"Output BibTeX path (default: YAML bp_bibliography or <dir>/{DEFAULT_BIB_FILENAME})")
    parser.add_argument("--bib-dir", type=Path, help=f"Metadata store directory (default: YAML bp_bib_dir or <dir>/{DEFAULT_BIB_DIRNAME})")
    parser.add_argument("--api-base", default="http://127.0.0.1:23119/api/")
    parser.add_argument("--include-abstract", action="store_true", help="Include abstract field in references.bib")
    parser.add_argument("--offline", action="store_true", help="Rebuild from existing bib/zotero-items.csl.json without querying Zotero")
    parser.add_argument("--dry-run", action="store_true", help="Compute sync report without writing files")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if missing cited keys or citekey collisions remain")
    parser.add_argument("--force", action="store_true", help="Accepted for symmetry (sync updates managed store files in place)")
    args = parser.parse_args(argv)

    source: Path | None = args.source.expanduser().resolve() if args.source is not None else None
    fm: dict[str, object] = {}
    if source is not None:
        if not source.is_file():
            print(f"Markdown source does not exist: {source}", file=sys.stderr)
            return 2
        try:
            fm = load_butterpaper_config(source.read_text(encoding="utf-8"), source.parent)
        except (OSError, ValueError) as error:
            print(f"Failed to read Markdown front matter: {error}", file=sys.stderr)
            return 2

    base_dir = source.parent if source is not None else Path.cwd().resolve()
    if args.bib is not None:
        bib_path = args.bib.expanduser().resolve()
    elif isinstance(fm.get("bibliography"), list) and fm["bibliography"]:
        bib_path = fm["bibliography"][0]  # type: ignore[assignment]
    else:
        bib_path = (base_dir / DEFAULT_BIB_FILENAME).resolve()

    if args.bib_dir is not None:
        bib_dir = args.bib_dir.expanduser().resolve()
    elif isinstance(fm.get("bib_dir"), Path):
        bib_dir = fm["bib_dir"]  # type: ignore[assignment]
    else:
        bib_dir = (base_dir / DEFAULT_BIB_DIRNAME).resolve()

    cited_keys: list[str] | None = None
    if args.cited_only:
        if source is None:
            print("--cited-only requires a Markdown source file.", file=sys.stderr)
            return 2
        try:
            cited_keys, _ = collect_manuscript_citekeys(source, include_matrix=args.include_matrix)
        except (OSError, ValueError) as error:
            print(f"Failed to scan citations: {error}", file=sys.stderr)
            return 1

    if args.offline:
        csl_json_path = bib_dir / CSL_JSON_FILENAME
        if not csl_json_path.is_file():
            print(
                f"Offline sync requires existing {csl_json_path}. Run `bp bib sync` once with Zotero open.",
                file=sys.stderr,
            )
            return 1
        try:
            raw_csl = json.loads(csl_json_path.read_text(encoding="utf-8"))
            items = [csl_item_to_synthetic_zotero_item(it) for it in raw_csl if isinstance(it, dict)]
            selected_cols: list[dict] = []
            col_paths: dict[str, str] = {}
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"Failed to read cached CSL-JSON: {error}", file=sys.stderr)
            return 1
    else:
        collections: list[str] | None = args.collection
        if not collections and not args.all_library:
            fm_cols = fm.get("zotero_collection")
            if isinstance(fm_cols, list) and fm_cols:
                collections = [str(c) for c in fm_cols]
        if not collections and not args.all_library:
            print(
                "Specify --collection <path>, set bp_zotero_collection in YAML front matter, "
                "pass --all-library, or use --offline.",
                file=sys.stderr,
            )
            return 2
        try:
            items, selected_cols, col_paths = fetch_library_items(
                args.api_base,
                collection_paths=None if args.all_library else collections,
                include_csl=True,
                recursive=args.recursive,
            )
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
            print(
                f"Could not reach Zotero Local API at {args.api_base}: {error}. "
                "Start Zotero with Local API enabled, or pass --offline to rebuild from cached metadata.",
                file=sys.stderr,
            )
            return 1

    try:
        report = sync_bib_from_items(
            items,
            base_dir=base_dir,
            bib_path=bib_path,
            bib_dir=bib_dir,
            collections=selected_cols,
            collection_paths_by_key=col_paths,
            cited_keys=cited_keys,
            include_abstract=args.include_abstract,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Bib sync failed: {error}", file=sys.stderr)
        return 1

    report["read_only_zotero"] = True
    report["offline"] = bool(args.offline)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.strict:
        s = report["summary"]  # type: ignore[index]
        if s["missing_cited_keys"] > 0 or s["citekey_collisions"] > 0:
            return 1
    return 0


def _cmd_subset(argv: list[str]) -> int:
    from butterpaper.bib_store import subset_bib_for_manuscript

    parser = argparse.ArgumentParser(
        prog="butterpaper bib subset",
        description="Extract a clean submission .bib (and optional .csl.json) strictly matching cited keys.",
    )
    parser.add_argument("source", type=Path, help="Master or chapter Markdown file")
    parser.add_argument("--output", "-o", type=Path, required=True, help="Output subset .bib path")
    parser.add_argument("--bib", action="append", type=Path, default=None, help="Source .bib file(s)")
    parser.add_argument("--csl-in", type=Path, help="Source CSL-JSON store (defaults to <bib_dir>/zotero-items.csl.json)")
    parser.add_argument("--csl-out", type=Path, help="Optional subset CSL-JSON output path")
    parser.add_argument("--include-matrix", action="store_true", help="Also include citekeys listed in 00-文献规划表.md")
    parser.add_argument("--force", action="store_true", help="Overwrite existing output files")
    args = parser.parse_args(argv)

    for out_path in (args.output, args.csl_out):
        if out_path is not None and out_path.exists() and not args.force:
            print(f"Output already exists (use --force to replace it): {out_path}", file=sys.stderr)
            return 2

    try:
        report = subset_bib_for_manuscript(
            args.source,
            output_bib=args.output,
            bib_paths=args.bib,
            csl_in=args.csl_in,
            csl_out=args.csl_out,
            include_matrix=args.include_matrix,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Bib subset failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_rewrite(argv: list[str]) -> int:
    from butterpaper.bib_store import load_citekey_remap, rewrite_manuscript_citekeys

    parser = argparse.ArgumentParser(
        prog="butterpaper bib rewrite",
        description="Safely rewrite [@oldKey] -> [@newKey] across Markdown chapters and literature matrix.",
    )
    parser.add_argument("source", type=Path, help="Master or chapter Markdown file")
    parser.add_argument("--map", dest="map_path", type=Path, required=True, help="JSON with citekey_remaps, citekey_aliases, or {old: new}")
    parser.add_argument("--no-matrix", action="store_true", help="Skip rewriting 00-文献规划表.md")
    parser.add_argument("--apply", action="store_true", help="Apply replacements in place (defaults to dry-run)")
    args = parser.parse_args(argv)

    try:
        remap = load_citekey_remap(args.map_path)
        report = rewrite_manuscript_citekeys(
            args.source,
            remap,
            include_matrix=not args.no_matrix,
            apply=args.apply,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Bib rewrite failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_collection(argv: list[str]) -> int:
    from butterpaper.zotero_write import DEFAULT_API_BASE, create_collection_path, list_collections

    parser = argparse.ArgumentParser(
        prog="butterpaper bib collection",
        description="List or idempotently create Zotero collections via Local API v3.",
    )
    sub = parser.add_subparsers(dest="subaction", required=True)

    p_list = sub.add_parser("list", help="List personal Zotero collections (read-only)")
    p_list.add_argument("--filter", dest="filter_text", default="", help="Optional case-insensitive path filter")
    p_list.add_argument("--api-base", default=DEFAULT_API_BASE)

    p_create = sub.add_parser("create", help="Idempotently create a collection path in local Zotero")
    p_create.add_argument("path", help="Collection path, e.g. 'Parent/Child'")
    p_create.add_argument("--parents", action="store_true", help="Create missing parent collections")
    p_create.add_argument("--dry-run", action="store_true", help="Preview changes without authorizing or writing")
    p_create.add_argument("--auth-timeout", type=int, default=120, help="Seconds to wait for Zotero desktop approval dialog")
    p_create.add_argument("--api-base", default=DEFAULT_API_BASE)

    args = parser.parse_args(argv)
    try:
        if args.subaction == "list":
            rows = list_collections(args.api_base, filter_text=args.filter_text)
            print(json.dumps({"count": len(rows), "collections": rows}, ensure_ascii=False, indent=2))
            return 0
        if args.subaction == "create":
            report = create_collection_path(
                args.api_base,
                args.path,
                parents=args.parents,
                dry_run=args.dry_run,
                auth_timeout=args.auth_timeout,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
        print(f"Collection command failed: {error}", file=sys.stderr)
        return 1
    return 2


def _cmd_auth(argv: list[str]) -> int:
    from butterpaper.zotero_write import DEFAULT_API_BASE, ZoteroLocalClient

    parser = argparse.ArgumentParser(
        prog="butterpaper bib auth",
        description="Inspect or forget cached Zotero Local Write API authorization.",
    )
    sub = parser.add_subparsers(dest="subaction", required=True)

    p_status = sub.add_parser("status", help="Show Zotero Local API connection and saved grant status")
    p_status.add_argument("--api-base", default=DEFAULT_API_BASE)

    p_forget = sub.add_parser("forget", help="Delete saved local API grant")
    p_forget.add_argument("--api-base", default=DEFAULT_API_BASE)
    p_forget.add_argument("--all", action="store_true", help="Forget all saved server grants without connecting")

    args = parser.parse_args(argv)
    try:
        client = ZoteroLocalClient(args.api_base)
        if args.subaction == "status":
            print(json.dumps(client.auth_status(), ensure_ascii=False, indent=2))
            return 0
        if args.subaction == "forget":
            if args.all:
                removed = client.forget_saved_grant(all_servers=True)
                print(json.dumps({"forgot": removed, "scope": "all"}, ensure_ascii=False, indent=2))
            else:
                client.connect()
                removed = client.forget_saved_grant(all_servers=False)
                print(
                    json.dumps(
                        {"forgot": removed, "server_id": client.server_id},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 0
    except (OSError, ValueError) as error:
        print(f"Auth command failed: {error}", file=sys.stderr)
        return 1
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper bib",
        description="Unified Zotero-to-BibTeX builder, collection creation, pre-import dedup, and duplicate audit.",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("sync", help="Build deduplicated references.bib + bib/zotero-items.csl.json from Zotero")
    sub.add_parser("subset", help="Extract clean submission .bib (and optional .csl.json) for cited keys")
    sub.add_parser("rewrite", help="Safely rewrite [@oldKey] -> [@newKey] using a remap JSON")
    sub.add_parser("dedup", help="Filter incoming .bib file(s) against Zotero / baseline .bib before import")
    sub.add_parser("duplicates", help="Audit duplicate groups in Zotero library (read-only)")
    sub.add_parser("collection", help="List or idempotently create Zotero collections via Local API v3")
    sub.add_parser("auth", help="Inspect or forget cached Zotero Local Write API authorization")

    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list or args_list[0] in {"-h", "--help"}:
        parser.print_help()
        return 0
    action, rest = args_list[0], args_list[1:]
    if action == "sync":
        return _cmd_sync(rest)
    if action == "subset":
        return _cmd_subset(rest)
    if action == "rewrite":
        return _cmd_rewrite(rest)
    if action == "dedup":
        return _cmd_dedup(rest)
    if action == "duplicates":
        return _cmd_duplicates(rest)
    if action == "collection":
        return _cmd_collection(rest)
    if action == "auth":
        return _cmd_auth(rest)
    parser.error(
        f"Unknown bib subcommand: {action!r} "
        "(choose 'sync', 'subset', 'rewrite', 'dedup', 'duplicates', 'collection', or 'auth')"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
