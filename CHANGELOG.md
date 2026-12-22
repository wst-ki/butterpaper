# Changelog

All notable changes to Butterpaper are documented in this file.

## v0.7.1 (2026-12-22)

### Highlights
- **Loopback-only Zotero Local Write API v3 (`butterpaper/zotero_write.py`)**: Added zero-dependency, version-agnostic (Zotero 10/11+) local write client enforcing `127.0.0.1`/`localhost` only, using the official `/api/local/authorize` desktop approval dialog, storing optional remembered grants with `0600` permissions (`~/.config/butterpaper/zotero-local-auth.json`, overridable via `BUTTERPAPER_ZOTERO_AUTH_FILE`), auto-clearing stale grants on HTTP `401`, and redacting tokens from all outputs and errors.
- **Zotero collection & auth CLI commands (`bp bib collection` / `bp bib auth`)**:
  - `bp bib collection list [--filter <text>]` — read-only listing of personal Zotero collections.
  - `bp bib collection create "<Parent/Child>" [--parents] [--dry-run] [--auth-timeout 120]` — idempotent creation (existing paths return `already_exists` without triggering authorization or writes; missing ancestors require `--parents`).
  - `bp bib auth status` / `bp bib auth forget [--all]` — inspect or clear cached local API grants without exposing tokens.

## v0.7.0 (2026-12-22)

### Highlights
- **Unified in-project bibliography & Zotero metadata store**: Standardized every manuscript folder on `references.bib` + `bib/` (`zotero-items.csl.json`, portable `manifest.json` with `schema="butterpaper-bib/v1"` and relative paths only, plus optional user-maintained `overrides.json`). `bp init` now scaffolds `references.bib`, `bib/.gitkeep`, `bp_bibliography: references.bib`, and `bp_bib_dir: bib`.
- **Read-only `bp bib` toolkit (`sync` / `subset` / `rewrite` / `dedup` / `duplicates`)**: Added zero-dependency `butterpaper/bib_store.py` and `butterpaper/bib_dedup.py` (plus extended `butterpaper/bibtex.py` and `butterpaper/zotero_audit.py` with `canonical_zotero_uri()` and `recursive=True` nested collection fetching):
  - `bp bib sync`: Builds deduplicated standard `references.bib` + `bib/zotero-items.csl.json` + `bib/manifest.json` from Zotero Local API (read-only) with automatic semantic duplicate collapsing, BBT `citationKey` preservation + stable fallback keys, `[Journal Scout]` plugin note stripping, domain acronym protection & field overrides (`bib/overrides.json`), metadata lint warnings, `--cited-only`, `--offline`, `--dry-run`, and `--strict`.
  - `bp bib dedup` & `bp bib duplicates`: Pre-import `.bib` deduplication (intra-batch collapse, hidden DOIs in `url`/`extra`/`note`, valid ISBN-10/13, CNKI suffix stripping, European surname particle normalization such as `de`/`van`/`von`, and `citekey_remaps`) and read-only full-library duplicate group auditing with `recommended_master`.
  - `bp bib subset` & `bp bib rewrite`: Exact cited-subset `.bib`/`.csl.json` extraction for submission and safe Markdown/literature-matrix `[@oldKey] → [@newKey]` rewriting (skipping code blocks and math, dry-run by default).
- **Native Word live Zotero citation backend (`butterpaper/zotero_live.py`)**: Added `--zotero-live-backend auto|manifest|bbt`, `--zotero-items`, and `--zotero-cache` to `bp build` (and matching `bp_*` YAML keys). When `bib/zotero-items.csl.json` is present, `bp build --zotero-live` generates genuine `ADDIN ZOTERO_ITEM CSL_CITATION` + `ADDIN ZOTERO_BIBL` + `ZOTERO_PREF_1` Word fields directly from Pandoc JSON AST without requiring Better BibTeX `zotero.lua` or JSON-RPC at build time (preserving full backward compatibility with `--zotero-live-backend bbt`), with automatic prefix trailing-space normalization for Pandoc 3.7, locator parsing (`p.`/`pp.`/`ch.`/`sec.`/`第N页`), `SuppressAuthor`, and narrative `AuthorInText` citations.
- **Locale-aware visible citation caches**: `zotero_cache.populate_cache()` now accepts and forwards `locale` from the active profile (`convert.py`), ensuring English templates render English punctuation/labels (`et al.`, `and`, en-dash ranges) instead of defaulting to `zh-CN`.
- **Literature matrix integration**: `bp matrix check` now reports a compact `bib_manifest` summary (`total_entries`, `cited_linked`, `cited_missing_zotero_uri`, `duplicates_collapsed`) when `bib/manifest.json` exists.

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
