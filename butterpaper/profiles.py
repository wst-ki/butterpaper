"""Format profile (skin) discovery and resolution."""
from __future__ import annotations

import json
import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROFILES_DIR = PACKAGE_ROOT / "profiles"
STYLES_DIR = PACKAGE_ROOT / "styles"
DEFAULT_PROFILE = "academic-zh"
DEFAULT_CSL_PATH = STYLES_DIR / "gbt7714-numeric-superscript.csl"


def user_profiles_dir() -> Path:
    """Return user-local profiles directory (overridable via BUTTERPAPER_PROFILES_DIR)."""
    override = os.environ.get("BUTTERPAPER_PROFILES_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "butterpaper" / "profiles"


def _load_profile_dir(profile_dir: Path, fallback_name: str, *, source: str) -> dict[str, object]:
    ref_path = profile_dir / "reference.docx"
    meta_path = profile_dir / "profile.json"
    meta: dict[str, object] = {}
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    csl_rel = meta.get("default_csl")
    csl_path: Path | None = None
    if isinstance(csl_rel, str) and csl_rel:
        candidate = (profile_dir / csl_rel).resolve()
        if not candidate.is_file():
            candidate = (PACKAGE_ROOT / csl_rel).resolve()
        if candidate.is_file():
            csl_path = candidate
    return {
        "name": meta.get("name", fallback_name),
        "source": source,
        "profile_dir": profile_dir,
        "description": meta.get("description", ""),
        "reference_docx": ref_path,
        "default_zotero_style": meta.get("default_zotero_style", "butterpaper-gbt7714-numeric-superscript"),
        "default_csl": meta.get("default_csl", ""),
        "default_csl_path": csl_path,
        "metadata": meta,
    }


def list_profiles() -> list[dict[str, object]]:
    """Return metadata for all built-in and user-local format profiles."""
    results: list[dict[str, object]] = []
    seen_names: set[str] = set()
    roots: list[tuple[str, Path]] = [("user", user_profiles_dir()), ("builtin", PROFILES_DIR)]
    for source, root in roots:
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir()):
            if not entry.is_dir():
                continue
            ref_path = entry / "reference.docx"
            if not ref_path.is_file():
                continue
            loaded = _load_profile_dir(entry, entry.name, source=source)
            name_str = str(loaded["name"])
            if name_str in seen_names:
                continue
            seen_names.add(name_str)
            results.append(
                {
                    "name": loaded["name"],
                    "source": source,
                    "profile_dir": str(entry),
                    "description": loaded["description"],
                    "reference_docx": str(ref_path),
                    "default_zotero_style": loaded["default_zotero_style"],
                    "default_csl": loaded["default_csl"],
                    "metadata": loaded["metadata"],
                }
            )
    return results


def get_profile(name: str = DEFAULT_PROFILE, *, base_dir: Path | None = None) -> dict[str, object]:
    """Resolve one format profile by directory path, user-local profile name, or built-in name."""
    raw_name = str(name)
    looks_like_path = (
        "/" in raw_name
        or "\\" in raw_name
        or raw_name.startswith((".", "~"))
    )

    candidate_dirs: list[tuple[str, Path]] = []
    expanded = Path(raw_name).expanduser()
    if expanded.is_absolute():
        candidate_dirs.append(("path", expanded))
    else:
        if base_dir is not None:
            candidate_dirs.append(("path", (base_dir / expanded).resolve()))
        candidate_dirs.append(("path", expanded.resolve()))

    if not looks_like_path:
        candidate_dirs.append(("user", user_profiles_dir() / raw_name))
        candidate_dirs.append(("builtin", PROFILES_DIR / raw_name))

    for source, profile_dir in candidate_dirs:
        if profile_dir.is_dir() and (profile_dir / "reference.docx").is_file():
            return _load_profile_dir(profile_dir, profile_dir.name, source=source)

    available = ", ".join(str(p["name"]) for p in list_profiles()) or "(none)"
    raise ValueError(f"Unknown format profile {name!r}. Available profiles: {available}")


def resolve_reference_docx(
    profile: str | None = None,
    reference_doc: Path | None = None,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Resolve the active Pandoc reference.docx path from explicit override or profile."""
    if reference_doc is not None:
        resolved = reference_doc.expanduser().resolve()
        if not resolved.is_file():
            raise ValueError(f"Reference DOCX does not exist: {resolved}")
        return resolved
    selected = get_profile(profile or DEFAULT_PROFILE, base_dir=base_dir)
    return Path(selected["reference_docx"])
