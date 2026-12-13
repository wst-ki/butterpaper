# Changelog

All notable changes to Butterpaper are documented in this file.

## v0.6.0 (2026-12-13)

### Highlights
- **Native Word Track Changes comparison (`bp compare`)**: Added zero-dependency `butterpaper/compare.py` invoking macOS Microsoft Word native `compare` via AppleScript (`osascript`). Supports single-file (`bp compare v1.docx v2.docx -o tracked.docx`) and directory batch mode (`bp compare dir_v1/ dir_v2/ -o compared/`), skipping Word `~$` lock files, suppressing format-only noise by default (`--detect-format-changes` opt-in), handling already-open baseline documents without stealing/closing user windows, and returning a verified JSON report (`insertions`, `deletions`, preserved `ZOTERO_ITEM`/`ZOTERO_BIBL` codes, `has_math_pr`).
- **One-step build + compare (`bp build --compare-with`)**: Added `--compare-with`, `--compare-output`, `--compare-author`, and `--compare-detect-format-changes` to `bp build` so Markdown compilation, Zotero live field generation, and native Word tracked-changes output complete in one command.

## v0.5.0 (2026-12-09)

### Highlights
- **Generic Word template compiler (`bp template`)**: Added zero-dependency `butterpaper/templates.py` (`bp template inspect` / `bp template adapt`) to inspect `.dotx`/`.docx` publisher templates, convert `.dotx` (`template.main+xml`) cleanly to `.docx` (`document.main+xml`), strip sample bodies and toolbar/personal metadata, inject helper styles (`CaptionedFigure`, `Figure`, `TableNote`, `AbstractTitle`, `Compact`) without disturbing native journal styles, and emit `profile.json` + `starter.md` (with `style_map`, `extra_semantic_styles`, `Affiliation → Correspondence → Abstract → Keywords` ordering, and page geometry).
- **Profile-driven build pipeline**: Added user-local (`~/.config/butterpaper/profiles/<name>`, overridable via `BUTTERPAPER_PROFILES_DIR`) and project-local (`--profile ./templates/<journal>`) profile resolution in `butterpaper/profiles.py`, wiring `style_map`, `locale`, `first_paragraph_indent`, `bibliography_heading`, `table` alignment/mode, typography fonts, and ASCII caption spacing (`Figure 1. ...` / `Table 1. ...`) through `bp build`. Also prevents duplicate `# References` / `# 参考文献` headings in `--zotero-live`.
- **Centered three-line tables**: `format_content_tables()` now sets `tblLayout="fixed"` alongside full text-width `tblW` and `jc="center"`, defaulting all header and body cells to centered horizontal & vertical alignment (`cell_align="center"`).
- **Strict OOXML & bookmark hardening**: Added `serialize_word_xml()` (pruning undeclared `mc:Ignorable` prefixes such as `w14`/`w15`/`w16se`/`wp14`) and `serialize_opc_xml()` (eliminating synthetic `ns0:`/`ns1:` prefixes and ensuring sequential `docProps/custom.xml` `pid`s), stripped leaked `bp_*`/`bibliography`/`csl` custom properties, and removed unreferenced Pandoc heading bookmarks (`strip_unreferenced_visible_bookmarks()`) so headings render cleanly without stray `[` brackets in Word.

## v0.4.0 (2026-12-09)

### Highlights
- **Cross-run plain-text `REF` matcher**: Fixed missed `REF` cross-reference fields when Pandoc splits CJK-adjacent references (such as `（见 Fig. 1）` or `（Table 1）。`) across adjacent `<w:r>` runs via shared `replace_plain_matches_in_paragraph()` in `butterpaper/docx_xml.py`.
- **Bibliography dual-contract & 4-way matrix check**:
  - Added YAML `bp_bibliography`, `bp_csl` (including `builtin`), and `bp_asset_dirs` support in `butterpaper/frontmatter.py`, `butterpaper/chapters.py`, and `butterpaper/convert.py`. Offline `--plain` builds automatically use `bp_bibliography` + default profile CSL while staying compatible with `--zotero-live`.
  - Added zero-dependency `butterpaper/bibtex.py` scanner and upgraded `bp matrix check` (`--bib` / `--no-bib`) to reconcile `00-文献规划表.md ↔ references.bib ↔ [@citekey] ↔ Zotero`, catching missing, duplicate, and case-conflicting BibTeX keys under `--strict`.
- **Table notes styling (`TableNote`)**: Added `TableNote` (9.5 pt, left-aligned, compact spacing) to `academic-zh/reference.docx` and `apply_table_notes()` in `butterpaper/tables.py` for `注：`/`说明：`/`资料来源：`/`Note:`/`Source:` paragraphs immediately below content tables.
- **Equation `SEQ`/`REF` fields**: Integer `\tag{N}` equations now receive `_BPEquation{N}` bookmarks and `SEQ Equation \* ARABIC` fields in the right-hand table cell while preserving editable middle-column OMML and static `\tag*{...}` labels; prose references with explicit prefixes (`式`/`公式`/`Eq.`/`Equation`) become `REF` fields without touching bare `(1)` lists.
- **Zero-warning minimal example**: Added `examples/minimal-paper/references.bib`, equation refs, and table notes for end-to-end offline testing.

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
