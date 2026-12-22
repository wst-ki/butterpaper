#!/usr/bin/env python3
"""Read-only Zotero Local API reference audit for numbered lists and Markdown [@citekey] drafts."""
from __future__ import annotations

import argparse
import difflib
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

PROTECTED_MD = re.compile(
    r"(?ms)^\s*(`{3,}|~{3,}).*?^\s*\1\s*$|`+[^`\n]*`+|\$\$.*?\$\$|(?<!\\)\$[^$\n]+\$"
)
CITE_BRACKET = re.compile(r"(?<![!\\])\[([^\[\]\n]*@[A-Za-z0-9_][^\[\]\n]*)\](?![(\[])")
CITEKEY_RE = re.compile(r"(?<![A-Za-z0-9_.:#$%&+?<>~/-])@([A-Za-z0-9_][A-Za-z0-9_:.#$%&+?<>~/-]*)")


def get_json(base: str, path: str):
    request = urllib.request.Request(
        base.rstrip("/") + "/" + path,
        headers={"Zotero-API-Version": "3"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def paged(base: str, path: str, *, max_items: int = 10000, **params) -> list[dict]:
    result: list[dict] = []
    for start in range(0, max_items, 100):
        query = urllib.parse.urlencode({**params, "limit": 100, "start": start})
        page = get_json(base, path + "?" + query)
        if not isinstance(page, list):
            raise ValueError(f"Expected a list from {path}")
        result.extend(page)
        if len(page) < 100:
            return result
    raise ValueError(f"Pagination exceeded the bounded {max_items}-entry limit.")


def normalize_title(text: str) -> str:
    text = re.sub(r"_[\u4e00-\u9fff]{2,4}$", "", text.strip())
    return "".join(c.lower() for c in unicodedata.normalize("NFKC", text) if c.isalnum())


def normalize_doi(text: str) -> str:
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text.strip(), flags=re.I)
    return text.rstrip(".。;,，； ").lower()


def canonical_zotero_uri(item: dict) -> str:
    """Return a canonical `http://zotero.org/.../items/<KEY>` URI without localhost hosts."""
    links = item.get("links") or {}
    raw_candidates = [
        ((links.get("alternate") or {}).get("href") or ""),
        ((links.get("self") or {}).get("href") or ""),
    ]
    for raw in raw_candidates:
        uri = str(raw).strip().rstrip("/")
        if not uri:
            continue
        parsed = urllib.parse.urlparse(uri)
        host = (parsed.hostname or "").lower()
        path = parsed.path.rstrip("/")
        if host in {"zotero.org", "www.zotero.org"} and re.match(
            r"^/(?:users|groups)/(?:local/)?[^/]+/items/[A-Za-z0-9]+$", path
        ):
            return f"http://zotero.org{path}"
        if host in {"localhost", "127.0.0.1"} and re.match(
            r"^/api/(?:users|groups)/[^/]+/items/[A-Za-z0-9]+$", path
        ):
            # Convert local API self link only when it carries a real numeric library ID
            sub = path[4:]  # strip /api
            if not re.match(r"^/users/0/", sub):
                return f"http://zotero.org{sub}"

    item_key = str(item.get("key") or "").strip()
    if not item_key:
        return ""
    lib = item.get("library") or {}
    lib_type = str(lib.get("type") or "user").strip().lower()
    lib_id = lib.get("id")
    if lib_type == "group" and lib_id is not None:
        return f"http://zotero.org/groups/{lib_id}/items/{item_key}"
    if lib_id is not None and str(lib_id) not in {"", "0"}:
        return f"http://zotero.org/users/{lib_id}/items/{item_key}"
    return f"http://zotero.org/users/local/0/items/{item_key}"


def _normalize_csl(csl):
    if isinstance(csl, str):
        csl = json.loads(csl)
    if isinstance(csl, list) and len(csl) == 1:
        csl = csl[0]
    return csl


def parse_references(markdown: str) -> list[dict]:
    heading = re.search(r"^#{1,6}\s+(?:参考文献|References)\s*$", markdown, re.M | re.I)
    if not heading:
        raise ValueError("No references heading found.")
    result: list[dict] = []
    for match in re.finditer(r"^\[(\d+)\]\s*(.+)$", markdown[heading.end():], re.M):
        raw = match.group(2)
        pieces = re.split(r"\.\s+", raw, maxsplit=1)
        if len(pieces) != 2:
            raise ValueError(f"Cannot parse reference [{match.group(1)}].")
        authors, rest = pieces
        title = re.split(r"\[[A-Za-z/]+\]", rest, maxsplit=1)[0].strip()
        year = re.search(r"\b(?:19|20)\d{2}\b", rest[len(title):])
        doi = re.search(r"10\.\d{4,9}/[^\s]+", rest, re.I)
        result.append(
            {
                "number": int(match.group(1)),
                "raw": raw,
                "title": title,
                "authors": authors,
                "year": year.group(0) if year else None,
                "doi": normalize_doi(doi.group(0)) if doi else None,
            }
        )
    if len({x["number"] for x in result}) != len(result):
        raise ValueError("Duplicate manuscript reference numbers.")
    return result


def extract_markdown_citekeys(markdown: str) -> list[str]:
    """Extract unique Pandoc [@citekey] keys in first-appearance order, ignoring code and math."""
    protected = [m.span() for m in PROTECTED_MD.finditer(markdown)]
    order: list[str] = []
    seen: set[str] = set()
    for match in CITE_BRACKET.finditer(markdown):
        if any(start <= match.start() < end for start, end in protected):
            continue
        inner = match.group(1)
        for key_match in CITEKEY_RE.finditer(inner):
            key = key_match.group(1).rstrip(".,;:!?")
            if key and key not in seen:
                seen.add(key)
                order.append(key)
    return order


def match_reference(reference: dict, items: list[dict]) -> dict:
    wanted = normalize_title(reference["title"])
    doi_hits = [
        x for x in items
        if reference["doi"] and normalize_doi(x["data"].get("DOI", "")) == reference["doi"]
    ]
    title_hits = [x for x in items if normalize_title(x["data"].get("title", "")) == wanted]
    warnings: list[str] = []
    method = "doi" if doi_hits else "normalized_title"
    hits = doi_hits or title_hits
    if doi_hits and any(
        difflib.SequenceMatcher(None, wanted, normalize_title(x["data"].get("title", ""))).ratio() < 0.8
        for x in doi_hits
    ):
        return {
            **reference,
            "status": "conflict",
            "method": method,
            "candidate_keys": [x["key"] for x in hits],
            "warnings": ["DOI matches but title differs substantially."],
        }
    if not hits:
        candidates = sorted(
            items,
            key=lambda x: difflib.SequenceMatcher(
                None, wanted, normalize_title(x["data"].get("title", ""))
            ).ratio(),
            reverse=True,
        )[:3]
        return {
            **reference,
            "status": "unmatched",
            "candidates": [
                {
                    "key": x["key"],
                    "title": x["data"].get("title"),
                    "similarity": round(
                        difflib.SequenceMatcher(
                            None, wanted, normalize_title(x["data"].get("title", ""))
                        ).ratio(),
                        3,
                    ),
                }
                for x in candidates
            ],
            "warnings": [],
        }
    if len(hits) != 1:
        return {
            **reference,
            "status": "ambiguous",
            "method": method,
            "candidate_keys": [x["key"] for x in hits],
            "warnings": [],
        }
    item = hits[0]
    data = item["data"]
    item_year = re.search(r"\b(?:19|20)\d{2}\b", data.get("date", ""))
    if reference.get("authors"):
        first = re.split(r"[,，、]", reference["authors"], maxsplit=1)[0].strip()
        creators = [c for c in data.get("creators", []) if c.get("creatorType") == "author"]
        if creators:
            creator = creators[0]
            expected = normalize_title(
                first if re.search(r"[\u4e00-\u9fff]", first) else first.split()[0]
            )
            actual = {
                normalize_title(creator.get("name", "")),
                normalize_title(creator.get("lastName", "")),
                normalize_title(creator.get("lastName", "") + creator.get("firstName", "")),
            }
            if expected not in actual:
                warnings.append("Manuscript first author differs from Zotero creator metadata.")
        else:
            warnings.append("Zotero record has no author metadata to compare.")
    if reference["year"] and (not item_year or reference["year"] != item_year.group(0)):
        warnings.append("Manuscript year differs from Zotero date.")
    actual_doi = normalize_doi(data.get("DOI", ""))
    if reference["doi"] and actual_doi and reference["doi"] != actual_doi:
        warnings.append("Manuscript DOI differs from Zotero DOI; title match only.")
    csl = _normalize_csl(item.get("csljson"))
    return {
        **reference,
        "status": "matched",
        "method": method,
        "warnings": warnings,
        "zotero_key": item["key"],
        "citekey": data.get("citationKey"),
        "zotero_title": data.get("title"),
        "zotero_date": data.get("date"),
        "zotero_doi": actual_doi or None,
        "library": item.get("library"),
        "uri": item.get("links", {}).get("alternate", {}).get("href"),
        "item_data": csl,
        "zotero_item": item,
    }


def match_citekey(citekey: str, items: list[dict]) -> dict:
    """Resolve one Pandoc @citekey against Zotero items (citationKey or 8-char Zotero key)."""
    hits = [x for x in items if x["data"].get("citationKey") == citekey]
    method = "citationKey"
    if not hits and re.fullmatch(r"[A-Z0-9]{8}", citekey):
        hits = [x for x in items if x.get("key") == citekey]
        method = "zotero_key"
    if not hits:
        return {"citekey": citekey, "status": "unmatched", "method": method, "warnings": []}
    if len(hits) != 1:
        return {
            "citekey": citekey,
            "status": "ambiguous",
            "method": method,
            "candidate_keys": [x["key"] for x in hits],
            "warnings": [],
        }
    item = hits[0]
    data = item["data"]
    csl = _normalize_csl(item.get("csljson"))
    return {
        "citekey": citekey,
        "status": "matched",
        "method": method,
        "warnings": [],
        "zotero_key": item["key"],
        "zotero_title": data.get("title"),
        "zotero_date": data.get("date"),
        "zotero_doi": normalize_doi(data.get("DOI", "")) or None,
        "library": item.get("library"),
        "uri": item.get("links", {}).get("alternate", {}).get("href"),
        "item_data": csl,
        "zotero_item": item,
    }


def fetch_collection_paths(base: str) -> dict[str, str]:
    """Return `{collection_key: 'Parent/Child'}` for all collections in the personal library."""
    collections = paged(base, "users/0/collections", format="json")
    by_key = {x["key"]: x["data"] for x in collections}
    paths: dict[str, str] = {}
    for col in collections:
        data = col["data"]
        names, seen = [data["name"]], set()
        parent = data.get("parentCollection")
        valid = True
        while parent:
            if parent in seen or parent not in by_key:
                valid = False
                break
            seen.add(parent)
            data = by_key[parent]
            names.insert(0, data["name"])
            parent = data.get("parentCollection")
        if valid:
            paths[col["key"]] = "/".join(names)
    return paths


def fetch_library_items(
    base: str,
    collection_paths: list[str] | None = None,
    *,
    include_csl: bool = False,
    max_items: int = 50000,
    recursive: bool = False,
) -> tuple[list[dict], list[dict], dict[str, str]]:
    """Fetch top-level regular items from the full personal library or scoped collection paths."""
    col_paths = fetch_collection_paths(base)
    if collection_paths:
        items, selected = fetch_collection_items(base, collection_paths, recursive=recursive)
        return items, selected, col_paths
    include_val = "data,csljson" if include_csl else "data"
    records = paged(
        base,
        "users/0/items/top",
        max_items=max_items,
        format="json",
        include=include_val,
    )
    regular = [
        x
        for x in records
        if not x.get("data", {}).get("deleted")
        and x.get("data", {}).get("itemType") not in {"attachment", "note", "annotation"}
    ]
    selected = [
        {
            "path": "<all>",
            "key": None,
            "top_level_count": len(records),
            "bibliographic_count": len(regular),
        }
    ]
    return regular, selected, col_paths


def fetch_collection_items(
    base: str,
    collection_paths: list[str],
    *,
    recursive: bool = False,
) -> tuple[list[dict], list[dict]]:
    """Fetch bounded top-level bibliographic items from explicit personal-library collection paths."""
    collections = paged(base, "users/0/collections", format="json")
    by_key = {x["key"]: x["data"] for x in collections}

    def full_path(data: dict) -> str:
        names, seen = [data["name"]], set()
        parent = data.get("parentCollection")
        while parent:
            if parent in seen or parent not in by_key:
                raise ValueError("Invalid collection hierarchy.")
            seen.add(parent)
            data = by_key[parent]
            names.insert(0, data["name"])
            parent = data.get("parentCollection")
        return "/".join(names)

    path_by_col_key = {col["key"]: full_path(col["data"]) for col in collections}
    unique: dict[tuple, dict] = {}
    selected: list[dict] = []
    fetched_col_keys: set[str] = set()
    for requested in collection_paths:
        matches = [col for col in collections if path_by_col_key[col["key"]] == requested]
        if len(matches) != 1:
            raise ValueError(f"Collection path must resolve uniquely: {requested}")
        targets = list(matches)
        if recursive:
            prefix = requested + "/"
            descendants = sorted(
                (col for col in collections if path_by_col_key[col["key"]].startswith(prefix)),
                key=lambda col: path_by_col_key[col["key"]],
            )
            targets.extend(descendants)
        for col in targets:
            col_key = col["key"]
            if col_key in fetched_col_keys:
                continue
            fetched_col_keys.add(col_key)
            records = paged(
                base,
                f"users/0/collections/{col_key}/items/top",
                format="json",
                include="data,csljson",
            )
            regular = [
                x
                for x in records
                if not x.get("data", {}).get("deleted")
                and x["data"]["itemType"] not in {"attachment", "note", "annotation"}
            ]
            selected.append(
                {
                    "path": path_by_col_key[col_key],
                    "key": col_key,
                    "top_level_count": len(records),
                    "bibliographic_count": len(regular),
                }
            )
            for item in regular:
                unique[(item["library"]["type"], item["library"]["id"], item["key"])] = item
    return list(unique.values()), selected


def audit(source: Path, base: str, collection_paths: list[str]) -> dict:
    """Audit numbered manuscript references against bounded Zotero collections."""
    items, selected = fetch_collection_items(base, collection_paths)
    results = [
        match_reference(ref, items)
        for ref in parse_references(source.read_text(encoding="utf-8"))
    ]
    return {
        "mode": "numbered",
        "source": str(source.resolve()),
        "api_base": base,
        "read_only": True,
        "collections": selected,
        "unique_bibliographic_items": len(items),
        "summary": {
            status: sum(x["status"] == status for x in results)
            for status in ["matched", "ambiguous", "conflict", "unmatched"]
        },
        "references": results,
    }


def audit_citekeys(source: Path, base: str, collection_paths: list[str]) -> tuple[dict, list[dict]]:
    """Audit Pandoc [@citekey] citations in Markdown (single file or bp_chapters) against Zotero."""
    from butterpaper.chapters import assemble_chapters
    from butterpaper.frontmatter import load_butterpaper_config

    markdown = source.read_text(encoding="utf-8")
    fm = load_butterpaper_config(markdown, source.parent)
    chapters = fm.get("chapters")
    if isinstance(chapters, list) and chapters:
        markdown, _ = assemble_chapters(source, markdown, chapters)
    keys = extract_markdown_citekeys(markdown)
    if not keys:
        raise ValueError("No Pandoc [@citekey] citations were found in the Markdown source.")
    items, selected = fetch_collection_items(base, collection_paths)
    results = [match_citekey(key, items) for key in keys]
    csl_items: list[dict] = []
    for record in results:
        if record["status"] == "matched" and isinstance(record.get("item_data"), dict) and record.get("uri"):
            item_data = record["item_data"]
            csl_items.append(
                {
                    **item_data,
                    "id": record["citekey"],
                    "custom": {**item_data.get("custom", {}), "zotero_uri": record["uri"]},
                }
            )
    report = {
        "mode": "citekeys",
        "source": str(source.resolve()),
        "api_base": base,
        "read_only": True,
        "collections": selected,
        "unique_bibliographic_items": len(items),
        "summary": {
            status: sum(x["status"] == status for x in results)
            for status in ["matched", "ambiguous", "unmatched"]
        },
        "references": results,
    }
    return report, csl_items


def main(argv: list[str] | None = None) -> int:
    from butterpaper.frontmatter import load_butterpaper_config

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument(
        "--collection",
        action="append",
        default=None,
        help="Exact personal-library collection path (falls back to YAML bp_zotero_collection)",
    )
    p.add_argument("--api-base", default="http://127.0.0.1:23119/api/")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--citekeys",
        action="store_true",
        help="Audit Pandoc [@citekey] citations instead of a numbered bibliography section",
    )
    p.add_argument(
        "--csl-output",
        type=Path,
        help="Optional CSL JSON cache export path (valid with --citekeys when all keys match)",
    )
    p.add_argument("--force", action="store_true", help="Overwrite existing output files")
    args = p.parse_args(argv)
    collections = args.collection
    if not collections:
        fm = load_butterpaper_config(args.source.read_text(encoding="utf-8"), args.source.parent)
        fm_cols = fm.get("zotero_collection")
        if isinstance(fm_cols, list) and fm_cols:
            collections = fm_cols
    if not collections:
        p.error("--collection is required (or specify bp_zotero_collection in Markdown YAML front matter).")
    if args.output.exists() and not args.force:
        p.error("Output already exists; choose a fresh path or pass --force.")
    if args.csl_output and not args.citekeys:
        p.error("--csl-output requires --citekeys.")
    if args.csl_output and args.csl_output.exists() and not args.force:
        p.error("CSL output already exists; choose a fresh path or pass --force.")

    if args.citekeys:
        result, csl_items = audit_citekeys(args.source, args.api_base, collections)
        if args.csl_output:
            if result["summary"]["unmatched"] or result["summary"]["ambiguous"]:
                p.error("Cannot export --csl-output while unmatched or ambiguous citekeys remain.")
            args.csl_output.parent.mkdir(parents=True, exist_ok=True)
            args.csl_output.write_text(
                json.dumps(csl_items, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    else:
        result = audit(args.source, args.api_base, collections)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "mode": result["mode"],
                "summary": result["summary"],
                "collections": result["collections"],
                "unique_items": result["unique_bibliographic_items"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
