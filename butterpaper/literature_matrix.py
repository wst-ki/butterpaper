#!/usr/bin/env python3
"""Parse Obsidian literature planning matrices (00-文献规划表.md) and cross-check citations.

Three-way reconciliation:
  1. Planned citekeys & target sections in the Markdown literature matrix
  2. Actual [@citekey] citations across a single Markdown file or all `bp_chapters`
  3. (Optional) Live read-only Zotero Local API verification + .csl.json export
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from butterpaper.bibtex import load_bibtex_files
from butterpaper.chapters import assemble_chapters, split_frontmatter
from butterpaper.frontmatter import load_butterpaper_config
from butterpaper.zotero_audit import (
    CITE_BRACKET,
    CITEKEY_RE,
    PROTECTED_MD,
    extract_markdown_citekeys,
    fetch_collection_items,
    match_citekey,
)

PIPE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
PLACEHOLDER_PREFIXES = ("待填", "示例", "tbd", "todo", "n/a", "example")


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    # Split on unescaped pipe characters
    cells = re.split(r"(?<!\\)\|", stripped)
    return [cell.replace("\\|", "|").strip() for cell in cells]


def _classify_column(header: str) -> str | None:
    low = header.strip().lower()
    if any(k in low for k in ("citekey", "cite_key", "cite-key", "引用键")):
        return "citekey"
    if any(k in low for k in ("落位", "位置", "章节", "section", "target", "location")):
        return "location"
    if any(k in low for k in ("证据", "结论", "摘要", "evidence", "finding")):
        return "evidence"
    if any(k in low for k in ("题名", "标题", "文献", "title", "paper")):
        return "title"
    if any(k in low for k in ("角色", "用途", "role")):
        return "role"
    if any(k in low for k in ("状态", "status", "zotero")):
        return "status"
    return None


def _clean_citekey_cell(raw: str) -> str | None:
    text = raw.strip().strip("`").strip()
    if not text or text in {"-", "—", "–", "无", "none"}:
        return None
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if text.startswith("@"):
        text = text[1:].strip()
    low = text.lower()
    if any(low.startswith(prefix) for prefix in PLACEHOLDER_PREFIXES):
        return None
    # Extract standard Pandoc citekey token
    m = re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_:.#$%&+?<>~/-]*", text)
    if not m:
        return None
    return text


def parse_literature_matrix(markdown: str) -> dict[str, object]:
    """Parse one or more Markdown planning tables containing a `citekey` column."""
    lines = markdown.splitlines()
    entries_by_key: dict[str, dict[str, object]] = {}
    order: list[str] = []
    skipped_placeholders = 0
    invalid_rows: list[dict[str, object]] = []
    tables_found = 0

    i = 0
    total = len(lines)
    while i < total - 1:
        if "|" in lines[i] and PIPE_SEP_RE.match(lines[i + 1]):
            headers = _split_md_row(lines[i])
            col_map = {idx: _classify_column(h) for idx, h in enumerate(headers)}
            citekey_idx = next((idx for idx, kind in col_map.items() if kind == "citekey"), None)
            if citekey_idx is None:
                i += 2
                continue
            tables_found += 1
            i += 2
            while i < total and "|" in lines[i] and lines[i].strip():
                row_line = lines[i]
                cells = _split_md_row(row_line)
                raw_key = cells[citekey_idx] if citekey_idx < len(cells) else ""
                cleaned = _clean_citekey_cell(raw_key)
                if cleaned is None:
                    stripped = raw_key.strip().strip("`").strip("[]@ ")
                    low = stripped.lower()
                    if not stripped or stripped in {"-", "—", "–", "无", "none"} or any(
                        low.startswith(p) for p in PLACEHOLDER_PREFIXES
                    ):
                        skipped_placeholders += 1
                    else:
                        invalid_rows.append({"line": i + 1, "raw_citekey": raw_key})
                    i += 1
                    continue

                row_data: dict[str, str] = {}
                for idx, kind in col_map.items():
                    if kind and kind != "citekey" and idx < len(cells) and cells[idx]:
                        row_data[kind] = cells[idx]

                if cleaned not in entries_by_key:
                    order.append(cleaned)
                    entries_by_key[cleaned] = {
                        "citekey": cleaned,
                        "title": row_data.get("title", ""),
                        "evidence": row_data.get("evidence", ""),
                        "planned_locations": [],
                        "roles": [],
                        "matrix_status": row_data.get("status", ""),
                        "lines": [],
                    }
                rec = entries_by_key[cleaned]
                rec["lines"].append(i + 1)
                if row_data.get("location"):
                    for loc in re.split(r"[;；]", row_data["location"]):
                        loc = loc.strip()
                        if loc and loc not in rec["planned_locations"]:
                            rec["planned_locations"].append(loc)
                if row_data.get("role") and row_data["role"] not in rec["roles"]:
                    rec["roles"].append(row_data["role"])
                if not rec["title"] and row_data.get("title"):
                    rec["title"] = row_data["title"]
                if not rec["evidence"] and row_data.get("evidence"):
                    rec["evidence"] = row_data["evidence"]
                i += 1
            continue
        i += 1

    if tables_found == 0:
        raise ValueError("No Markdown table with a `citekey` column was found in the literature matrix.")

    return {
        "tables_found": tables_found,
        "entries": [entries_by_key[k] for k in order],
        "by_key": entries_by_key,
        "skipped_placeholders": skipped_placeholders,
        "invalid_rows": invalid_rows,
    }


def _count_citekeys_in_markdown(markdown: str) -> dict[str, int]:
    """Count occurrences of each Pandoc [@citekey] in Markdown, skipping code and math."""
    protected = [m.span() for m in PROTECTED_MD.finditer(markdown)]
    counts: dict[str, int] = {}
    for match in CITE_BRACKET.finditer(markdown):
        if any(start <= match.start() < end for start, end in protected):
            continue
        inner = match.group(1)
        for key_match in CITEKEY_RE.finditer(inner):
            key = key_match.group(1).rstrip(".,;:!?")
            if key:
                counts[key] = counts.get(key, 0) + 1
    return counts


def check_literature_matrix(
    source_path: Path,
    *,
    matrix_path: Path | None = None,
    bib_paths: list[Path] | None = None,
    no_bib: bool = False,
    zotero: bool = False,
    api_base: str = "http://127.0.0.1:23119/api/",
    collections: list[str] | None = None,
) -> tuple[dict[str, object], list[dict]]:
    """Reconcile literature matrix, optional .bib catalog, chapter citations, and optional Zotero."""
    source = source_path.expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Markdown source does not exist: {source}")
    raw_source = source.read_text(encoding="utf-8")
    fm = load_butterpaper_config(raw_source, source.parent)

    # Resolve literature matrix path
    resolved_matrix: Path
    if matrix_path is not None:
        resolved_matrix = matrix_path.expanduser().resolve()
    elif isinstance(fm.get("literature_matrix"), Path):
        resolved_matrix = fm["literature_matrix"]
    else:
        resolved_matrix = (source.parent / "00-文献规划表.md").resolve()
    if not resolved_matrix.is_file():
        raise ValueError(
            f"Literature matrix file does not exist: {resolved_matrix}. "
            "Pass --matrix <path> or set bp_literature_matrix in YAML front matter."
        )

    parsed_matrix = parse_literature_matrix(resolved_matrix.read_text(encoding="utf-8"))
    planned_by_key: dict[str, dict[str, object]] = parsed_matrix["by_key"]

    # Collect citations per chapter (if bp_chapters exists) or from single file
    chapter_citations: dict[str, list[dict[str, object]]] = {}
    cited_order: list[str] = []
    scanned_files: list[str] = []

    chapters = fm.get("chapters")
    if isinstance(chapters, list) and chapters:
        _, master_body = split_frontmatter(raw_source)
        _, records = assemble_chapters(source, raw_source, chapters)
        sources_to_scan: list[tuple[str, str]] = []
        if master_body.strip():
            sources_to_scan.append((source.name, master_body))
        for rec in records:
            sources_to_scan.append((str(rec["label"]), str(rec["body"])))
    else:
        _, body = split_frontmatter(raw_source)
        sources_to_scan = [(source.name, body)]

    for label, text in sources_to_scan:
        scanned_files.append(label)
        keys_in_order = extract_markdown_citekeys(text)
        counts = _count_citekeys_in_markdown(text)
        for key in keys_in_order:
            if key not in cited_order:
                cited_order.append(key)
            chapter_citations.setdefault(key, []).append({"file": label, "count": counts.get(key, 1)})

    planned_keys = list(planned_by_key.keys())
    planned_set = set(planned_keys)
    cited_set = set(cited_order)

    planned_and_cited = []
    for key in planned_keys:
        if key in cited_set:
            planned_and_cited.append(
                {
                    "citekey": key,
                    "planned_locations": planned_by_key[key]["planned_locations"],
                    "actual_files": chapter_citations[key],
                    "total_citations": sum(int(x["count"]) for x in chapter_citations[key]),
                }
            )

    planned_not_cited = [
        {
            "citekey": key,
            "title": planned_by_key[key]["title"],
            "planned_locations": planned_by_key[key]["planned_locations"],
        }
        for key in planned_keys
        if key not in cited_set
    ]

    cited_not_planned = [
        {
            "citekey": key,
            "actual_files": chapter_citations[key],
            "total_citations": sum(int(x["count"]) for x in chapter_citations[key]),
        }
        for key in cited_order
        if key not in planned_set
    ]

    bib_report = None
    if not no_bib:
        resolved_bibs: list[Path] = []
        if bib_paths:
            resolved_bibs = [p.expanduser().resolve() for p in bib_paths]
        elif isinstance(fm.get("bibliography"), list) and fm["bibliography"]:
            resolved_bibs = [
                p
                for p in fm["bibliography"]
                if isinstance(p, Path) and p.suffix.lower() == ".bib"
            ]
        else:
            default_bib = (source.parent / "references.bib").resolve()
            if default_bib.is_file():
                resolved_bibs = [default_bib]

        if resolved_bibs:
            bib_data = load_bibtex_files(resolved_bibs)
            bib_keys: list[str] = bib_data["keys"]
            bib_set = set(bib_keys)
            planned_missing_in_bib = [key for key in planned_keys if key not in bib_set]
            cited_missing_in_bib = [key for key in cited_order if key not in bib_set]
            bib_unused_in_matrix = [key for key in bib_keys if key not in planned_set]
            bib_unused_in_text = [key for key in bib_keys if key not in cited_set]
            bib_report = {
                "files": bib_data["files"],
                "summary": {
                    "bib_total": len(bib_keys),
                    "total_entries": bib_data["total_entries"],
                    "duplicate_keys": len(bib_data["duplicate_keys"]),
                    "case_conflicts": len(bib_data["case_conflicts"]),
                    "planned_missing_in_bib": len(planned_missing_in_bib),
                    "cited_missing_in_bib": len(cited_missing_in_bib),
                    "bib_unused_in_matrix": len(bib_unused_in_matrix),
                    "bib_unused_in_text": len(bib_unused_in_text),
                },
                "duplicate_keys": bib_data["duplicate_keys"],
                "case_conflicts": bib_data["case_conflicts"],
                "planned_missing_in_bib": planned_missing_in_bib,
                "cited_missing_in_bib": cited_missing_in_bib,
                "bib_unused_in_matrix": bib_unused_in_matrix,
                "bib_unused_in_text": bib_unused_in_text,
            }

    zotero_report = None
    csl_items: list[dict] = []
    if zotero:
        effective_cols = collections
        if not effective_cols:
            fm_cols = fm.get("zotero_collection")
            if isinstance(fm_cols, list) and fm_cols:
                effective_cols = fm_cols
        if not effective_cols:
            raise ValueError(
                "--zotero requires --collection (or bp_zotero_collection in Markdown YAML front matter)."
            )
        items, selected = fetch_collection_items(api_base, effective_cols)
        all_keys = list(dict.fromkeys([*planned_keys, *cited_order]))
        z_records = [match_citekey(k, items) for k in all_keys]
        for rec in z_records:
            if rec["status"] == "matched" and isinstance(rec.get("item_data"), dict) and rec.get("uri"):
                item_data = rec["item_data"]
                csl_items.append(
                    {
                        **item_data,
                        "id": rec["citekey"],
                        "custom": {**item_data.get("custom", {}), "zotero_uri": rec["uri"]},
                    }
                )
        zotero_report = {
            "api_base": api_base,
            "collections": selected,
            "summary": {
                status: sum(r["status"] == status for r in z_records)
                for status in ["matched", "ambiguous", "unmatched"]
            },
            "unmatched": [r["citekey"] for r in z_records if r["status"] == "unmatched"],
            "ambiguous": [
                {"citekey": r["citekey"], "candidate_keys": r.get("candidate_keys", [])}
                for r in z_records
                if r["status"] == "ambiguous"
            ],
        }

    report: dict[str, object] = {
        "source": str(source),
        "matrix": str(resolved_matrix),
        "scanned_files": scanned_files,
        "summary": {
            "planned_total": len(planned_keys),
            "cited_total": len(cited_order),
            "planned_and_cited": len(planned_and_cited),
            "planned_not_cited": len(planned_not_cited),
            "cited_not_planned": len(cited_not_planned),
            "invalid_matrix_rows": len(parsed_matrix["invalid_rows"]),
            "skipped_placeholders": parsed_matrix["skipped_placeholders"],
        },
        "planned_and_cited": planned_and_cited,
        "planned_not_cited": planned_not_cited,
        "cited_not_planned": cited_not_planned,
        "invalid_matrix_rows": parsed_matrix["invalid_rows"],
    }
    bib_manifest_report = None
    bib_dir = (
        fm["bib_dir"]
        if isinstance(fm.get("bib_dir"), Path)
        else (source.parent / "bib").resolve()
    )
    manifest_path = bib_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            entries = manifest_data.get("entries") if isinstance(manifest_data.get("entries"), dict) else {}
            cited_linked = sum(
                1 for ck in cited_order if isinstance(entries.get(ck), dict) and entries[ck].get("zotero_uri")
            )
            cited_missing_uri = [
                ck for ck in cited_order if not (isinstance(entries.get(ck), dict) and entries[ck].get("zotero_uri"))
            ]
            bib_manifest_report = {
                "path": str(manifest_path),
                "total_entries": len(entries),
                "cited_linked": cited_linked,
                "cited_missing_zotero_uri": cited_missing_uri,
                "duplicates_collapsed": int((manifest_data.get("summary") or {}).get("duplicates_collapsed", 0)),
            }
        except (OSError, json.JSONDecodeError):
            bib_manifest_report = None

    if bib_report is not None:
        report["bibliography"] = bib_report
    if bib_manifest_report is not None:
        report["bib_manifest"] = bib_manifest_report
    if zotero_report is not None:
        report["zotero"] = zotero_report

    return report, csl_items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper matrix",
        description="Check consistency between 00-文献规划表.md, optional references.bib, manuscript/chapter [@citekey], and Zotero.",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    p_check = sub.add_parser("check", help="Run two-way, three-way, or four-way (+ .bib / --zotero) matrix reconciliation")
    p_check.add_argument("source", type=Path, help="Master Markdown (with bp_chapters) or single chapter Markdown")
    p_check.add_argument("--matrix", type=Path, help="Path to literature matrix Markdown (default: YAML bp_literature_matrix or 00-文献规划表.md)")
    p_check.add_argument("--bib", action="append", type=Path, default=None, help="BibTeX file path (defaults to YAML bp_bibliography or references.bib if present)")
    p_check.add_argument("--no-bib", action="store_true", help="Skip automatic references.bib verification")
    p_check.add_argument("--zotero", action="store_true", help="Also verify all citekeys against Zotero Local API")
    p_check.add_argument("--collection", action="append", default=None, help="Zotero collection path (falls back to YAML bp_zotero_collection)")
    p_check.add_argument("--api-base", default="http://127.0.0.1:23119/api/")
    p_check.add_argument("--output", type=Path, help="Optional path to save JSON report")
    p_check.add_argument("--csl-output", type=Path, help="Optional .csl.json export (requires --zotero and all keys matched)")
    p_check.add_argument("--strict", action="store_true", help="Return non-zero if any discrepancy, .bib mismatch, or Zotero mismatch exists")
    p_check.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.csl_output and not args.zotero:
            parser.error("--csl-output requires --zotero.")
        report, csl_items = check_literature_matrix(
            args.source,
            matrix_path=args.matrix,
            bib_paths=args.bib,
            no_bib=args.no_bib,
            zotero=args.zotero,
            api_base=args.api_base,
            collections=args.collection,
        )
        if args.output:
            if args.output.exists() and not args.force:
                parser.error("Output already exists; choose a fresh path or pass --force.")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.csl_output:
            if args.csl_output.exists() and not args.force:
                parser.error("CSL output already exists; choose a fresh path or pass --force.")
            z_sum = report["zotero"]["summary"]
            if z_sum["unmatched"] or z_sum["ambiguous"]:
                raise ValueError("Cannot export --csl-output while unmatched or ambiguous Zotero citekeys remain.")
            args.csl_output.parent.mkdir(parents=True, exist_ok=True)
            args.csl_output.write_text(json.dumps(csl_items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.strict:
            s = report["summary"]
            bib_rep = report.get("bibliography")
            has_bib_gap = bool(
                bib_rep
                and (
                    bib_rep["summary"]["duplicate_keys"]
                    or bib_rep["summary"]["case_conflicts"]
                    or bib_rep["summary"]["planned_missing_in_bib"]
                    or bib_rep["summary"]["cited_missing_in_bib"]
                )
            )
            has_gap = bool(
                s["planned_not_cited"]
                or s["cited_not_planned"]
                or s["invalid_matrix_rows"]
                or has_bib_gap
                or (args.zotero and (report["zotero"]["summary"]["unmatched"] or report["zotero"]["summary"]["ambiguous"]))
            )
            return 1 if has_gap else 0
        return 0
    except (OSError, ValueError) as error:
        print(f"Matrix check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
