"""Zero-dependency BibTeX key scanner for Butterpaper bibliography verification."""
from __future__ import annotations

from pathlib import Path

META_ENTRY_TYPES = {"comment", "preamble", "string"}


def _advance_entry_body(text: str, open_pos: int, open_char: str) -> int:
    """Return index immediately after the matching closing brace/paren of a BibTeX entry."""
    close_char = "}" if open_char == "{" else ")"
    depth = 1
    in_quote = False
    i = open_pos + 1
    n = len(text)
    while i < n and depth > 0:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if in_quote:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch == '"' and depth == 1:
                in_quote = False
            i += 1
            continue
        if ch == '"' and depth == 1:
            in_quote = True
        elif ch == open_char:
            depth += 1
        elif ch == close_char:
            depth -= 1
        elif open_char == "(" and ch == "{":
            depth += 1
        elif open_char == "(" and ch == "}" and depth > 1:
            depth -= 1
        i += 1
    return i


def parse_bibtex_keys(text: str, *, source_name: str = "<memory>") -> dict[str, object]:
    """Parse BibTeX citekeys, duplicate keys, and case conflicts with zero third-party deps."""
    n = len(text)
    i = 0
    entries: list[dict[str, object]] = []
    occurrences: dict[str, list[dict[str, object]]] = {}
    order: list[str] = []

    while i < n:
        at_pos = text.find("@", i)
        if at_pos < 0:
            break
        pos = at_pos + 1
        while pos < n and text[pos].isalpha():
            pos += 1
        if pos == at_pos + 1:
            i = at_pos + 1
            continue
        etype = text[at_pos + 1 : pos].lower()

        probe = pos
        while probe < n and text[probe].isspace():
            probe += 1

        if probe >= n or text[probe] not in {"{", "("}:
            # Treat bare @comment or stray @ outside entries as non-entry text
            i = probe
            continue

        open_char = text[probe]
        end_pos = _advance_entry_body(text, probe, open_char)
        if etype in META_ENTRY_TYPES:
            i = end_pos
            continue

        line_no = text.count("\n", 0, at_pos) + 1
        body_slice = text[probe + 1 : max(probe + 1, end_pos - 1)]
        comma_idx = body_slice.find(",")
        raw_key = body_slice[:comma_idx] if comma_idx >= 0 else body_slice
        citekey = raw_key.strip()
        if citekey:
            record = {
                "citekey": citekey,
                "entry_type": etype,
                "line": line_no,
                "file": source_name,
            }
            entries.append(record)
            if citekey not in occurrences:
                order.append(citekey)
                occurrences[citekey] = []
            occurrences[citekey].append(record)
        i = end_pos

    duplicate_keys = [
        {
            "citekey": key,
            "count": len(recs),
            "locations": [{"file": r["file"], "line": r["line"]} for r in recs],
        }
        for key, recs in occurrences.items()
        if len(recs) > 1
    ]

    by_lower: dict[str, list[str]] = {}
    for key in order:
        by_lower.setdefault(key.lower(), []).append(key)
    case_conflicts = [
        {"canonical": low, "variants": variants}
        for low, variants in by_lower.items()
        if len(variants) > 1
    ]

    return {
        "keys": order,
        "total_entries": len(entries),
        "entries": entries,
        "duplicate_keys": duplicate_keys,
        "case_conflicts": case_conflicts,
    }


def load_bibtex_files(paths: list[Path]) -> dict[str, object]:
    """Parse and combine one or more .bib files, tracking cross-file duplicates and case conflicts."""
    all_entries: list[dict[str, object]] = []
    occurrences: dict[str, list[dict[str, object]]] = {}
    order: list[str] = []

    for path in paths:
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise ValueError(f"Bibliography file does not exist: {resolved}")
        parsed = parse_bibtex_keys(
            resolved.read_text(encoding="utf-8"),
            source_name=resolved.name,
        )
        for rec in parsed["entries"]:
            all_entries.append(rec)
            key = str(rec["citekey"])
            if key not in occurrences:
                order.append(key)
                occurrences[key] = []
            occurrences[key].append(rec)

    duplicate_keys = [
        {
            "citekey": key,
            "count": len(recs),
            "locations": [{"file": r["file"], "line": r["line"]} for r in recs],
        }
        for key, recs in occurrences.items()
        if len(recs) > 1
    ]

    by_lower: dict[str, list[str]] = {}
    for key in order:
        by_lower.setdefault(key.lower(), []).append(key)
    case_conflicts = [
        {"canonical": low, "variants": variants}
        for low, variants in by_lower.items()
        if len(variants) > 1
    ]

    return {
        "files": [str(p.expanduser().resolve()) for p in paths],
        "keys": order,
        "total_entries": len(all_entries),
        "entries": all_entries,
        "duplicate_keys": duplicate_keys,
        "case_conflicts": case_conflicts,
    }
