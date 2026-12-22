"""Zero-dependency BibTeX key scanner and entry parser for Butterpaper."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

META_ENTRY_TYPES = {"comment", "preamble", "string"}

_MONTH_MACROS = {
    "jan": "01",
    "feb": "02",
    "mar": "03",
    "apr": "04",
    "may": "05",
    "jun": "06",
    "jul": "07",
    "aug": "08",
    "sep": "09",
    "oct": "10",
    "nov": "11",
    "dec": "12",
}

_TEX_ACCENTS = {
    "'": "\u0301",
    '"': "\u0308",
    "^": "\u0302",
    "~": "\u0303",
    "`": "\u0300",
    "c": "\u0327",
    "v": "\u030c",
    "=": "\u0304",
}

_TEX_ACCENT_RE = re.compile(r'\\(["`~^=\']|[cv](?=\{))\{?([A-Za-z])\}?')
_TEX_STYLE_CMD_RE = re.compile(
    r"\\(?:textit|emph|textrm|textbf|mathrm|textsuperscript|textsubscript|url)(?=\{)"
)
_TEX_ESCAPE_RE = re.compile(r"\\([#$%&_{}])")
_UNESCAPED_BRACE_RE = re.compile(r"(?<!\\)[{}]")
_DOI_EXTRACT_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+", re.I)
_YEAR_RE = re.compile(r"(?<!\d)((?:18|19|20)\d{2})(?!\d)")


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


def clean_bibtex_value(value: str) -> str:
    """Strip common TeX accents, wrappers, braces, and redundant whitespace from a BibTeX value."""
    text = _TEX_ACCENT_RE.sub(
        lambda m: unicodedata.normalize("NFC", m.group(2) + _TEX_ACCENTS[m.group(1)]),
        value,
    )
    text = _TEX_STYLE_CMD_RE.sub("", text)
    text = text.replace(r"\textless", "<").replace(r"\textgreater", ">")
    text = _UNESCAPED_BRACE_RE.sub("", text)
    text = _TEX_ESCAPE_RE.sub(r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _read_braced_value(text: str, pos: int) -> tuple[str, int]:
    """Read a `{...}` group starting at `pos` (pointing to `{`) and return `(inner, next_pos)`."""
    depth = 1
    i = pos + 1
    n = len(text)
    while i < n and depth > 0:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    end = i - 1 if depth == 0 else n
    return text[pos + 1 : end], i


def _read_quoted_value(text: str, pos: int) -> tuple[str, int]:
    """Read a `"..."` group starting at `pos` (pointing to `"`), respecting nested braces."""
    depth = 0
    i = pos + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
        elif ch == '"' and depth == 0:
            return text[pos + 1 : i], i + 1
        i += 1
    return text[pos + 1 : n], n


def _parse_bibtex_fields(body_after_key: str, string_macros: dict[str, str]) -> dict[str, str]:
    """Parse `field = value` pairs (supporting braces, quotes, bare tokens, and `#` concatenation)."""
    fields: dict[str, str] = {}
    i = 0
    n = len(body_after_key)
    while i < n:
        while i < n and (body_after_key[i].isspace() or body_after_key[i] == ","):
            i += 1
        if i >= n:
            break
        name_start = i
        while i < n and (body_after_key[i].isalnum() or body_after_key[i] in "_-.:+"):
            i += 1
        field_name = body_after_key[name_start:i].strip().lower()
        while i < n and body_after_key[i].isspace():
            i += 1
        if not field_name or i >= n or body_after_key[i] != "=":
            # Skip malformed fragment up to next comma
            comma = body_after_key.find(",", i)
            i = comma + 1 if comma >= 0 else n
            continue
        i += 1  # skip '='

        parts: list[str] = []
        while i < n:
            while i < n and body_after_key[i].isspace():
                i += 1
            if i >= n or body_after_key[i] == ",":
                break
            ch = body_after_key[i]
            if ch == "{":
                seg, i = _read_braced_value(body_after_key, i)
                parts.append(seg)
            elif ch == '"':
                seg, i = _read_quoted_value(body_after_key, i)
                parts.append(seg)
            else:
                tok_start = i
                while i < n and not body_after_key[i].isspace() and body_after_key[i] not in ",#":
                    i += 1
                token = body_after_key[tok_start:i]
                low_tok = token.lower()
                if low_tok in string_macros:
                    parts.append(string_macros[low_tok])
                elif low_tok in _MONTH_MACROS:
                    parts.append(_MONTH_MACROS[low_tok])
                else:
                    parts.append(token)
            while i < n and body_after_key[i].isspace():
                i += 1
            if i < n and body_after_key[i] == "#":
                i += 1
                continue
            break

        if field_name not in fields:
            fields[field_name] = "".join(parts)
        while i < n and body_after_key[i] != ",":
            i += 1
        if i < n and body_after_key[i] == ",":
            i += 1
    return fields


def _extract_primary_doi(raw_doi: str) -> str:
    text = clean_bibtex_value(raw_doi)
    if not text:
        return ""
    match = _DOI_EXTRACT_RE.search(text)
    if match:
        return match.group(0).rstrip(".。;,，；)]】 ").lower()
    return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.I).rstrip(".。;,，； ").lower()


def parse_bibtex_entries(text: str, *, source_name: str = "<memory>") -> list[dict[str, object]]:
    """Parse BibTeX entries with cleaned metadata fields and verbatim `raw` source text."""
    n = len(text)
    i = 0
    string_macros: dict[str, str] = {}
    entries: list[dict[str, object]] = []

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
            i = probe
            continue

        open_char = text[probe]
        end_pos = _advance_entry_body(text, probe, open_char)
        body_slice = text[probe + 1 : max(probe + 1, end_pos - 1)]

        if etype == "string":
            parsed_macro = _parse_bibtex_fields(body_slice, string_macros)
            for mk, mv in parsed_macro.items():
                string_macros[mk] = mv
            i = end_pos
            continue
        if etype in META_ENTRY_TYPES:
            i = end_pos
            continue

        comma_idx = body_slice.find(",")
        if comma_idx < 0:
            citekey = body_slice.strip()
            body_after_key = ""
        else:
            citekey = body_slice[:comma_idx].strip()
            body_after_key = body_slice[comma_idx + 1 :]
        if not citekey:
            i = end_pos
            continue

        raw_fields = _parse_bibtex_fields(body_after_key, string_macros)
        cleaned_fields = {k: clean_bibtex_value(v) for k, v in raw_fields.items()}
        line_no = text.count("\n", 0, at_pos) + 1
        date_text = cleaned_fields.get("year") or cleaned_fields.get("date") or ""
        year_match = _YEAR_RE.search(date_text)
        entries.append(
            {
                "citekey": citekey,
                "entry_type": etype,
                "line": line_no,
                "file": source_name,
                "raw": text[at_pos:end_pos].strip(),
                "fields": cleaned_fields,
                "title": cleaned_fields.get("title", ""),
                "doi": _extract_primary_doi(raw_fields.get("doi", "")),
                "year": year_match.group(1) if year_match else "",
                "author": cleaned_fields.get("author", ""),
                "url": raw_fields.get("url", "").strip(),
                "extra": cleaned_fields.get("extra", ""),
                "note": cleaned_fields.get("note", ""),
                "isbn": cleaned_fields.get("isbn", ""),
                "issn": cleaned_fields.get("issn", ""),
                "journal": (
                    cleaned_fields.get("journal")
                    or cleaned_fields.get("journaltitle")
                    or cleaned_fields.get("booktitle")
                    or ""
                ),
            }
        )
        i = end_pos

    return entries


def load_bibtex_entries(paths: list[Path]) -> list[dict[str, object]]:
    """Load and concatenate parsed BibTeX entries from one or more UTF-8/UTF-8-SIG files."""
    combined: list[dict[str, object]] = []
    for path in paths:
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise ValueError(f"Bibliography file does not exist: {resolved}")
        text = resolved.read_text(encoding="utf-8-sig")
        combined.extend(parse_bibtex_entries(text, source_name=resolved.name))
    return combined
