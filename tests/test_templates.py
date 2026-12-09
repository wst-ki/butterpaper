"""Tests for Word (.dotx/.docx) template inspection, compilation, and profile-driven builds."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
import re

from butterpaper import cli, profiles, templates
from butterpaper.convert import build_parser, run_build
from butterpaper.docx_xml import MC_NS, W, find_pandoc

EXAMPLES_ASSETS = Path(__file__).resolve().parent.parent / "examples" / "minimal-paper" / "assets"


def _make_synthetic_publisher_dotx(path: Path) -> None:
    """Create a synthetic Word .dotx template mimicking publisher style naming conventions."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="bin" ContentType="application/octet-stream"/>'
        '<Override PartName="/word/document.xml" '
        f'ContentType="{templates.TEMPLATE_MAIN_CT}"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/word/customizations.xml" '
        'ContentType="application/vnd.ms-word.keyMapCustomizations+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
        'Target="docProps/core.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.microsoft.com/office/2006/relationships/attachedToolbars" '
        'Target="attachedToolbars.bin"/>'
        "</Relationships>"
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties '
        'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>PublisherTemplate</dc:title>"
        "<dc:creator>Editorial Office</dc:creator>"
        "<cp:lastModifiedBy>Template Maintainer</cp:lastModifiedBy>"
        "</cp:coreProperties>"
    )
    document_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W[1:-1]}" '
        f'xmlns:mc="{MC_NS}" '
        'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
        'xmlns:w15="http://schemas.microsoft.com/office/2012/wordml" '
        'mc:Ignorable="w14 w15">'
        "<w:body>"
        '<w:p><w:pPr><w:pStyle w:val="Articletitle"/></w:pPr><w:r><w:t>Journal Template Sample Title</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="Paragraph"/></w:pPr><w:r><w:t>First paragraph instruction.</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="Newparagraph"/></w:pPr><w:r><w:t>Indented paragraph instruction.</w:t></w:r></w:p>'
        "<w:sectPr>"
        '<w:pgSz w:w="11901" w:h="16840"/>'
        '<w:pgMar w:top="1418" w:right="1701" w:bottom="1418" w:left="1701" w:header="709" w:footer="709" w:gutter="0"/>'
        "</w:sectPr>"
        "</w:body></w:document>"
    )
    styles_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{W[1:-1]}" '
        f'xmlns:mc="{MC_NS}" '
        'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
        'xmlns:w15="http://schemas.microsoft.com/office/2012/wordml" '
        'mc:Ignorable="w14 w15">'
        "<w:docDefaults><w:rPrDefault><w:rPr>"
        '<w:rFonts w:ascii="Times New Roman" w:eastAsia="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
        '<w:lang w:val="en-GB" w:eastAsia="en-GB"/>'
        "</w:rPr></w:rPrDefault></w:docDefaults>"
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:sz w:val="24"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Articletitle"><w:name w:val="Article title"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Authornames"><w:name w:val="Author names"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Affiliation"><w:name w:val="Affiliation"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Correspondencedetails"><w:name w:val="Correspondence details"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Abstract"><w:name w:val="Abstract"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Keywords"><w:name w:val="Keywords"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Paragraph"><w:name w:val="Paragraph"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Newparagraph"><w:name w:val="New paragraph"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:firstLine="720"/></w:pPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Displayedquotation"><w:name w:val="Displayed quotation"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Tabletitle"><w:name w:val="Table title"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Figurecaption"><w:name w:val="Figure caption"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Acknowledgements"><w:name w:val="Acknowledgements"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="References"><w:name w:val="References"/><w:basedOn w:val="Normal"/></w:style>'
        "</w:styles>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("docProps/core.xml", core_xml)
        z.writestr("word/document.xml", document_xml)
        z.writestr("word/styles.xml", styles_xml)
        z.writestr("word/attachedToolbars.bin", b"TOOLBAR")
        z.writestr("word/customizations.xml", "<customizations/>")


def _assert_valid_ooxml(testcase: unittest.TestCase, docx_path: Path) -> None:
    clean_ns_parts = {
        "[Content_Types].xml",
        "_rels/.rels",
        "docProps/custom.xml",
        "word/document.xml",
        "word/styles.xml",
        "word/_rels/document.xml.rels",
    }
    with zipfile.ZipFile(docx_path) as z:
        for member in z.namelist():
            if not member.endswith((".xml", ".rels")):
                continue
            raw = z.read(member).decode("utf-8", "replace")
            if member in clean_ns_parts:
                testcase.assertNotRegex(raw, r"\bns\d+:", f"Synthetic ns0/ns1 prefix in {docx_path.name}:{member}")
            m = re.search(r"<[^?!][^>]*mc:Ignorable=\"([^\"]+)\"[^>]*>", raw)
            if m:
                declared = set(re.findall(r"xmlns:([A-Za-z0-9_\-]+)=", m.group(0)))
                missing = [tok for tok in m.group(1).split() if tok not in declared]
                testcase.assertEqual(missing, [], f"Undeclared mc:Ignorable in {docx_path.name}:{member}: {missing}")
        if "docProps/custom.xml" in z.namelist():
            custom_raw = z.read("docProps/custom.xml").decode("utf-8", "replace")
            props = ET.fromstring(custom_raw.encode("utf-8"))
            if len(props):
                testcase.assertEqual([int(p.get("pid", "0")) for p in props], list(range(2, 2 + len(props))))
                testcase.assertIn('xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"', custom_raw)
        doc_root = ET.fromstring(z.read("word/document.xml"))
        visible_bookmarks = [
            bm.get(f"{W}name", "")
            for bm in doc_root.iter(f"{W}bookmarkStart")
            if not bm.get(f"{W}name", "").startswith("_")
        ]
        testcase.assertEqual(visible_bookmarks, [], f"Unreferenced visible bookmarks remain: {visible_bookmarks}")


class TemplateAdapterTests(unittest.TestCase):
    def test_inspect_and_adapt_synthetic_dotx_and_validate_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dotx = root / "synthetic.dotx"
            _make_synthetic_publisher_dotx(dotx)

            report = templates.inspect_template(dotx)
            self.assertEqual(report["source_type"], "dotx")
            self.assertEqual(report["detected_locale"], "en-GB")
            self.assertEqual(report["page"]["text_width_twips"], 8499)
            self.assertEqual(report["recommended_first_paragraph_indent"], "preserve_template")
            smap = report["suggested_style_map"]
            self.assertEqual(smap["Title"], "Articletitle")
            self.assertEqual(smap["Author"], "Authornames")
            self.assertEqual(smap["FirstParagraph"], "Paragraph")
            self.assertEqual(smap["BodyText"], "Newparagraph")
            self.assertEqual(smap["BlockText"], "Displayedquotation")
            self.assertEqual(smap["TableCaption"], "Tabletitle")
            self.assertEqual(smap["ImageCaption"], "Figurecaption")
            self.assertEqual(smap["Bibliography"], "References")
            extra_ids = {item["style_id"] for item in report["extra_semantic_styles"]}
            self.assertTrue({"Affiliation", "Correspondencedetails", "Keywords", "Acknowledgements"} <= extra_ids)

            out_dir = root / "profiles" / "syn-journal"
            with self.assertRaises(ValueError):
                templates.adapt_template(dotx, out_dir, style_map_override={"Title": "MissingStyleId"})

            adapted = templates.adapt_template(dotx, out_dir, name="syn-journal")
            self.assertEqual(adapted["profile_name"], "syn-journal")
            ref_docx = Path(adapted["reference_docx"])
            self.assertTrue(ref_docx.is_file())
            self.assertTrue(Path(adapted["starter_md"]).is_file())

            with zipfile.ZipFile(ref_docx) as z:
                names = set(z.namelist())
                self.assertNotIn("word/attachedToolbars.bin", names)
                self.assertNotIn("word/customizations.xml", names)
                ct = z.read("[Content_Types].xml").decode("utf-8")
                self.assertIn(templates.DOCUMENT_MAIN_CT, ct)
                self.assertNotIn(templates.TEMPLATE_MAIN_CT, ct)
                doc_xml = ET.fromstring(z.read("word/document.xml"))
                body = doc_xml.find(f"{W}body")
                self.assertEqual([c.tag for c in list(body)], [f"{W}p", f"{W}sectPr"])
                core_xml = z.read("docProps/core.xml").decode("utf-8")
                self.assertNotIn("Editorial Office", core_xml)
                self.assertNotIn("Template Maintainer", core_xml)
                styles_root = ET.fromstring(z.read("word/styles.xml"))
                style_ids = {s.get(f"{W}styleId") for s in styles_root.findall(f"{W}style")}
                self.assertTrue({"CaptionedFigure", "Figure", "TableNote", "AbstractTitle", "Compact"} <= style_ids)
            _assert_valid_ooxml(self, ref_docx)

    def test_rejects_macro_enabled_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            dotm = Path(tmp) / "macro.dotm"
            _make_synthetic_publisher_dotx(dotm)
            with self.assertRaises(ValueError):
                templates.inspect_template(dotm)

    def test_cli_template_and_user_profiles_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dotx = root / "journal.dotx"
            _make_synthetic_publisher_dotx(dotx)
            user_dir = root / "user_profiles"
            prev = os.environ.get("BUTTERPAPER_PROFILES_DIR")
            os.environ["BUTTERPAPER_PROFILES_DIR"] = str(user_dir)
            try:
                self.assertEqual(cli.main(["template", "inspect", str(dotx)]), 0)
                self.assertEqual(cli.main(["template", "adapt", str(dotx), "--name", "my-journal"]), 0)
                loaded = profiles.get_profile("my-journal")
                self.assertEqual(loaded["source"], "user")
                listed_names = {p["name"] for p in profiles.list_profiles()}
                self.assertIn("my-journal", listed_names)
                self.assertIn("academic-zh", listed_names)
            finally:
                if prev is None:
                    os.environ.pop("BUTTERPAPER_PROFILES_DIR", None)
                else:
                    os.environ["BUTTERPAPER_PROFILES_DIR"] = prev

    def test_end_to_end_build_with_adapted_profile(self):
        if not find_pandoc():
            self.skipTest("pandoc is required for end-to-end profile build test")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dotx = root / "publisher.dotx"
            _make_synthetic_publisher_dotx(dotx)
            prof_dir = root / "templates" / "ijgis-like"
            templates.adapt_template(dotx, prof_dir, name="ijgis-like")

            assets = root / "assets"
            assets.mkdir()
            shutil.copyfile(EXAMPLES_ASSETS / "demo-fig1.png", assets / "demo-fig1.png")

            bib = root / "refs.bib"
            bib.write_text(
                "@article{citekey2024,\n"
                "  author = {Smith, Alice},\n"
                "  title = {Structured Publishing},\n"
                "  journal = {GIS Journal},\n"
                "  year = {2024}\n"
                "}\n",
                encoding="utf-8",
            )
            md = root / "paper.md"
            starter = (prof_dir / "starter.md").read_text(encoding="utf-8")
            md.write_text(
                starter.replace("bp_profile: ijgis-like", "bp_profile: ./templates/ijgis-like").replace(
                    "bp_mode: live",
                    "bp_mode: plain\nbp_bibliography: refs.bib\nbp_output: out.docx",
                ),
                encoding="utf-8",
            )
            args = build_parser().parse_args([str(md)])
            self.assertEqual(run_build(args), 0)

            out_docx = root / "out.docx"
            self.assertTrue(out_docx.is_file())
            with zipfile.ZipFile(out_docx) as z:
                doc_root = ET.fromstring(z.read("word/document.xml"))
                custom_names = (
                    {el.get("name") for el in ET.fromstring(z.read("docProps/custom.xml"))}
                    if "docProps/custom.xml" in z.namelist()
                    else set()
                )
            p_styles = [
                p.find(f"{W}pPr/{W}pStyle").get(f"{W}val")
                for p in doc_root.findall(f"{W}body/{W}p")
                if p.find(f"{W}pPr/{W}pStyle") is not None
            ]
            for expected in (
                "Articletitle",
                "Authornames",
                "Affiliation",
                "Correspondencedetails",
                "Abstract",
                "Keywords",
                "Heading1",
                "Paragraph",
                "Newparagraph",
                "Displayedquotation",
                "Figurecaption",
                "Tabletitle",
                "TableNote",
                "References",
            ):
                self.assertIn(expected, p_styles, f"Missing mapped style {expected} in {p_styles}")
            self.assertLess(p_styles.index("Affiliation"), p_styles.index("Abstract"))
            self.assertLess(p_styles.index("Abstract"), p_styles.index("Keywords"))

            # Ensure FirstParagraph vs BodyText distinction preserved (FirstParagraph NOT merged into BodyText)
            content_tbl = [
                t for t in doc_root.findall(f"{W}body/{W}tbl") if t.find(f".//{{http://schemas.openxmlformats.org/officeDocument/2006/math}}oMathPara") is None
            ][0]
            tbl_pr = content_tbl.find(f"{W}tblPr")
            self.assertEqual(tbl_pr.find(f"{W}tblLayout").get(f"{W}type"), "fixed")
            self.assertEqual(tbl_pr.find(f"{W}tblW").get(f"{W}w"), "8499")
            self.assertEqual(tbl_pr.find(f"{W}jc").get(f"{W}val"), "center")
            for tc in content_tbl.findall(f".//{W}tc"):
                self.assertEqual(tc.find(f"{W}p/{W}pPr/{W}jc").get(f"{W}val"), "center")

            self.assertFalse(any(name.startswith("bp_") or name in {"bibliography", "csl"} for name in custom_names))
            _assert_valid_ooxml(self, out_docx)


if __name__ == "__main__":
    unittest.main()
