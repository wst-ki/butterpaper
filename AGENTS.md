# AGENTS.md — butterpaper

Project instructions for coding agents working in this repository. `CLAUDE.md` is a symlink to this file; edit `AGENTS.md`.

## Project Overview

Butterpaper (`bp`) is a deterministic `Markdown → DOCX` academic publishing pipeline with fixed format profiles, an Obsidian multi-chapter workflow, and live Zotero citation field support (`Zotero + Markdown` auditing/migration and `MD → DOCX` conversion) with zero third-party Python dependencies.

Start with `README.md` and `docs/markdown-contract.md` for the input contract, fixed profiles, and CLI workflow.

## Repository & Privacy Hygiene (Public Repo)

This repository (`wst-ki/butterpaper`) is **PUBLIC**.

- Local planning notes and private discussions live under `plan/`, `docs/讨论/`, `docs/对话/`, and `docs/README.md`, which are gitignored in `.gitignore`.
- **Never** force-add (`git add -f`) `plan/`, `docs/讨论/`, `docs/对话/`, credentials, machine-specific paths, or private infrastructure details into git commits.
- Keep all tracked files (`butterpaper/`, `tests/`, `scripts/`, `docs/markdown-contract.md`, `README.md`, `AGENTS.md`, `pyproject.toml`) clean, self-contained, and safe for public open-source distribution.

## Development & Verification Conventions

- **Runtime (`uv` only)**: Standardize on **`uv`** (`uv run bp ...` / `uv run butterpaper ...`, or `uv tool install --editable .` for global `bp`). Keep runtime dependencies at zero third-party packages (`dependencies = []` in `pyproject.toml`).
- **Tests**: Run the full unit test suite via:
  ```bash
  uv run python -m unittest discover -s tests -v
  ```
- **Live Zotero & Word verification**: Offline structure checks (`bp inspect`), profile rendering, formula tables, figure/table `SEQ`/`REF` fields, and `--zotero-restore` work headlessly on Linux and macOS (with `pandoc`). Live citation field generation (`--zotero-live`) and final `Zotero → Refresh` / `Add/Edit Citation` verification require macOS Word + Zotero with Better BibTeX.
