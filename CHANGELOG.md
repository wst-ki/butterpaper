# Changelog

All notable changes to Butterpaper are documented in this file.

## v0.3.0 (2026-12-09)

Initial public MIT release.

### Highlights
- **Zero-dependency Python core**: Runs cleanly on Python 3.9+ with `dependencies = []` (pure standard library OOXML processing + Pandoc) and unified `uv` tooling (`bp` / `butterpaper` CLI).
- **Fixed `academic-zh` format profile**: Ships a deterministic `reference.docx` skin (A4, Times New Roman + SimSun, 1.5x body spacing, strict heading hierarchy, three-line tables, centered `\tag{N}` equation tables, and hanging-indent bibliography).
- **Obsidian multi-chapter paper workbench**:
  - `bp init` scaffolding (`00-总控.md`, `00-框架.md`, `00-文献规划表.md`, chapter files, `assets/`, `outputs/`).
  - Zero-flag YAML front matter builds (`bp_*` keys) with chapter assembly (`bp_chapters`) and child image path resolution.
  - Inline Obsidian wikilinks (`![[fig1.png|110mm]]`), standard Markdown images, and bilingual figure/table captions converted into Word `SEQ`/`REF` cross-reference fields (`_BPFigure{N}` / `_BPTable{N}`).
  - `bp matrix check` three-way reconciliation between `00-文献规划表.md`, chapter `[@citekey]` citations, and optional Zotero Local API items.
- **Live Zotero citation field workflow**:
  - Read-only `bp audit` (`--citekeys` and numbered reference lists) and `bp prepare` numbered-to-`[@citekey]` migration.
  - SHA-256 verified upstream Better BibTeX `zotero.lua` management (`bp filter info|verify|fetch`).
  - `--zotero-live` generation with optional local `citeproc.js` visible citation cache, `bp inspect` structural verification, and `bp archive` / `--zotero-restore` round-trip archiving.
- **Public repository hygiene & runnable example**:
  - Added `examples/minimal-paper/` runnable offline demo and `scripts/check_public_hygiene.py` privacy/metadata guard.
