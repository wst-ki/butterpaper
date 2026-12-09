"""Extract Obsidian inline figures (![[...]] / ![](...)) and inline bilingual table captions.

Produces metadata dictionaries identical to figure/table manifests so the exact same Word
SEQ/REF cross-reference engine handles both manifest-driven and inline Obsidian manuscripts.
"""
from __future__ import annotations

import re
from pathlib import Path

from butterpaper.chapters import resolve_obsidian_attachment

WIKILINK_LINE_RE = re.compile(
    r"^\s*!\[\[(?P<target>[^\]|\n]+?)(?:\|(?P<size>[^\]\n]+?))?\]\]\s*$"
)
STD_IMG_LINE_RE = re.compile(
    r"^\s*!\[(?P<alt>[^\]\n]*)\]\((?P<target>[^)\n]+?)\)(?:\s*\{(?P<attrs>[^}\n]*)\})?\s*$"
)

ZH_FIG_CAPTION_RE = re.compile(
    r"^\s*(?P<label>图)\s*(?P<num>[1-9]\d*)(?:\s*[:：.]\s*|\s+)(?P<cap>.+?)\s*$"
)
EN_FIG_CAPTION_RE = re.compile(
    r"^\s*(?P<label>Fig\.|Figure)\s*(?P<num>[1-9]\d*)(?:\s*[:：.]\s*|\s+)(?P<cap>.+?)\s*$"
)

ZH_TBL_CAPTION_RE = re.compile(
    r"^\s*(?:Table\s*:\s*|:\s*)?(?P<label>表)\s*(?P<num>[1-9]\d*)(?:\s*[:：.]\s*|\s+)(?P<cap>.+?)\s*$"
)
EN_TBL_CAPTION_RE = re.compile(
    r"^\s*(?:Table\s*:\s*|:\s*)?(?P<label>Table|Tab\.)\s*(?P<num>[1-9]\d*)(?:\s*[:：.]\s*|\s+)(?P<cap>.+?)\s*$"
)
PIPE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$")
PIPE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")


def _parse_width_mm(raw_size: str | None, text_width_mm: float) -> float:
    if not raw_size:
        return text_width_mm
    token = raw_size.strip()
    m_attr = re.search(r"width\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*(mm|cm|in|px)?", token, re.I)
    if m_attr:
        val = float(m_attr.group(1))
        unit = (m_attr.group(2) or "mm").lower()
    else:
        m_plain = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(mm|cm|in|px)?", token, re.I)
        if not m_plain:
            return text_width_mm
        val = float(m_plain.group(1))
        # Obsidian wikilink `![[img.png|500]]` uses pixels when no unit is given.
        unit = (m_plain.group(2) or "px").lower()
    if val <= 0:
        return text_width_mm
    if unit == "cm":
        mm = val * 10.0
    elif unit == "in":
        mm = val * 25.4
    elif unit == "px":
        mm = val * 25.4 / 96.0
    else:
        mm = val
    return min(mm, text_width_mm)


def _match_fig_caption(text: str) -> tuple[str, int, str, bool] | None:
    """Return (label, number, caption_text, is_english) if text is a numbered figure caption."""
    m_zh = ZH_FIG_CAPTION_RE.fullmatch(text)
    if m_zh:
        return m_zh.group("label"), int(m_zh.group("num")), m_zh.group("cap").strip(), False
    m_en = EN_FIG_CAPTION_RE.fullmatch(text)
    if m_en:
        return m_en.group("label"), int(m_en.group("num")), m_en.group("cap").strip(), True
    return None


def _is_protected_line_map(lines: list[str]) -> list[bool]:
    """Return per-line boolean mask: True inside fenced code blocks or standalone $$ math blocks."""
    protected = [False] * len(lines)
    fence: tuple[str, int] | None = None
    in_math = False
    for idx, line in enumerate(lines):
        if not in_math:
            fm = re.match(r"^\s*(`{3,}|~{3,})", line)
            if fm:
                marker = fm.group(1)
                if fence is None:
                    fence = (marker[0], len(marker))
                    protected[idx] = True
                    continue
                if marker[0] == fence[0] and len(marker) >= fence[1]:
                    protected[idx] = True
                    fence = None
                    continue
        if fence is not None:
            protected[idx] = True
            continue
        if line.strip() == "$$":
            protected[idx] = True
            in_math = not in_math
            continue
        if in_math:
            protected[idx] = True
    return protected


def extract_inline_figures(
    markdown: str,
    source_dir: Path,
    text_width_mm: float,
    reserved_numbers: set[int] | None = None,
    extra_asset_dirs: list[Path] | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Convert inline Obsidian/Markdown numbered figures into DOCX_FIGURE_CAPTION_N markers.

    Also resolves unnumbered Obsidian `![[image.png]]` links into standard Markdown images so
    Pandoc renders them properly instead of emitting literal brackets.
    """
    lines = markdown.splitlines()
    protected = _is_protected_line_map(lines)
    out: list[str] = []
    figures: list[dict[str, object]] = []
    seen_numbers: set[int] = set(reserved_numbers or ())

    i = 0
    total = len(lines)
    while i < total:
        if protected[i]:
            out.append(lines[i])
            i += 1
            continue

        line = lines[i]
        m_wiki = WIKILINK_LINE_RE.fullmatch(line)
        m_std = None if m_wiki else STD_IMG_LINE_RE.fullmatch(line)
        if not m_wiki and not m_std:
            out.append(line)
            i += 1
            continue

        # Ignore images already converted to internal manifest markers or remote URLs
        if m_std:
            alt = m_std.group("alt").strip()
            target = m_std.group("target").strip()
            if alt.startswith("DOCX_FIGURE_CAPTION_") or re.match(r"^(?:https?://|data:)", target, re.I):
                out.append(line)
                i += 1
                continue
            target_clean = target.split()[0].strip("<>")
            size_hint = m_std.group("attrs")
        else:
            alt = ""
            target_clean = m_wiki.group("target").strip()
            size_hint = m_wiki.group("size")

        width_mm = _parse_width_mm(size_hint, text_width_mm)
        cap_info = _match_fig_caption(alt) if alt else None
        consumed_until = i

        # If alt text is not a numbered caption, inspect the immediately following line (allowing 0 or 1 blank line)
        if cap_info is None:
            probe = i + 1
            if probe < total and not protected[probe] and not lines[probe].strip():
                probe += 1
            if probe < total and not protected[probe]:
                candidate = _match_fig_caption(lines[probe])
                # Avoid mistaking multi-sentence prose for a caption unless it's immediately after the image
                if candidate is not None:
                    cap_info = candidate
                    consumed_until = probe

        resolved_path = resolve_obsidian_attachment(
            target_clean, source_dir, source_dir, extra_asset_dirs
        )

        if cap_info is None:
            # Unnumbered image: convert Obsidian wikilink to standard Markdown so Pandoc embeds it.
            if m_wiki:
                out.append(f"![]({resolved_path.as_posix()}){{width={width_mm:g}mm}}")
            else:
                out.append(line)
            i += 1
            continue

        label, number, caption_text, is_en_primary = cap_info
        if number in seen_numbers:
            raise ValueError(f"Duplicate figure number {number} between inline figures and/or manifest.")
        seen_numbers.add(number)

        # Look for optional bilingual English caption on the very next non-empty line
        title_en: str | None = None
        en_label = "Fig."
        next_idx = consumed_until + 1
        if not is_en_primary and next_idx < total and not protected[next_idx]:
            m_en = EN_FIG_CAPTION_RE.fullmatch(lines[next_idx])
            if m_en and int(m_en.group("num")) == number:
                en_label = m_en.group("label")
                title_en = m_en.group("cap").strip()
                consumed_until = next_idx

        figures.append(
            {
                "number": number,
                "image": resolved_path,
                "caption": caption_text,
                "title_en": title_en,
                "width_mm": width_mm,
                "reference_prefixes": ["图", "Fig.", "Figure"],
                "caption_label": label,
                "english_caption_label": en_label,
                "sequence": "Figure",
            }
        )

        # Ensure blank lines around the Pandoc captioned figure block
        if out and out[-1].strip():
            out.append("")
        out.append(f"![DOCX_FIGURE_CAPTION_{number}]({resolved_path.as_posix()}){{width={width_mm:g}mm}}")
        if consumed_until + 1 < total and lines[consumed_until + 1].strip():
            out.append("")
        i = consumed_until + 1

    figures.sort(key=lambda item: int(item["number"]))
    suffix = "\n" if markdown.endswith("\n") else ""
    return "\n".join(out) + suffix, figures


def extract_inline_tables(
    markdown: str,
    reserved_numbers: set[int] | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Detect numbered table captions placed directly above Markdown pipe tables.

    Supported forms directly above a pipe table (with optional blank line between caption and table):
        表1 核心指标对比
        Table 1. Comparison of core indicators
    or with Pandoc `Table:` prefix:
        Table: 表1 核心指标对比
    """
    lines = markdown.splitlines()
    protected = _is_protected_line_map(lines)
    seen_numbers: set[int] = set(reserved_numbers or ())
    tables: list[dict[str, object]] = []
    # Map line index to replacement actions
    replacements: dict[int, list[str]] = {}
    skip_lines: set[int] = set()

    for idx in range(len(lines) - 1):
        if protected[idx] or protected[idx + 1]:
            continue
        if not (PIPE_ROW_RE.match(lines[idx]) and PIPE_SEP_RE.match(lines[idx + 1])):
            continue

        # Walk back at most one blank line to inspect caption line(s) right above the pipe table
        end_cap = idx - 1
        while end_cap >= 0 and not lines[end_cap].strip():
            if idx - end_cap > 2:
                end_cap = -1
                break
            end_cap -= 1
        if end_cap < 0 or protected[end_cap]:
            continue
        # Already handled by explicit [table:N] or manifest marker
        if "DOCX_TABLE_CAPTION_" in lines[end_cap] or "[table:" in lines[end_cap]:
            continue

        m_zh_end = ZH_TBL_CAPTION_RE.fullmatch(lines[end_cap])
        m_en_end = None if m_zh_end else EN_TBL_CAPTION_RE.fullmatch(lines[end_cap])
        if not m_zh_end and not m_en_end:
            continue

        start_cap = end_cap
        title_en: str | None = None
        en_label = "Table"

        if m_en_end:
            # Check if the immediately preceding line is the paired Chinese table caption with the same number
            prev_idx = end_cap - 1
            m_zh_prev = (
                ZH_TBL_CAPTION_RE.fullmatch(lines[prev_idx])
                if prev_idx >= 0 and not protected[prev_idx]
                else None
            )
            if m_zh_prev and int(m_zh_prev.group("num")) == int(m_en_end.group("num")):
                start_cap = prev_idx
                number = int(m_zh_prev.group("num"))
                caption_label = m_zh_prev.group("label")
                caption_text = m_zh_prev.group("cap").strip()
                en_label = m_en_end.group("label")
                title_en = m_en_end.group("cap").strip()
            else:
                number = int(m_en_end.group("num"))
                caption_label = m_en_end.group("label")
                caption_text = m_en_end.group("cap").strip()
        else:
            number = int(m_zh_end.group("num"))
            caption_label = m_zh_end.group("label")
            caption_text = m_zh_end.group("cap").strip()

        if number in seen_numbers:
            raise ValueError(f"Duplicate table number {number} between inline tables and/or manifest.")
        seen_numbers.add(number)

        tables.append(
            {
                "number": number,
                "caption": caption_text,
                "title_en": title_en,
                "reference_prefixes": ["表", "Table", "Tab."],
                "caption_label": caption_label,
                "english_caption_label": en_label,
                "sequence": "Table",
            }
        )

        # Replace caption lines + any intermediate blank lines before pipe table with `Table: DOCX_TABLE_CAPTION_N\n`
        replacements[start_cap] = [f"Table: DOCX_TABLE_CAPTION_{number}", ""]
        for drop in range(start_cap + 1, idx):
            skip_lines.add(drop)

    if not tables:
        return markdown, []

    out: list[str] = []
    for idx, line in enumerate(lines):
        if idx in skip_lines:
            continue
        if idx in replacements:
            out.extend(replacements[idx])
        else:
            out.append(line)

    tables.sort(key=lambda item: int(item["number"]))
    suffix = "\n" if markdown.endswith("\n") else ""
    return "\n".join(out) + suffix, tables
