#!/usr/bin/env python3
"""Convert numbered manuscript citations [1,2-3] to audited Zotero [@citekey] syntax."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from butterpaper.zotero_audit import parse_references

CITATION = re.compile(
    r"(?<![!\\])\[(\d+(?:\s*[–—−-]\s*\d+)?(?:\s*[,，、]\s*\d+(?:\s*[–—−-]\s*\d+)?)*)\](?![(:\[])"
)
# Keep numeric examples inside code, math, links and images untouched.
PROTECTED = re.compile(
    r"(?ms)^\s*(`{3,}|~{3,}).*?^\s*\1\s*$|`+[^`\n]*`+|\$\$.*?\$\$|(?<!\\)\$[^$\n]+\$|!?\[[^\]\n]*\]\([^\n)]*\)|\[[^\]\n]*\]\[[^\]\n]*\]|^\[[^\]\n]+\]:[^\n]*$"
)


def expand_numbers(text: str) -> list[int]:
    numbers: list[int] = []
    for piece in re.split(r"[,，、]", text):
        pair = re.split(r"[–—−-]", piece.strip())
        start, end = int(pair[0]), int(pair[-1])
        if start < 1 or end < start or end - start > 1000:
            raise ValueError(f"Invalid citation range: {piece}")
        numbers.extend(range(start, end + 1))
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"Repeated reference in one citation cluster: {text}")
    return numbers


def prepare(markdown: str, audit_data: dict) -> tuple[str, dict, list[dict]]:
    heading = re.search(r"^#{1,6}\s+(?:参考文献|References)\s*$", markdown, re.M | re.I)
    if not heading:
        raise ValueError("Missing references heading.")
    tail = markdown[heading.end():]
    if re.search(r"^#{1,6}\s+", tail, re.M):
        raise ValueError("References must be the final section; later headings will not be discarded.")
    bibliography_lines = [line.strip() for line in tail.splitlines() if line.strip()]
    if any(not re.match(r"^\[\d+\]\s+", line) for line in bibliography_lines):
        raise ValueError("Unsupported multiline reference list; no content was discarded.")
    refs = parse_references(markdown)
    records = {r["number"]: r for r in audit_data["references"]}
    if len(records) != len(audit_data["references"]):
        raise ValueError("Duplicate reference number in mapping.")
    if set(records) != {ref["number"] for ref in refs}:
        raise ValueError("Audit reference numbers differ from the current bibliography.")
    for ref in refs:
        record = records.get(ref["number"])
        if (
            not record
            or record.get("status") != "matched"
            or not record.get("citekey")
            or ref["raw"] != record["raw"]
        ):
            raise ValueError(f"Reference [{ref['number']}] has no current, unique audited citekey.")
    body = markdown[: heading.start()]
    protected = [m.span() for m in PROTECTED.finditer(body)]
    groups: list[dict] = []
    order: list[int] = []

    def replace(match: re.Match[str]) -> str:
        if any(start <= match.start() < end for start, end in protected):
            return match[0]
        numbers = expand_numbers(match[1])
        if any(n not in records for n in numbers):
            raise ValueError(f"Citation {match[0]} names an absent reference.")
        keys = [records[n]["citekey"] for n in numbers]
        for n in numbers:
            if n not in order:
                order.append(n)
        groups.append(
            {
                "original": match[0],
                "numbers": numbers,
                "citekeys": keys,
                "line": body.count("\n", 0, match.start()) + 1,
            }
        )
        return "[" + "; ".join("@" + k for k in keys) + "]"

    converted = CITATION.sub(replace, body)
    if not groups:
        raise ValueError("No numbered citations found.")
    if len({records[n]["citekey"] for n in order}) != len(order):
        raise ValueError("Different reference numbers share the same citekey.")
    unused = sorted(set(r["number"] for r in refs) - set(order))
    if unused:
        raise ValueError(f"Uncited bibliography entries require an explicit decision: {unused}")
    report = {
        "citation_groups": len(groups),
        "unique_cited_references": len(order),
        "groups": groups,
        "numbering": [
            {"original": n, "generated": i, "citekey": records[n]["citekey"]}
            for i, n in enumerate(order, 1)
        ],
        "warnings": [
            {"number": n, "warnings": records[n]["warnings"]}
            for n in order
            if records[n].get("warnings")
        ],
    }
    items: list[dict] = []
    for n in order:
        item = records[n].get("item_data")
        if not isinstance(item, dict) or not records[n].get("uri"):
            raise ValueError(f"Reference [{n}] has no CSL metadata or audited Zotero URI.")
        items.append(
            {
                **item,
                "id": records[n]["citekey"],
                "custom": {**item.get("custom", {}), "zotero_uri": records[n]["uri"]},
            }
        )
    return converted.rstrip() + "\n", report, items


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--mapping", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--force", action="store_true", help="Overwrite existing output files")
    args = p.parse_args(argv)
    paths = [
        args.output,
        args.output.with_suffix(".citation-map.json"),
        args.output.with_suffix(".csl.json"),
    ]
    if not args.force and any(path.exists() for path in paths):
        p.error("An output already exists; choose a fresh name or pass --force.")
    text, report, items = prepare(
        args.source.read_text(encoding="utf-8"),
        json.loads(args.mapping.read_text(encoding="utf-8")),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    paths[0].write_text(text, encoding="utf-8")
    paths[1].write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    paths[2].write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "citation_groups": len(report["groups"]),
                "references": len(items),
                "output": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
