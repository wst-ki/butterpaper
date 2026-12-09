"""Format profile (skin) discovery and resolution."""
from __future__ import annotations

import json
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROFILES_DIR = PACKAGE_ROOT / "profiles"
STYLES_DIR = PACKAGE_ROOT / "styles"
DEFAULT_PROFILE = "academic-zh"
DEFAULT_CSL_PATH = STYLES_DIR / "gbt7714-numeric-superscript.csl"


def list_profiles() -> list[dict[str, object]]:
    """Return metadata for all built-in format profiles."""
    results: list[dict[str, object]] = []
    if not PROFILES_DIR.is_dir():
        return results
    for entry in sorted(PROFILES_DIR.iterdir()):
        if not entry.is_dir():
            continue
        meta_path = entry / "profile.json"
        ref_path = entry / "reference.docx"
        if not ref_path.is_file():
            continue
        meta: dict[str, object] = {}
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        results.append(
            {
                "name": meta.get("name", entry.name),
                "description": meta.get("description", ""),
                "reference_docx": str(ref_path),
                "default_zotero_style": meta.get("default_zotero_style", ""),
                "default_csl": meta.get("default_csl", ""),
                "metadata": meta,
            }
        )
    return results


def get_profile(name: str = DEFAULT_PROFILE) -> dict[str, object]:
    """Resolve one built-in format profile by name."""
    profile_dir = PROFILES_DIR / name
    ref_path = profile_dir / "reference.docx"
    if not profile_dir.is_dir() or not ref_path.is_file():
        available = ", ".join(p["name"] for p in list_profiles()) or "(none)"
        raise ValueError(f"Unknown format profile {name!r}. Available profiles: {available}")
    meta_path = profile_dir / "profile.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    csl_rel = meta.get("default_csl")
    csl_path = (PACKAGE_ROOT / csl_rel).resolve() if isinstance(csl_rel, str) and csl_rel else None
    return {
        "name": meta.get("name", name),
        "description": meta.get("description", ""),
        "reference_docx": ref_path,
        "default_zotero_style": meta.get("default_zotero_style", "butterpaper-gbt7714-numeric-superscript"),
        "default_csl_path": csl_path if csl_path and csl_path.is_file() else None,
        "metadata": meta,
    }


def resolve_reference_docx(profile: str | None = None, reference_doc: Path | None = None) -> Path:
    """Resolve the active Pandoc reference.docx path from explicit override or profile."""
    if reference_doc is not None:
        resolved = reference_doc.expanduser().resolve()
        if not resolved.is_file():
            raise ValueError(f"Reference DOCX does not exist: {resolved}")
        return resolved
    selected = get_profile(profile or DEFAULT_PROFILE)
    return Path(selected["reference_docx"])
