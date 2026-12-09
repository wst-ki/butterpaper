"""Unit tests for the public repository privacy and hygiene checker."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import check_public_hygiene as hygiene  # noqa: E402


def _make_docx_bytes(*, creator: str = "", body_text: str = "Clean text") -> bytes:
    buf = io.BytesIO()
    creator_xml = f"<dc:creator>{creator}</dc:creator>" if creator else "<dc:creator/>"
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "docProps/core.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"{creator_xml}"
            "</cp:coreProperties>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{body_text}</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    return buf.getvalue()


class PublicHygieneTests(unittest.TestCase):
    def test_forbidden_paths_and_allowed_exceptions(self):
        for bad in (
            "private/notes.md",
            "plan/1-summary.md",
            "plans/todo.md",
            "docs/讨论/notes.md",
            "docs/对话/log.md",
            "docs/参考文献/ref.bib",
            "docs/README.md",
            ".env",
            ".env.local",
            "auth.json",
            "config/my_token.json",
            ".DS_Store",
        ):
            self.assertIsNotNone(hygiene.is_forbidden_path(bad), msg=f"expected forbidden: {bad}")

        for good in (
            ".env.example",
            "docs/markdown-contract.md",
            "examples/minimal-paper/00-总控.md",
            "butterpaper/cli.py",
        ):
            self.assertIsNone(hygiene.is_forbidden_path(good), msg=f"expected allowed: {good}")

    def test_home_path_and_secret_detection(self):
        synthetic_mac_path = "/" + "Users" + "/alice/notes.md"
        synthetic_linux_path = "/" + "home" + "/bob/repo"
        synthetic_token = "ghp_" + "a" * 36

        self.assertTrue(
            hygiene.scan_entry("README.md", synthetic_mac_path.encode("utf-8"), blocklist=[])
        )
        self.assertTrue(
            hygiene.scan_entry("README.md", synthetic_linux_path.encode("utf-8"), blocklist=[])
        )
        self.assertTrue(
            hygiene.scan_entry("config.txt", synthetic_token.encode("utf-8"), blocklist=[])
        )
        self.assertEqual(
            hygiene.scan_entry("README.md", b"http://zotero.org/users/1/items/ABCD", blocklist=[]),
            [],
        )

    def test_custom_blocklist_loading_and_matching(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl = Path(tmp) / "blocklist.txt"
            bl.write_text("# comment\n\nSecretInternalHost\n", encoding="utf-8")
            rules = hygiene.load_blocklist_files([bl, Path(tmp) / "nonexistent.txt"])
            self.assertEqual(rules, ["SecretInternalHost"])
            hits = hygiene.scan_entry(
                "docs/spec.md",
                b"Deploy on secretinternalhost now.",
                blocklist=rules,
            )
            self.assertEqual(len(hits), 1)
            self.assertIn("blocklist", hits[0])

    def test_docx_core_metadata_and_bundled_reference_docx(self):
        dirty_docx = _make_docx_bytes(creator="Alice")
        hits = hygiene.scan_entry("sample.docx", dirty_docx, blocklist=[])
        self.assertTrue(any("dc:creator" in h for h in hits), hits)

        clean_docx = _make_docx_bytes(creator="")
        self.assertEqual(hygiene.scan_entry("sample.docx", clean_docx, blocklist=[]), [])

        ref_docx = ROOT / "butterpaper" / "profiles" / "academic-zh" / "reference.docx"
        self.assertEqual(
            hygiene.scan_entry(
                "butterpaper/profiles/academic-zh/reference.docx",
                ref_docx.read_bytes(),
                blocklist=[],
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
