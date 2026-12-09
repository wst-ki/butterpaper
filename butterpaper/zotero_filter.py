"""Provenance pinning, SHA256 verification, and fetching for Better BibTeX zotero.lua."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import urllib.request
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
FILTER_ORIGIN_PATH = PACKAGE_ROOT / "filters" / "filter-origin.json"
DEFAULT_USER_FILTER_PATH = Path.home() / ".local" / "share" / "butterpaper" / "filters" / "zotero.lua"
REPO_LOCAL_FILTER_PATH = PACKAGE_ROOT.parent / ".local" / "filters" / "zotero.lua"


def load_filter_origin(origin_path: Path = FILTER_ORIGIN_PATH) -> dict[str, str]:
    if not origin_path.is_file():
        raise ValueError(f"Missing filter origin manifest: {origin_path}")
    data = json.loads(origin_path.read_text(encoding="utf-8"))
    for required in ("url", "revision", "sha256"):
        if not isinstance(data.get(required), str) or not data[required].strip():
            raise ValueError(f"filter-origin.json is missing required field: {required}")
    return data


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_filter(
    path: Path,
    origin_path: Path = FILTER_ORIGIN_PATH,
    allow_unverified: bool = False,
) -> dict[str, object]:
    """Verify a local zotero.lua file against the pinned SHA256 in filter-origin.json."""
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"zotero.lua filter does not exist: {resolved}")
    origin = load_filter_origin(origin_path)
    actual = sha256_file(resolved)
    expected = origin["sha256"].strip().lower()
    matched = actual == expected
    if not matched and not allow_unverified:
        raise ValueError(
            f"zotero.lua SHA256 mismatch for {resolved}: "
            f"expected {expected} (revision {origin['revision']}), got {actual}. "
            "Pass --allow-unverified-filter only if you intentionally upgraded the filter."
        )
    return {
        "path": str(resolved),
        "sha256": actual,
        "expected_sha256": expected,
        "revision": origin["revision"],
        "url": origin["url"],
        "verified": matched,
    }


def resolve_zotero_filter(
    explicit_path: Path | None = None,
    allow_unverified: bool = False,
    origin_path: Path = FILTER_ORIGIN_PATH,
) -> tuple[Path, dict[str, object]]:
    """Locate and verify zotero.lua from explicit path, env var, or fixed cache locations."""
    candidates: list[Path] = []
    if explicit_path is not None:
        candidates.append(explicit_path.expanduser())
    else:
        env_path = os.environ.get("BUTTERPAPER_ZOTERO_FILTER")
        if env_path:
            candidates.append(Path(env_path).expanduser())
        candidates.extend([DEFAULT_USER_FILTER_PATH, REPO_LOCAL_FILTER_PATH])

    for candidate in candidates:
        if candidate.is_file():
            report = verify_filter(candidate, origin_path=origin_path, allow_unverified=allow_unverified)
            return candidate.resolve(), report

    searched = ", ".join(str(p) for p in candidates)
    raise ValueError(
        "Could not locate zotero.lua. Searched: "
        f"{searched}. Run `butterpaper filter fetch` or pass `--zotero-filter <path>`."
    )


def fetch_filter(
    dest: Path = DEFAULT_USER_FILTER_PATH,
    from_file: Path | None = None,
    origin_path: Path = FILTER_ORIGIN_PATH,
    allow_unverified: bool = False,
    force: bool = False,
) -> dict[str, object]:
    """Fetch (or import from a local file) and SHA256-verify zotero.lua into dest."""
    origin = load_filter_origin(origin_path)
    target = dest.expanduser().resolve()
    if target.exists() and not force:
        existing = verify_filter(target, origin_path=origin_path, allow_unverified=allow_unverified)
        return {**existing, "action": "already_present"}

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.download.tmp")
    try:
        if from_file is not None:
            source = from_file.expanduser().resolve()
            if not source.is_file():
                raise ValueError(f"Source zotero.lua does not exist: {source}")
            shutil.copyfile(source, tmp)
        else:
            request = urllib.request.Request(
                origin["url"],
                headers={"User-Agent": "butterpaper/0.2"},
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                tmp.write_bytes(response.read())
        report = verify_filter(tmp, origin_path=origin_path, allow_unverified=allow_unverified)
        tmp.replace(target)
        report["path"] = str(target)
        report["action"] = "imported" if from_file is not None else "downloaded"
        return report
    finally:
        tmp.unlink(missing_ok=True)
