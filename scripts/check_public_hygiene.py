#!/usr/bin/env python3
"""Two-layer privacy and hygiene checker for public Butterpaper commits."""
from __future__ import annotations

import argparse
import fnmatch
import io
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable

FORBIDDEN_DIR_PREFIXES = (
    "private/",
    "plan/",
    "plans/",
    "docs/讨论/",
    "docs/对话/",
    "docs/参考文献/",
    ".local/",
    "scratch/",
    "tmp/",
    "outputs/",
    "secrets/",
    ".venv/",
)

FORBIDDEN_EXACT_PATHS = {
    "docs/README.md",
}

FORBIDDEN_FILENAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "auth.json",
    "token.json",
    "*_token.json",
    "credentials*.json",
    ".DS_Store",
)

ALLOWED_FILENAMES = {
    ".env.example",
}

HOME_PATH_RE = re.compile(
    r"(?:/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+\\)"
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("GitHub classic token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("GitHub OAuth token", re.compile(r"\bgho_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("AWS access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)

DC_NS = "http://purl.org/dc/elements/1.1/"
CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"

DEFAULT_BLOCKLIST_RELPATHS = (
    Path("private/privacy-blocklist.txt"),
    Path(".local/privacy-blocklist.txt"),
)


def load_blocklist_files(paths: Iterable[Path]) -> list[str]:
    """Load non-empty, non-comment literal patterns from local blocklist files."""
    patterns: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            lowered = line.lower()
            if lowered not in seen:
                seen.add(lowered)
                patterns.append(line)
    return patterns


def is_forbidden_path(rel_path: str) -> str | None:
    """Return a violation reason if rel_path must never be tracked in public Git."""
    normalized = rel_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized in FORBIDDEN_EXACT_PATHS:
        return f"forbidden private path: {normalized}"
    for prefix in FORBIDDEN_DIR_PREFIXES:
        if normalized.startswith(prefix):
            return f"forbidden private directory ({prefix}): {normalized}"
    name = PurePosixPath(normalized).name
    if name in ALLOWED_FILENAMES:
        return None
    for pattern in FORBIDDEN_FILENAME_PATTERNS:
        if fnmatch.fnmatch(name, pattern):
            return f"forbidden sensitive/local filename ({pattern}): {normalized}"
    return None


def scan_text(text: str, *, context: str, blocklist: Iterable[str]) -> list[str]:
    """Scan decoded text for home paths, secrets, and local blocklist terms."""
    violations: list[str] = []
    if HOME_PATH_RE.search(text):
        violations.append(f"{context}: contains host home-directory path")
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            violations.append(f"{context}: contains potential {label}")
    lowered = text.lower()
    for term in blocklist:
        if term.lower() in lowered:
            violations.append(f"{context}: matches local privacy blocklist rule")
            break
    return violations


def scan_docx_bytes(raw: bytes, *, rel_path: str, blocklist: Iterable[str]) -> list[str]:
    """Check DOCX core metadata for author names and scan embedded XML text."""
    violations: list[str] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return [f"{rel_path}: invalid ZIP/DOCX archive"]

    with zf:
        if "docProps/core.xml" in zf.namelist():
            try:
                core_root = ET.fromstring(zf.read("docProps/core.xml"))
            except ET.ParseError:
                violations.append(f"{rel_path}!docProps/core.xml: malformed XML")
            else:
                for tag, label in (
                    (f"{{{DC_NS}}}creator", "dc:creator"),
                    (f"{{{CP_NS}}}lastModifiedBy", "cp:lastModifiedBy"),
                ):
                    el = core_root.find(tag)
                    if el is not None and el.text and el.text.strip():
                        violations.append(
                            f"{rel_path}!docProps/core.xml: non-empty {label} metadata"
                        )
        for entry in zf.namelist():
            if not entry.endswith((".xml", ".rels")):
                continue
            entry_text = zf.read(entry).decode("utf-8", errors="ignore")
            violations.extend(
                scan_text(entry_text, context=f"{rel_path}!{entry}", blocklist=blocklist)
            )
    return violations


def scan_entry(rel_path: str, raw: bytes | None, *, blocklist: Iterable[str]) -> list[str]:
    """Run path, metadata, and content hygiene checks for one repository entry."""
    violations: list[str] = []
    path_reason = is_forbidden_path(rel_path)
    if path_reason:
        violations.append(path_reason)

    lowered_path = rel_path.lower()
    for term in blocklist:
        if term.lower() in lowered_path:
            violations.append(f"{rel_path}: path matches local privacy blocklist rule")
            break

    if raw is None:
        return violations

    if rel_path.lower().endswith(".docx"):
        violations.extend(scan_docx_bytes(raw, rel_path=rel_path, blocklist=blocklist))
        return violations

    if b"\x00" in raw:
        return violations

    text = raw.decode("utf-8", errors="replace")
    violations.extend(scan_text(text, context=rel_path, blocklist=blocklist))
    return violations


def _git_lines(repo_root: Path, args: list[str]) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in proc.stdout.splitlines() if line]


def _read_git_blob(repo_root: Path, rel_path: str) -> bytes | None:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "show", f":{rel_path}"],
        capture_output=True,
    )
    if proc.returncode == 0:
        return proc.stdout
    disk_path = repo_root / rel_path
    if disk_path.is_file() and not disk_path.is_symlink():
        return disk_path.read_bytes()
    return None


def check_git_identity(repo_root: Path) -> str | None:
    """Ensure git user.email is a GitHub noreply address unless explicitly overridden."""
    if os.environ.get("BUTTERPAPER_ALLOW_CUSTOM_EMAIL") == "1":
        return None
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "config", "user.email"],
        capture_output=True,
        text=True,
    )
    email = proc.stdout.strip()
    if proc.returncode != 0 or not email:
        return "git user.email is not configured"
    if not email.endswith("@users.noreply.github.com"):
        return (
            "git user.email must end with @users.noreply.github.com "
            "(set BUTTERPAPER_ALLOW_CUSTOM_EMAIL=1 to override)"
        )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--staged",
        action="store_true",
        help="Check only staged files (ACMR) using staged Git index blobs.",
    )
    mode.add_argument(
        "--all",
        action="store_true",
        help="Check all tracked files (default).",
    )
    parser.add_argument(
        "--blocklist",
        type=Path,
        default=None,
        help="Optional extra local blocklist file (one literal pattern per line).",
    )
    parser.add_argument(
        "--check-git-identity",
        action="store_true",
        help="Verify git config user.email uses @users.noreply.github.com.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to parent of scripts/).",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    blocklist_paths = [repo_root / rel for rel in DEFAULT_BLOCKLIST_RELPATHS]
    if args.blocklist is not None:
        if not args.blocklist.is_file():
            print(f"ERROR: blocklist file not found: {args.blocklist}", file=sys.stderr)
            return 2
        blocklist_paths.append(args.blocklist)
    blocklist = load_blocklist_files(blocklist_paths)

    violations: list[str] = []
    if args.check_git_identity:
        id_err = check_git_identity(repo_root)
        if id_err:
            violations.append(id_err)

    if args.staged:
        paths = _git_lines(
            repo_root,
            ["diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        )
    else:
        paths = _git_lines(repo_root, ["ls-files"])

    for rel_path in paths:
        # Symlinks (e.g., CLAUDE.md -> AGENTS.md) only store the link target in git.
        blob = _read_git_blob(repo_root, rel_path)
        violations.extend(scan_entry(rel_path, blob, blocklist=blocklist))

    if violations:
        print("Public hygiene check FAILED:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"OK: scanned {len(paths)} files ({len(blocklist)} local blocklist rules)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
