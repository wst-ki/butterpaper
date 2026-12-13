"""Generate native Word Track Changes comparison DOCX files on macOS."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable

DEFAULT_WORD_APP = Path("/Applications/Microsoft Word.app")
DEFAULT_AUTHOR = "Author"
DEFAULT_SUFFIX = "_compared"
DEFAULT_TIMEOUT = 90.0

_APPLESCRIPT = r'''
on run argv
  set origPOSIX to item 1 of argv
  set revPOSIX to item 2 of argv
  set outPOSIX to item 3 of argv
  set origName to item 4 of argv
  set authorName to item 5 of argv
  set detectFmt to item 6 of argv
  set maxPolls to (item 7 of argv) as integer

  set origFile to POSIX file origPOSIX
  set origDoc to missing value
  set cmpDoc to missing value
  set openedOrig to false

  tell application "Microsoft Word"
    try
      set wasOpen to exists document origName
      open origFile
      repeat with i from 1 to maxPolls
        if exists document origName then
          set origDoc to document origName
          set openedOrig to not wasOpen
          exit repeat
        end if
        delay 0.25
      end repeat
      if origDoc is missing value then
        error "Timed out waiting for Microsoft Word to open original document."
      end if
      delay 1.0

      set beforeCount to count of documents
      if detectFmt is "true" then
        compare origDoc path revPOSIX author name authorName target compare target new with detect format changes, ignore all comparison warnings without add to recent files
      else
        compare origDoc path revPOSIX author name authorName target compare target new without detect format changes, add to recent files with ignore all comparison warnings
      end if

      repeat with i from 1 to maxPolls
        if (count of documents) > beforeCount then
          set cmpDoc to active document
          exit repeat
        end if
        delay 0.25
      end repeat
      if cmpDoc is missing value then
        error "Timed out waiting for Microsoft Word to create comparison document."
      end if
      delay 0.5

      save as cmpDoc file name outPOSIX file format format document
      close cmpDoc saving no
      set cmpDoc to missing value
      if openedOrig then
        close origDoc saving no
      end if
      set origDoc to missing value
    on error errMsg number errNum
      try
        if cmpDoc is not missing value then close cmpDoc saving no
      end try
      try
        if openedOrig and (origDoc is not missing value) then close origDoc saving no
      end try
      error errMsg number errNum
    end try
  end tell
end run
'''


def find_word_app() -> Path | None:
    """Return the local macOS Microsoft Word app bundle if available."""
    override = os.environ.get("BUTTERPAPER_WORD_APP", "").strip()
    if override:
        candidate = Path(override).expanduser()
        return candidate if candidate.exists() else None
    if sys.platform != "darwin":
        return None
    return DEFAULT_WORD_APP if DEFAULT_WORD_APP.exists() else None


def _validate_docx_input(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"{label} DOCX does not exist: {resolved}")
    if resolved.suffix.lower() != ".docx":
        raise ValueError(f"{label} must be a .docx file: {resolved}")
    return resolved


def inspect_comparison_docx(path: Path) -> dict[str, Any]:
    """Verify package integrity and count Word Track Changes & preserved fields."""
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"Comparison output was not created: {resolved}")
    with zipfile.ZipFile(resolved, "r") as zf:
        bad_member = zf.testzip()
        if bad_member or "word/document.xml" not in zf.namelist():
            raise ValueError(
                f"Comparison DOCX failed package validation: {bad_member or 'missing word/document.xml'}"
            )
        doc_xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
        settings_xml = (
            zf.read("word/settings.xml").decode("utf-8", errors="replace")
            if "word/settings.xml" in zf.namelist()
            else ""
        )

    return {
        "output": str(resolved),
        "size_bytes": resolved.stat().st_size,
        "insertions": len(re.findall(r"<w:ins\b", doc_xml)),
        "deletions": len(re.findall(r"<w:del\b", doc_xml)),
        "zotero_citation_codes": doc_xml.count("ZOTERO_ITEM"),
        "zotero_bibliography_codes": doc_xml.count("ZOTERO_BIBL"),
        "has_math_pr": "<m:mathPr" in settings_xml,
    }


def compare_docx(
    original: Path,
    revised: Path,
    output: Path | None = None,
    *,
    author: str = DEFAULT_AUTHOR,
    detect_format_changes: bool = False,
    force: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Compare two DOCX files using macOS Microsoft Word native Compare Documents."""
    orig_path = _validate_docx_input(original, "Original")
    rev_path = _validate_docx_input(revised, "Revised")
    if orig_path == rev_path:
        raise ValueError("Original and revised DOCX paths must be different.")

    if output is None:
        out_path = rev_path.with_name(f"{rev_path.stem}{DEFAULT_SUFFIX}.docx")
    else:
        out_path = output.expanduser().resolve()

    if out_path in {orig_path, rev_path}:
        raise ValueError("Output path must differ from both original and revised DOCX paths.")
    if out_path.suffix.lower() != ".docx":
        raise ValueError(f"Output path must end with .docx: {out_path}")
    if out_path.exists() and not force:
        raise ValueError(f"Comparison output already exists (use --force to replace it): {out_path}")

    if timeout <= 0:
        raise ValueError("--timeout must be a positive number of seconds.")

    if runner is None:
        if sys.platform != "darwin":
            raise ValueError(
                "Native Word document comparison requires macOS with Microsoft Word installed."
            )
        if find_word_app() is None:
            raise ValueError(
                f"Microsoft Word was not found at {DEFAULT_WORD_APP} (override with BUTTERPAPER_WORD_APP)."
            )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and force:
        out_path.unlink()

    max_polls = max(8, int(timeout / 0.25))
    cmd = [
        "osascript",
        "-",
        str(orig_path),
        str(rev_path),
        str(out_path),
        orig_path.name,
        author or DEFAULT_AUTHOR,
        "true" if detect_format_changes else "false",
        str(max_polls),
    ]
    exec_fn = runner or subprocess.run
    result = exec_fn(
        cmd,
        input=_APPLESCRIPT,
        capture_output=True,
        text=True,
        timeout=timeout + 15.0,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ValueError(
            f"Microsoft Word compare failed (exit {result.returncode}): {detail or 'unknown AppleScript error'}"
        )

    report = inspect_comparison_docx(out_path)
    report.update(
        {
            "original": str(orig_path),
            "revised": str(rev_path),
            "author": author or DEFAULT_AUTHOR,
            "detect_format_changes": bool(detect_format_changes),
        }
    )
    return report


def compare_directories(
    original_dir: Path,
    revised_dir: Path,
    output_dir: Path | None = None,
    *,
    suffix: str = DEFAULT_SUFFIX,
    author: str = DEFAULT_AUTHOR,
    detect_format_changes: bool = False,
    force: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Batch-compare matching *.docx files across two directories."""
    orig_root = original_dir.expanduser().resolve()
    rev_root = revised_dir.expanduser().resolve()
    if not orig_root.is_dir():
        raise ValueError(f"Original directory does not exist: {orig_root}")
    if not rev_root.is_dir():
        raise ValueError(f"Revised directory does not exist: {rev_root}")
    if orig_root == rev_root:
        raise ValueError("Original and revised directories must be different.")

    def _list_docx(directory: Path) -> dict[str, Path]:
        return {
            p.name: p
            for p in sorted(directory.iterdir())
            if p.is_file() and p.suffix.lower() == ".docx" and not p.name.startswith("~$")
        }

    orig_files = _list_docx(orig_root)
    rev_files = _list_docx(rev_root)
    shared = sorted(set(orig_files) & set(rev_files))
    only_orig = sorted(set(orig_files) - set(rev_files))
    only_rev = sorted(set(rev_files) - set(orig_files))

    if not shared:
        raise ValueError(
            f"No matching .docx filenames found between {orig_root} and {rev_root}."
        )

    out_root = (
        output_dir.expanduser().resolve()
        if output_dir is not None
        else (rev_root / "compared")
    )
    out_root.mkdir(parents=True, exist_ok=True)

    pairs: list[dict[str, Any]] = []
    for name in shared:
        out_file = out_root / f"{Path(name).stem}{suffix}.docx"
        pairs.append(
            compare_docx(
                orig_files[name],
                rev_files[name],
                out_file,
                author=author,
                detect_format_changes=detect_format_changes,
                force=force,
                timeout=timeout,
                runner=runner,
            )
        )

    return {
        "mode": "directory",
        "original_dir": str(orig_root),
        "revised_dir": str(rev_root),
        "output_dir": str(out_root),
        "compared_count": len(pairs),
        "only_in_original": only_orig,
        "only_in_revised": only_rev,
        "pairs": pairs,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="butterpaper compare",
        description=(
            "Generate native Microsoft Word Track Changes comparison DOCX files "
            "(original -> revised) on macOS. Accepts either two .docx files or two directories."
        ),
    )
    parser.add_argument("original", type=Path, help="Original baseline .docx file or directory")
    parser.add_argument("revised", type=Path, help="Revised newer .docx file or directory")
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        help=(
            "Output .docx file (single-file mode, default: <revised_stem>_compared.docx) "
            "or output directory (directory mode, default: <revised_dir>/compared)"
        ),
    )
    parser.add_argument(
        "--author",
        default=DEFAULT_AUTHOR,
        help=f"Author name recorded on Track Changes markup (default: {DEFAULT_AUTHOR!r})",
    )
    parser.add_argument(
        "--suffix",
        default=DEFAULT_SUFFIX,
        help=f"Filename suffix used in directory batch mode (default: {DEFAULT_SUFFIX!r})",
    )
    parser.add_argument(
        "--detect-format-changes",
        action="store_true",
        help="Include formatting-only differences in Word comparison (default: off)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Per-document Word comparison timeout in seconds (default: {int(DEFAULT_TIMEOUT)})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing comparison output file(s)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    orig = args.original.expanduser()
    rev = args.revised.expanduser()

    try:
        if orig.is_dir() and rev.is_dir():
            report = compare_directories(
                orig,
                rev,
                args.output,
                suffix=args.suffix,
                author=args.author,
                detect_format_changes=args.detect_format_changes,
                force=args.force,
                timeout=args.timeout,
            )
        elif orig.is_dir() != rev.is_dir():
            raise ValueError(
                "Original and revised must both be .docx files or both be directories."
            )
        else:
            report = compare_docx(
                orig,
                rev,
                args.output,
                author=args.author,
                detect_format_changes=args.detect_format_changes,
                force=args.force,
                timeout=args.timeout,
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.TimeoutExpired) as error:
        print(f"Compare failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
