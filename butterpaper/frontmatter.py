"""Zero-dependency YAML Front Matter parser for Butterpaper Markdown manuscripts.

Supports both Obsidian-friendly flat `bp_*` properties and nested `butterpaper:` mappings:

    ---
    title: My Paper
    bp_profile: academic-zh
    bp_mode: live
    bp_zotero_style: butterpaper-gbt7714-numeric-superscript
    bp_figure_manifest: figures.json
    bp_table_manifest: tables.json
    bp_output: outputs/my-paper.docx
    ---
"""
from __future__ import annotations

import json
import re
from pathlib import Path

KNOWN_BP_KEYS = {
    "profile",
    "reference_doc",
    "mode",
    "output",
    "chapters",
    "literature_matrix",
    "bibliography",
    "bib_dir",
    "csl",
    "asset_dirs",
    "auto_refs",
    "figure_manifest",
    "table_manifest",
    "zotero_style",
    "zotero_filter",
    "zotero_items",
    "zotero_live_backend",
    "zotero_cache",
    "zotero_cache_csl",
    "zotero_cache_items",
    "zotero_collection",
    "toc",
    "toc_depth",
    "number_sections",
    "force",
}

PATH_KEYS = {
    "reference_doc",
    "output",
    "bib_dir",
    "literature_matrix",
    "csl",
    "figure_manifest",
    "table_manifest",
    "zotero_filter",
    "zotero_items",
    "zotero_cache_csl",
    "zotero_cache_items",
}


def _strip_inline_comment(value: str) -> str:
    """Strip unquoted `# ...` YAML comments."""
    in_single = False
    in_double = False
    for index, ch in enumerate(value):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single and (index == 0 or value[index - 1] != "\\"):
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if index == 0 or value[index - 1].isspace():
                return value[:index].rstrip()
    return value.rstrip()


def _parse_scalar(raw: str):
    text = _strip_inline_comment(raw.strip())
    if not text or text in {"~", "null", "Null", "NULL"}:
        return None
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text[1:-1]
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_flow_list(inner)]
    lower = text.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _split_flow_list(inner: str) -> list[str]:
    items: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    for index, ch in enumerate(inner):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single and (index == 0 or inner[index - 1] != "\\"):
            in_double = not in_double
        if ch == "," and not in_single and not in_double:
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        items.append("".join(buf).strip())
    return items


def extract_frontmatter_lines(markdown: str) -> list[str] | None:
    """Return raw lines inside a leading `--- ... ---` (or `...`) YAML block, if present."""
    lines = markdown.splitlines()
    if not lines:
        return None
    first = lines[0].lstrip("\ufeff").strip()
    if first != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            return lines[1:index]
    return None


def parse_frontmatter(markdown: str) -> dict[str, object]:
    """Parse top-level YAML scalars, simple lists, and one-level nested mappings (zero third-party deps)."""
    lines = extract_frontmatter_lines(markdown)
    if not lines:
        return {}

    result: dict[str, object] = {}
    i = 0
    total = len(lines)
    while i < total:
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent != 0:
            i += 1
            continue
        match = re.match(r"^([A-Za-z0-9_-]+)\s*:(.*)$", line)
        if not match:
            i += 1
            continue
        key, rest = match.group(1), match.group(2).strip()
        rest_clean = _strip_inline_comment(rest)
        if rest_clean:
            result[key] = _parse_scalar(rest_clean)
            i += 1
            continue

        # Block value (list or nested mapping)
        i += 1
        block_lines: list[str] = []
        while i < total:
            nxt = lines[i]
            nxt_stripped = nxt.strip()
            if not nxt_stripped or nxt_stripped.startswith("#"):
                i += 1
                continue
            nxt_indent = len(nxt) - len(nxt.lstrip(" "))
            if nxt_indent == 0:
                break
            block_lines.append(nxt)
            i += 1

        if not block_lines:
            result[key] = None
            continue

        first_content = block_lines[0].lstrip(" ")
        if first_content.startswith("- "):
            items: list[object] = []
            for bl in block_lines:
                c = bl.lstrip(" ")
                if c.startswith("- "):
                    items.append(_parse_scalar(c[2:]))
            result[key] = items
        else:
            nested: dict[str, object] = {}
            j = 0
            while j < len(block_lines):
                bl = block_lines[j]
                b_indent = len(bl) - len(bl.lstrip(" "))
                m2 = re.match(r"^\s+([A-Za-z0-9_-]+)\s*:(.*)$", bl)
                if not m2:
                    j += 1
                    continue
                sub_key, sub_rest = m2.group(1), _strip_inline_comment(m2.group(2).strip())
                if sub_rest:
                    nested[sub_key] = _parse_scalar(sub_rest)
                    j += 1
                else:
                    j += 1
                    sub_items: list[object] = []
                    while j < len(block_lines):
                        sbl = block_lines[j]
                        sb_indent = len(sbl) - len(sbl.lstrip(" "))
                        if sb_indent <= b_indent:
                            break
                        sc = sbl.lstrip(" ")
                        if sc.startswith("- "):
                            sub_items.append(_parse_scalar(sc[2:]))
                        j += 1
                    nested[sub_key] = sub_items if sub_items else None
            result[key] = nested
    return result


def load_butterpaper_config(markdown: str, source_dir: Path | None = None) -> dict[str, object]:
    """Extract normalized Butterpaper config from Markdown YAML Front Matter.

    Supports both flat `bp_<key>` (preferred for Obsidian Properties UI) and nested `butterpaper:`.
    If both are present for the same key, flat `bp_<key>` takes precedence.
    Relative paths are resolved against `source_dir` (the Markdown file's directory).
    """
    meta = parse_frontmatter(markdown)
    config: dict[str, object] = {}

    nested = meta.get("butterpaper")
    if isinstance(nested, dict):
        for raw_key, value in nested.items():
            norm = raw_key.replace("-", "_")
            if norm in KNOWN_BP_KEYS and value is not None:
                config[norm] = value

    for raw_key, value in meta.items():
        if raw_key.startswith("bp_") or raw_key.startswith("bp-"):
            norm = raw_key[3:].replace("-", "_")
            if norm in KNOWN_BP_KEYS and value is not None:
                config[norm] = value

    # Normalize special fields
    if "mode" in config:
        mode = str(config["mode"]).strip().lower()
        if mode not in {"plain", "static", "live", "restore"}:
            raise ValueError(
                f"Invalid Butterpaper YAML mode {config['mode']!r}; expected one of: plain, static, live, restore."
            )
        config["mode"] = mode

    if "zotero_collection" in config:
        col = config["zotero_collection"]
        if isinstance(col, str):
            config["zotero_collection"] = [col]
        elif isinstance(col, list):
            config["zotero_collection"] = [str(item) for item in col if item is not None and str(item).strip()]
        else:
            raise ValueError("bp_zotero_collection must be a string or list of collection paths.")

    if "zotero_live_backend" in config:
        backend = str(config["zotero_live_backend"]).strip().lower()
        if backend not in {"auto", "manifest", "bbt"}:
            raise ValueError(
                f"Invalid bp_zotero_live_backend {config['zotero_live_backend']!r}; expected one of: auto, manifest, bbt."
            )
        config["zotero_live_backend"] = backend

    if "toc_depth" in config:
        depth = config["toc_depth"]
        if not isinstance(depth, int) or isinstance(depth, bool) or not (1 <= depth <= 6):
            raise ValueError("bp_toc_depth must be an integer between 1 and 6.")

    for bool_key in ("toc", "number_sections", "force", "auto_refs", "zotero_cache"):
        if bool_key in config and not isinstance(config[bool_key], bool):
            raise ValueError(f"bp_{bool_key} must be a boolean (true/false).")

    for list_key in ("chapters", "bibliography", "asset_dirs"):
        if list_key not in config:
            continue
        raw_items = config[list_key]
        if isinstance(raw_items, str):
            raw_items = [raw_items]
        if not isinstance(raw_items, list) or not raw_items or not all(
            isinstance(item, str) and item.strip() for item in raw_items
        ):
            raise ValueError(f"bp_{list_key} must be a non-empty path or list of paths.")
        if source_dir is not None:
            resolved_items: list[Path] = []
            for item in raw_items:
                candidate = Path(item.strip()).expanduser()
                if not candidate.is_absolute():
                    candidate = (source_dir / candidate).resolve()
                resolved_items.append(candidate)
            config[list_key] = resolved_items
        else:
            config[list_key] = [item.strip() for item in raw_items]

    if source_dir is not None:
        from butterpaper.profiles import DEFAULT_CSL_PATH

        for path_key in PATH_KEYS:
            if path_key not in config:
                continue
            raw_val = config[path_key]
            if not isinstance(raw_val, str) or not raw_val.strip():
                raise ValueError(f"bp_{path_key} must be a non-empty path string.")
            val = raw_val.strip()
            if path_key in {"zotero_cache_csl", "csl"} and val.lower() == "builtin":
                config[path_key] = DEFAULT_CSL_PATH.resolve()
                continue
            candidate = Path(val).expanduser()
            if not candidate.is_absolute():
                candidate = (source_dir / candidate).resolve()
            config[path_key] = candidate

    return config
