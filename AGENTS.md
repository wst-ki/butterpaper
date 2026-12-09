# AGENTS.md — butterpaper

Project instructions for coding agents working in this repository. `CLAUDE.md` is a symlink to this file; edit `AGENTS.md`.

## Project Overview

Butterpaper (`bp`) is a deterministic `Markdown → DOCX` academic publishing pipeline with fixed format profiles, an Obsidian multi-chapter workflow, and live Zotero citation field support (`Zotero + Markdown` auditing/migration and `MD → DOCX` conversion) with zero third-party Python dependencies.

Start with `README.md` and `docs/markdown-contract.md` for the input contract, fixed profiles, and CLI workflow.

## Repository & Privacy Hygiene (Public Repo)

This repository (`wst-ki/butterpaper`) is **PUBLIC**.

- Personal notes, internal plans, and private discussions belong strictly in gitignored directories (`private/`, `plan/`, `plans/`, `docs/讨论/`, `docs/对话/`, `docs/参考文献/`, and `docs/README.md`).
- **Never** force-add (`git add -f`) any of those directories, credentials, host home paths, `.docx` author metadata, or machine-specific infrastructure details into git commits.
- Keep all tracked files (`butterpaper/`, `examples/`, `tests/`, `scripts/`, `docs/markdown-contract.md`, `README.md`, `AGENTS.md`, `CHANGELOG.md`, `pyproject.toml`) clean, self-contained, and safe for public open-source distribution.

## Development & Verification Conventions

- **Runtime (`uv` only)**: Standardize on **`uv`** (`uv run bp ...` / `uv run butterpaper ...`, or `uv tool install --editable .` for global `bp`). Keep runtime dependencies at zero third-party packages (`dependencies = []` in `pyproject.toml`).
- **Tests & Hygiene Check**: Before committing or pushing, run both the full unit test suite and the public hygiene guard:
  ```bash
  uv run python -m unittest discover -s tests -v
  uv run python scripts/check_public_hygiene.py --all --check-git-identity
  ```
- **Live Zotero & Word verification**: Offline structure checks (`bp inspect`), profile rendering, formula tables, figure/table `SEQ`/`REF` fields, and `--zotero-restore` work headlessly on Linux and macOS (with `pandoc`). Live citation field generation (`--zotero-live`) and final `Zotero → Refresh` / `Add/Edit Citation` verification require macOS Word + Zotero with Better BibTeX.
