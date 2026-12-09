"""Multi-chapter Markdown assembly for Obsidian paper folders."""
from __future__ import annotations

import re
from pathlib import Path

WIKILINK_IMG_RE = re.compile(r"!\[\[([^\]|\n]+)(\|[^\]\n]*)?\]\]")
STD_IMG_RE = re.compile(r"!\[([^\]\n]*)\]\(([^)\n]+)\)")


def split_frontmatter(markdown: str) -> tuple[str, str]:
    """Split a Markdown document into (raw_frontmatter_with_delimiters, body)."""
    lines = markdown.splitlines(keepends=True)
    if not lines:
        return "", ""
    first = lines[0].lstrip("\ufeff").strip()
    if first != "---":
        return "", markdown
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            return "".join(lines[: index + 1]), "".join(lines[index + 1 :])
    return "", markdown


def resolve_obsidian_attachment(
    raw_target: str,
    chapter_dir: Path,
    project_root: Path,
    extra_asset_dirs: list[Path] | None = None,
) -> Path:
    """Resolve an Obsidian image path or short filename unambiguously."""
    cleaned = raw_target.strip().strip("<>").strip()
    candidate = Path(cleaned).expanduser()
    if candidate.is_absolute():
        if candidate.is_file():
            return candidate.resolve()
        raise ValueError(f"Image file does not exist: {candidate}")

    # Direct relative checks first: chapter dir, project root, common asset subdirs, then bp_asset_dirs
    direct_candidates = [
        chapter_dir / candidate,
        project_root / candidate,
        chapter_dir / "assets" / candidate,
        project_root / "assets" / candidate,
        project_root / "figures" / candidate,
        project_root / "images" / candidate,
        *[asset_dir / candidate for asset_dir in (extra_asset_dirs or ())],
    ]
    for path in direct_candidates:
        if path.is_file():
            return path.resolve()

    # Obsidian short filename fallback inside project_root, then configured extra_asset_dirs
    if len(candidate.parts) == 1:
        hits = sorted(
            {
                p.resolve()
                for p in project_root.rglob(candidate.name)
                if p.is_file() and ".git" not in p.parts
            }
        )
        if not hits and extra_asset_dirs:
            hits = sorted(
                {
                    p.resolve()
                    for asset_dir in extra_asset_dirs
                    if asset_dir.is_dir()
                    for p in asset_dir.rglob(candidate.name)
                    if p.is_file() and ".git" not in p.parts
                }
            )
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            choices = ", ".join(str(h) for h in hits)
            raise ValueError(
                f"Ambiguous Obsidian image filename {cleaned!r}; matches multiple files: {choices}"
            )

    raise ValueError(
        f"Image file {cleaned!r} could not be found relative to {chapter_dir} or {project_root}."
    )


def _rewrite_chapter_image_paths(
    body: str,
    chapter_dir: Path,
    project_root: Path,
    extra_asset_dirs: list[Path] | None = None,
) -> str:
    """Resolve relative standard image links inside a chapter so Pandoc finds them from project_root."""
    if chapter_dir.resolve() == project_root.resolve():
        return body

    lines = body.splitlines(keepends=True)
    out: list[str] = []
    fence: tuple[str, int] | None = None
    for line in lines:
        m = re.match(r"^\s*(`{3,}|~{3,})", line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = (marker[0], len(marker))
            elif marker[0] == fence[0] and len(marker) >= fence[1]:
                fence = None
            out.append(line)
            continue
        if fence is not None:
            out.append(line)
            continue

        def _repl_std(match: re.Match[str]) -> str:
            alt, target = match.group(1), match.group(2).strip()
            if re.match(r"^(?:https?://|data:)", target, re.I):
                return match.group(0)
            target_path = target.split()[0].strip("<>")
            candidate = (chapter_dir / target_path).resolve()
            if candidate.is_file():
                rest = target[len(target.split()[0]):]
                return f"![{alt}]({candidate.as_posix()}{rest})"
            return match.group(0)

        def _repl_wiki(match: re.Match[str]) -> str:
            target = match.group(1).strip()
            suffix = match.group(2) or ""
            resolved = resolve_obsidian_attachment(target, chapter_dir, project_root, extra_asset_dirs)
            return f"![[{resolved.as_posix()}{suffix}]]"

        line = STD_IMG_RE.sub(_repl_std, line)
        line = WIKILINK_IMG_RE.sub(_repl_wiki, line)
        out.append(line)
    return "".join(out)


def assemble_chapters(
    master_path: Path,
    master_markdown: str,
    chapter_paths: list[Path],
    extra_asset_dirs: list[Path] | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Assemble master YAML front matter + optional master body + ordered chapter files.

    Returns (combined_markdown, chapter_records) where each record contains path, label, and body.
    """
    project_root = master_path.parent.resolve()
    frontmatter_raw, master_body = split_frontmatter(master_markdown)
    parts: list[str] = []
    if frontmatter_raw:
        parts.append(frontmatter_raw.rstrip("\n"))
    if master_body.strip():
        parts.append(master_body.strip())

    records: list[dict[str, object]] = []
    seen: set[Path] = set()
    for chapter_path in chapter_paths:
        resolved = chapter_path.expanduser().resolve()
        if resolved == master_path.resolve():
            raise ValueError(f"bp_chapters cannot include the master file itself: {resolved}")
        if resolved in seen:
            raise ValueError(f"Duplicate chapter listed in bp_chapters: {resolved}")
        if not resolved.is_file():
            raise ValueError(f"Chapter file listed in bp_chapters does not exist: {resolved}")
        seen.add(resolved)

        raw = resolved.read_text(encoding="utf-8")
        _, body = split_frontmatter(raw)
        rewritten = _rewrite_chapter_image_paths(
            body, resolved.parent, project_root, extra_asset_dirs
        ).strip()
        try:
            label = resolved.relative_to(project_root).as_posix()
        except ValueError:
            label = resolved.name
        records.append({"path": resolved, "label": label, "body": rewritten})
        if rewritten:
            parts.append(rewritten)

    combined = "\n\n".join(parts) + "\n"
    return combined, records
