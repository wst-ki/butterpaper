"""Unit tests for native Word comparison (`bp compare` and `bp build --compare-with`)."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from butterpaper import cli, compare
from butterpaper.docx_xml import find_pandoc


def _write_minimal_docx(
    path: Path,
    *,
    body_xml: str = "<w:p><w:r><w:t>Hello</w:t></w:r></w:p>",
    settings_xml: str = '<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>',
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc)
        zf.writestr("word/settings.xml", settings_xml)
    return path


class CompareTests(unittest.TestCase):
    def test_compare_docx_single_file_mocked_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = _write_minimal_docx(root / "v1.docx")
            rev = _write_minimal_docx(root / "v2.docx")
            out = root / "tracked.docx"

            calls: list[list[str]] = []

            def fake_runner(cmd, **kwargs):
                calls.append(cmd)
                target = Path(cmd[4])
                _write_minimal_docx(
                    target,
                    body_xml=(
                        "<w:p>"
                        '<w:del w:id="1"><w:r><w:delText>old</w:delText></w:r></w:del>'
                        '<w:ins w:id="2"><w:r><w:t>new ADDIN ZOTERO_ITEM ADDIN ZOTERO_BIBL</w:t></w:r></w:ins>'
                        "</w:p>"
                    ),
                    settings_xml=(
                        '<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                        'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
                        "<m:mathPr/></w:settings>"
                    ),
                )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            report = compare.compare_docx(
                orig,
                rev,
                out,
                author="Reviewer",
                detect_format_changes=False,
                force=False,
                runner=fake_runner,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0:2], ["osascript", "-"])
            self.assertEqual(calls[0][2], str(orig.resolve()))
            self.assertEqual(calls[0][3], str(rev.resolve()))
            self.assertEqual(calls[0][4], str(out.resolve()))
            self.assertEqual(calls[0][5], "v1.docx")
            self.assertEqual(calls[0][6], "Reviewer")
            self.assertEqual(calls[0][7], "false")

            self.assertEqual(report["insertions"], 1)
            self.assertEqual(report["deletions"], 1)
            self.assertEqual(report["zotero_citation_codes"], 1)
            self.assertEqual(report["zotero_bibliography_codes"], 1)
            self.assertTrue(report["has_math_pr"])
            self.assertFalse(report["detect_format_changes"])

            # Overwrite guard unless force=True
            with self.assertRaises(ValueError):
                compare.compare_docx(orig, rev, out, force=False, runner=fake_runner)

            report2 = compare.compare_docx(
                orig,
                rev,
                out,
                detect_format_changes=True,
                force=True,
                runner=fake_runner,
            )
            self.assertEqual(calls[1][7], "true")
            self.assertTrue(report2["detect_format_changes"])

    def test_compare_docx_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = _write_minimal_docx(root / "a.docx")
            b = _write_minimal_docx(root / "b.docx")
            txt = root / "note.txt"
            txt.write_text("hi", encoding="utf-8")

            with self.assertRaises(ValueError):
                compare.compare_docx(a, a)
            with self.assertRaises(ValueError):
                compare.compare_docx(root / "missing.docx", b)
            with self.assertRaises(ValueError):
                compare.compare_docx(a, txt)
            with self.assertRaises(ValueError):
                compare.compare_docx(a, b, a)
            with self.assertRaises(ValueError):
                compare.compare_docx(a, b, root / "out.txt")
            with self.assertRaises(ValueError):
                compare.compare_docx(a, b, root / "out.docx", timeout=0)

            with mock.patch.object(compare.sys, "platform", "linux"):
                with self.assertRaisesRegex(ValueError, "requires macOS"):
                    compare.compare_docx(a, b, root / "out.docx")

    def test_compare_directories_batch_and_lockfile_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d1 = root / "v1"
            d2 = root / "v2"
            out_dir = root / "out"
            _write_minimal_docx(d1 / "paper.docx")
            _write_minimal_docx(d1 / "appendix.docx")
            _write_minimal_docx(d1 / "only_v1.docx")
            _write_minimal_docx(d1 / "~$paper.docx")
            _write_minimal_docx(d2 / "paper.docx")
            _write_minimal_docx(d2 / "appendix.docx")
            _write_minimal_docx(d2 / "only_v2.docx")
            _write_minimal_docx(d2 / "~$appendix.docx")

            def fake_runner(cmd, **kwargs):
                _write_minimal_docx(Path(cmd[4]), body_xml="<w:p><w:ins><w:r><w:t>x</w:t></w:r></w:ins></w:p>")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            report = compare.compare_directories(
                d1,
                d2,
                out_dir,
                suffix="_rev",
                force=True,
                runner=fake_runner,
            )
            self.assertEqual(report["mode"], "directory")
            self.assertEqual(report["compared_count"], 2)
            self.assertEqual(report["only_in_original"], ["only_v1.docx"])
            self.assertEqual(report["only_in_revised"], ["only_v2.docx"])
            names = [Path(pair["output"]).name for pair in report["pairs"]]
            self.assertEqual(names, ["appendix_rev.docx", "paper_rev.docx"])

    def test_cli_compare_dispatch_and_mismatch_error(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["compare", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("butterpaper compare", buf.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d1 = root / "dir"
            d1.mkdir()
            f1 = _write_minimal_docx(root / "file.docx")
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc = cli.main(["compare", str(d1), str(f1)])
            self.assertEqual(rc, 1)
            self.assertIn("both be .docx files or both be directories", err.getvalue())

    @unittest.skipUnless(find_pandoc(), "pandoc not installed on this host")
    def test_build_compare_with_validation_and_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md = root / "paper.md"
            md.write_text("---\ntitle: Compare Hook Test\n---\n\n# Intro\n\nBody text.\n", encoding="utf-8")
            orig = _write_minimal_docx(root / "v1.docx")
            built = root / "v2.docx"
            cmp_out = root / "v1_to_v2.docx"

            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc_bad = cli.main(
                    [
                        "build",
                        str(md),
                        "-o",
                        str(built),
                        "--compare-output",
                        str(cmp_out),
                    ]
                )
            self.assertEqual(rc_bad, 2)
            self.assertIn("require --compare-with", err.getvalue())

            captured: list[tuple] = []

            def fake_compare(orig_arg, rev_arg, out_arg, **kwargs):
                captured.append((orig_arg, rev_arg, out_arg, kwargs))
                _write_minimal_docx(out_arg)
                return {
                    "output": str(out_arg),
                    "insertions": 3,
                    "deletions": 1,
                }

            buf = io.StringIO()
            with mock.patch("butterpaper.compare.compare_docx", side_effect=fake_compare):
                with redirect_stdout(buf):
                    rc = cli.main(
                        [
                            "build",
                            str(md),
                            "-o",
                            str(built),
                            "--compare-with",
                            str(orig),
                            "--compare-output",
                            str(cmp_out),
                            "--compare-author",
                            "CoAuthor",
                            "--force",
                        ]
                    )
            self.assertEqual(rc, 0)
            self.assertTrue(built.is_file())
            self.assertTrue(cmp_out.is_file())
            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0][0], orig.resolve())
            self.assertEqual(captured[0][1], built.resolve())
            self.assertEqual(captured[0][2], cmp_out.resolve())
            self.assertEqual(captured[0][3]["author"], "CoAuthor")
            self.assertIn("Comparison DOCX:", buf.getvalue())
            payload = json.loads(buf.getvalue().split("Comparison DOCX: ", 1)[1])
            self.assertEqual(payload["insertions"], 3)


if __name__ == "__main__":
    unittest.main()
