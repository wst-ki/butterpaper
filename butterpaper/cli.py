#!/usr/bin/env python3
"""Unified CLI entrypoint for Butterpaper."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from butterpaper import __version__
from butterpaper.bib_dedup import main as bib_main
from butterpaper.compare import main as compare_main
from butterpaper.convert import build_parser as _convert_parser
from butterpaper.convert import run_build
from butterpaper.literature_matrix import main as matrix_main
from butterpaper.profiles import DEFAULT_PROFILE, get_profile, list_profiles, user_profiles_dir
from butterpaper.scaffold import main as init_main
from butterpaper.templates import adapt_template, inspect_template
from butterpaper.zotero_audit import main as audit_main
from butterpaper.zotero_bridge import inspect_docx, main as bridge_main
from butterpaper.zotero_filter import (
    DEFAULT_USER_FILTER_PATH,
    fetch_filter,
    load_filter_origin,
    resolve_zotero_filter,
    verify_filter,
)
from butterpaper.zotero_prepare import main as prepare_main


def _cmd_filter(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper filter",
        description="Manage and verify the pinned Better BibTeX zotero.lua Lua filter.",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("info", help="Show pinned zotero.lua provenance and local resolution status")

    p_verify = sub.add_parser("verify", help="Verify a local zotero.lua against filter-origin.json")
    p_verify.add_argument("path", nargs="?", type=Path, help="Path to zotero.lua (auto-resolved if omitted)")
    p_verify.add_argument("--allow-unverified", action="store_true")

    p_fetch = sub.add_parser("fetch", help="Download or import and SHA256-verify zotero.lua")
    p_fetch.add_argument(
        "--dest",
        type=Path,
        default=DEFAULT_USER_FILTER_PATH,
        help=f"Destination path (default: {DEFAULT_USER_FILTER_PATH})",
    )
    p_fetch.add_argument(
        "--from-file",
        type=Path,
        help="Import from an existing local zotero.lua instead of downloading",
    )
    p_fetch.add_argument("--allow-unverified", action="store_true")
    p_fetch.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.action == "info":
            origin = load_filter_origin()
            resolved_path = None
            verified = False
            try:
                path, rep = resolve_zotero_filter()
                resolved_path = str(path)
                verified = bool(rep["verified"])
            except ValueError:
                pass
            print(
                json.dumps(
                    {
                        "origin": origin,
                        "default_cache_path": str(DEFAULT_USER_FILTER_PATH),
                        "resolved_path": resolved_path,
                        "verified": verified,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.action == "verify":
            if args.path is not None:
                report = verify_filter(args.path, allow_unverified=args.allow_unverified)
            else:
                _, report = resolve_zotero_filter(allow_unverified=args.allow_unverified)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if args.action == "fetch":
            report = fetch_filter(
                dest=args.dest,
                from_file=args.from_file,
                allow_unverified=args.allow_unverified,
                force=args.force,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
    except (OSError, ValueError) as error:
        print(f"Filter command failed: {error}", file=sys.stderr)
        return 1
    return 2


def _cmd_profiles(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper profiles",
        description="Inspect built-in DOCX format profiles (skins).",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="List available format profiles")
    p_show = sub.add_parser("show", help="Show details of one format profile")
    p_show.add_argument("name", nargs="?", default=DEFAULT_PROFILE)
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            print(json.dumps(list_profiles(), ensure_ascii=False, indent=2))
            return 0
        if args.action == "show":
            prof = get_profile(args.name, base_dir=Path.cwd())
            serializable = {
                k: str(v) if isinstance(v, Path) else v for k, v in prof.items()
            }
            print(json.dumps(serializable, ensure_ascii=False, indent=2))
            return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 2


def _parse_style_map_arg(raw: str | None) -> dict[str, str] | None:
    if raw is None:
        return None
    text = raw.strip()
    if text.startswith("{"):
        parsed = json.loads(text)
    else:
        path = Path(text).expanduser()
        if not path.is_file():
            raise ValueError(f"Style map file does not exist: {path}")
        parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        raise ValueError("--style-map must be a JSON object mapping Pandoc styles to template styleIds.")
    return parsed


def _cmd_template(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper template",
        description="Inspect or compile user-supplied Word (.dotx/.docx) templates into Butterpaper profiles.",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect styles, page geometry, and style mapping hints in a .dotx/.docx")
    p_ins.add_argument("source", type=Path, help="Word template (.dotx or .docx) to inspect")

    p_adapt = sub.add_parser("adapt", help="Compile a Word template into a Butterpaper format profile")
    p_adapt.add_argument("source", type=Path, help="Word template (.dotx or .docx) to adapt")
    p_adapt.add_argument("--out", type=Path, help="Target profile directory (defaults to user profiles/<name>)")
    p_adapt.add_argument("--name", help="Profile name (defaults to --out directory name)")
    p_adapt.add_argument("--style-map", help="Optional JSON string or JSON file overriding Pandoc->template styleIds")
    p_adapt.add_argument("--zotero-style", help="Default Zotero CSL style ID for live builds")
    p_adapt.add_argument("--csl", type=Path, help="Optional .csl file to bundle inside the adapted profile")
    p_adapt.add_argument(
        "--table-align",
        choices=("center", "preserve", "left"),
        default="center",
        help="Default table cell horizontal alignment (default: center)",
    )
    p_adapt.add_argument(
        "--table-mode",
        choices=("three_line", "none"),
        default="three_line",
        help="Table border formatting mode (default: three_line)",
    )
    p_adapt.add_argument("--force", action="store_true", help="Overwrite an existing adapted profile")

    args = parser.parse_args(argv)
    try:
        if args.action == "inspect":
            report = inspect_template(args.source)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if args.action == "adapt":
            if args.out is None and not args.name:
                parser.error("adapt requires at least one of --out or --name")
            out_dir = args.out if args.out is not None else (user_profiles_dir() / str(args.name))
            style_override = _parse_style_map_arg(args.style_map)
            result = adapt_template(
                args.source,
                out_dir,
                name=args.name,
                style_map_override=style_override,
                zotero_style=args.zotero_style,
                csl=args.csl,
                table_cell_align=args.table_align,
                table_mode=args.table_mode,
                force=args.force,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Template command failed: {error}", file=sys.stderr)
        return 1
    return 2


def _cmd_inspect(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper inspect",
        description="Inspect Zotero fields, document preferences, figure/table SEQ/REF fields, and equations in a DOCX.",
    )
    parser.add_argument("source", type=Path, help="DOCX file to inspect")
    parser.add_argument("--include-field-codes", action="store_true", help="Include raw Zotero field instructions")
    args = parser.parse_args(argv)
    try:
        report = inspect_docx(args.source)
        if not args.include_field_codes:
            report.pop("field_codes", None)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as error:
        print(f"Inspect failed: {error}", file=sys.stderr)
        return 1


def _usage() -> str:
    return (
        "usage: butterpaper <command> [args...]\n\n"
        "Butterpaper fixed academic publishing pipeline (Obsidian MD -> DOCX + live Zotero fields).\n\n"
        "commands:\n"
        "  init       Scaffold an Obsidian multi-chapter paper folder (00-总控/框架/文献规划表/分章)\n"
        "  build      Convert single or multi-chapter Markdown to DOCX using a fixed format profile\n"
        "  matrix     Reconcile 00-文献规划表.md against manuscript/chapter [@citekey] and optional Zotero\n"
        "  bib        Build deduplicated references.bib + bib/, manage Zotero collections, subset, rewrite, or dedup\n"
        "  audit      Read-only Zotero Local API audit (numbered reference list or --citekeys in Markdown)\n"
        "  prepare    Rewrite numbered citations [1,2-3] into audited [@citekey] and export .csl.json\n"
        "  archive    Archive live Zotero DOCX fields into a self-contained Markdown file\n"
        "  inspect    Check Zotero fields, preferences, figure/table SEQ/REF fields, and equations in a DOCX\n"
        "  filter     Show, verify, or fetch the SHA256-pinned Better BibTeX zotero.lua filter\n"
        "  compare    Generate native Word Track Changes comparison DOCX from original -> revised (macOS)\n"
        "  template   Inspect or compile user-supplied Word (.dotx/.docx) templates into local profiles\n"
        "  profiles   List or inspect built-in and user-local DOCX format profiles\n"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print(_usage())
        return 0
    if args[0] in {"-V", "--version"}:
        print(f"butterpaper {__version__}")
        return 0

    cmd, rest = args[0], args[1:]
    if cmd == "init":
        return init_main(rest)
    if cmd == "build":
        p = _convert_parser()
        p.prog = "butterpaper build"
        return run_build(p.parse_args(rest))
    if cmd == "matrix":
        return matrix_main(rest)
    if cmd == "bib":
        return bib_main(rest)
    if cmd == "audit":
        return audit_main(rest)
    if cmd == "prepare":
        return prepare_main(rest)
    if cmd == "archive":
        return bridge_main(rest)
    if cmd == "inspect":
        return _cmd_inspect(rest)
    if cmd == "filter":
        return _cmd_filter(rest)
    if cmd == "compare":
        return compare_main(rest)
    if cmd == "template":
        return _cmd_template(rest)
    if cmd == "profiles":
        return _cmd_profiles(rest)

    print(f"Unknown command: {cmd}\n\n{_usage()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
