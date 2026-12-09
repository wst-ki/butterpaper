"""Tests for zero-dependency DOCX helpers, profiles, figure/table SEQ/REF fields, and filter pinning."""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from butterpaper import convert, profiles, tables, zotero_bridge, zotero_filter
from butterpaper.docx_xml import M, W, docx_text_width_mm, docx_text_width_twips, field_runs, paragraph_text


def _make_minimal_docx(path: Path, body_xml: str) -> None:
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "<w:body>"
        f"{body_xml}"
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:bottom="1440" w:left="1800" w:right="1800"/></w:sectPr>'
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc.encode("utf-8"))
        z.writestr(
            "[Content_Types].xml",
            b'<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        z.writestr(
            "_rels/.rels",
            b'<?xml version="1.0" encoding="utf-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>',
        )


class ProfileAndReferenceStyleTests(unittest.TestCase):
    def test_default_profile_resolves_and_has_expected_width(self):
        prof = profiles.get_profile("academic-zh")
        ref = Path(prof["reference_docx"])
        self.assertTrue(ref.is_file())
        self.assertEqual(docx_text_width_twips(ref), 8306)
        self.assertAlmostEqual(docx_text_width_mm(ref), 146.5086, places=3)

    def test_default_reference_styles_hierarchy_and_bibliography_fixed(self):
        ref = profiles.resolve_reference_docx("academic-zh")
        with zipfile.ZipFile(ref) as z:
            self.assertIsNone(z.testzip())
            styles = ET.fromstring(z.read("word/styles.xml"))
        by_id = {s.get(W + "styleId"): s for s in styles.findall(W + "style")}

        def font_sz(style_id: str) -> int:
            return int(by_id[style_id].find(f"{W}rPr/{W}sz").get(W + "val"))

        # Title > Heading1 > Heading2 > Heading3 > Heading4 == BodyText
        self.assertEqual(font_sz("Title"), 36)
        self.assertEqual(font_sz("Heading1"), 32)
        self.assertEqual(font_sz("Heading2"), 28)
        self.assertEqual(font_sz("Heading3"), 26)
        self.assertEqual(font_sz("Heading4"), 24)
        self.assertGreater(font_sz("Title"), font_sz("Heading1"))
        self.assertGreater(font_sz("Heading2"), font_sz("Heading3"))

        # Heading4 must have explicit Latin and East-Asia fonts and no italic
        h4_rpr = by_id["Heading4"].find(f"{W}rPr")
        h4_fonts = h4_rpr.find(f"{W}rFonts")
        self.assertEqual(h4_fonts.get(W + "ascii"), "Times New Roman")
        self.assertEqual(h4_fonts.get(W + "eastAsia"), "宋体")
        self.assertEqual(h4_rpr.find(f"{W}i").get(W + "val"), "0")

        # Bibliography uses hanging indent + matching 420 twips tab stop, not firstLine
        bib_ind = by_id["Bibliography"].find(f"{W}pPr/{W}ind")
        self.assertIsNotNone(bib_ind)
        self.assertIsNone(bib_ind.get(W + "firstLine"))
        self.assertEqual(bib_ind.get(W + "hanging"), "420")
        self.assertEqual(bib_ind.get(W + "left"), "420")
        bib_tab = by_id["Bibliography"].find(f"{W}pPr/{W}tabs/{W}tab")
        self.assertIsNotNone(bib_tab)
        self.assertEqual(bib_tab.get(W + "val"), "left")
        self.assertEqual(bib_tab.get(W + "pos"), "420")

        # Figure, CaptionedFigure, and ImageCaption are centered with zero firstLine indent
        for style_id in ("Figure", "CaptionedFigure", "ImageCaption"):
            ppr = by_id[style_id].find(f"{W}pPr")
            self.assertEqual(ppr.find(f"{W}jc").get(W + "val"), "center")
            self.assertEqual(ppr.find(f"{W}ind").get(W + "firstLine"), "0")

        # Table style defines centered three-line rules (12 / 6 / 12)
        tbl_borders = by_id["Table"].find(f"{W}tblPr/{W}tblBorders")
        self.assertEqual(tbl_borders.find(f"{W}top").get(W + "sz"), "12")
        self.assertEqual(tbl_borders.find(f"{W}bottom").get(W + "sz"), "12")
        self.assertEqual(by_id["Table"].find(f"{W}tblPr/{W}jc").get(W + "val"), "center")

        # FirstParagraph inherits BodyText indent (no own ind)
        self.assertIsNone(by_id["FirstParagraph"].find(f"{W}pPr/{W}ind"))

    def test_csl_has_no_project_coupling(self):
        csl_path = profiles.DEFAULT_CSL_PATH
        text = csl_path.read_text(encoding="utf-8")
        self.assertIn("http://www.zotero.org/styles/butterpaper-gbt7714-numeric-superscript", text)
        self.assertIn("http://creativecommons.org/licenses/by-sa/3.0/", text)
        self.assertNotIn("/Users/", text)

    def test_prepare_pandoc_csl_normalizes_dual_layout_without_mutating_source(self):
        csl_ns = "http://purl.org/net/xbiblio/csl"
        orig_root = ET.fromstring(profiles.DEFAULT_CSL_PATH.read_bytes())
        self.assertEqual(len(orig_root.find(f"{{{csl_ns}}}bibliography").findall(f"{{{csl_ns}}}layout")), 2)
        with tempfile.TemporaryDirectory() as tmp:
            resolved, temp_path = convert._prepare_pandoc_csl(profiles.DEFAULT_CSL_PATH, Path(tmp))
            self.assertIsNotNone(temp_path)
            self.assertEqual(resolved, temp_path)
            norm_root = ET.fromstring(resolved.read_bytes())
            self.assertEqual(len(norm_root.find(f"{{{csl_ns}}}bibliography").findall(f"{{{csl_ns}}}layout")), 1)
            # Source CSL must remain untouched
            orig_after = ET.fromstring(profiles.DEFAULT_CSL_PATH.read_bytes())
            self.assertEqual(len(orig_after.find(f"{{{csl_ns}}}bibliography").findall(f"{{{csl_ns}}}layout")), 2)


class FigureAndTableFieldTests(unittest.TestCase):
    def test_figure_fields_use_bp_bookmark_and_preserve_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "fig.docx"
            _make_minimal_docx(
                docx,
                "<w:p><w:r><w:t>如图1和Fig. 1所示。</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>DOCX_FIGURE_CAPTION_1</w:t></w:r></w:p>",
            )
            fig_meta = [
                {
                    "number": 1,
                    "image": Path(tmp) / "dummy.png",
                    "caption": "研究区位置示意",
                    "title_en": "Location of the study area",
                    "width_mm": 120.0,
                    "reference_prefixes": ["图", "Fig.", "Figure"],
                    "caption_label": "图",
                    "english_caption_label": "Fig.",
                    "sequence": "Figure",
                }
            ]
            convert.add_figure_fields(docx, fig_meta)
            info = zotero_bridge.inspect_docx(docx)
            self.assertEqual(info["figure_bookmarks"], ["_BPFigure1"])
            self.assertEqual(info["seq_fields"], 1)
            self.assertEqual(info["ref_fields"], 3)  # 图1 + Fig. 1 + English caption

            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            paras = [paragraph_text(p) for p in root.findall(f".//{W}body/{W}p")]
            self.assertEqual(paras[0], "如图1和Fig. 1所示。")
            self.assertEqual(paras[1], "图1 研究区位置示意")
            self.assertEqual(paras[2], "Fig. 1. Location of the study area")

    def test_table_fields_sequential_binding_and_prefix_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "tbl.docx"
            _make_minimal_docx(
                docx,
                "<w:p><w:r><w:t>结果见表1及Table 1汇总。</w:t></w:r></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>指标</w:t></w:r></w:p></w:tc></w:tr></w:tbl>",
            )
            tbl_meta = [
                {
                    "number": 1,
                    "caption": "核心指标对比",
                    "title_en": "Comparison of core indicators",
                    "reference_prefixes": ["表", "Table", "Tab."],
                    "caption_label": "表",
                    "english_caption_label": "Table",
                    "sequence": "Table",
                }
            ]
            tables.add_table_fields(docx, tbl_meta, explicit_anchors=False)
            info = zotero_bridge.inspect_docx(docx)
            self.assertEqual(info["table_bookmarks"], ["_BPTable1"])
            self.assertEqual(info["seq_fields"], 1)
            self.assertEqual(info["ref_fields"], 3)  # 表1 + Table 1 + English caption
            self.assertEqual(info["content_tables"], 1)

            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            body_children = list(root.find(W + "body"))
            # Order: prose p, zh caption p, en caption p, table, sectPr
            self.assertEqual(body_children[0].tag, W + "p")
            self.assertEqual(body_children[1].tag, W + "p")
            self.assertEqual(body_children[2].tag, W + "p")
            self.assertEqual(body_children[3].tag, W + "tbl")
            self.assertEqual(paragraph_text(body_children[0]), "结果见表1及Table 1汇总。")
            self.assertEqual(paragraph_text(body_children[1]), "表1 核心指标对比")
            self.assertEqual(paragraph_text(body_children[2]), "Table 1. Comparison of core indicators")

    def test_table_fields_explicit_anchors_and_existing_zotero_field_untouched(self):
        md = (
            "结果见表1。\n\n"
            "Table: [table:1]\n\n"
            "| A | B |\n|---|---|\n| 1 | 2 |\n"
        )
        tbl_meta = [
            {
                "number": 1,
                "caption": "实验参数",
                "title_en": None,
                "reference_prefixes": ["表", "Table", "Tab."],
                "caption_label": "表",
                "english_caption_label": "Table",
                "sequence": "Table",
            }
        ]
        transformed, used = tables.prepare_table_anchors_in_markdown(md, tbl_meta)
        self.assertTrue(used)
        self.assertIn("Table: DOCX_TABLE_CAPTION_1", transformed)

        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "tbl_zot.docx"
            # Put a Zotero citation whose cached text literally contains "表1" — it must NOT be touched!
            zot_code = 'ADDIN ZOTERO_ITEM CSL_CITATION {"citationID":"id1","citationItems":[{"id":"1","uris":["http://zotero.org/users/1/items/AAAAAAAA"]}]}'
            zot_xml = "".join(ET.tostring(r, encoding="unicode") for r in field_runs(zot_code, "[表1]", None))
            _make_minimal_docx(
                docx,
                f"<w:p><w:r><w:t>结果见表1</w:t></w:r>{zot_xml}<w:r><w:t>。</w:t></w:r></w:p>"
                "<w:p><w:pPr><w:pStyle w:val=\"TableCaption\"/></w:pPr><w:r><w:t>DOCX_TABLE_CAPTION_1</w:t></w:r></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>",
            )
            tables.add_table_fields(docx, tbl_meta, explicit_anchors=True)
            info = zotero_bridge.inspect_docx(docx)
            self.assertEqual(info["citation_fields"], 1)
            self.assertEqual(info["seq_fields"], 1)
            self.assertEqual(info["ref_fields"], 1)  # Only prose 表1, NOT inside Zotero field!

    def test_equation_tags_and_table_order_do_not_collide(self):
        labels = convert.equation_tags("$$\ny = ax + b \\tag{1}\n$$\n\n$$\nz = 1 \\tag*{A.1}\n$$\n")
        self.assertEqual(labels, ["(1)", "A.1"])

        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "eq.docx"
            _make_minimal_docx(
                docx,
                "<w:p><w:r><w:t>见表1。</w:t></w:r></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>数据</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
                "<w:p><m:oMathPara><m:oMath/></m:oMathPara></w:p>",
            )
            tbl_meta = [
                {
                    "number": 1,
                    "caption": "数据表",
                    "title_en": None,
                    "reference_prefixes": ["表"],
                    "caption_label": "表",
                    "english_caption_label": "Table",
                    "sequence": "Table",
                }
            ]
            tables.add_table_fields(docx, tbl_meta, explicit_anchors=False)
            convert.restore_equation_tags(docx, ["(1)"])
            info = zotero_bridge.inspect_docx(docx)
            self.assertEqual(info["content_tables"], 1)
            self.assertEqual(info["equation_tables"], 1)
            self.assertEqual(info["table_bookmarks"], ["_BPTable1"])
            self.assertEqual(info["equation_bookmarks"], ["_BPEquation1"])

    def test_cross_run_cjk_split_figure_and_table_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "split.docx"
            _make_minimal_docx(
                docx,
                "<w:p>"
                '<w:r><w:rPr><w:rFonts w:hint="eastAsia"/></w:rPr><w:t>如图1所示（见</w:t></w:r>'
                '<w:r><w:t xml:space="preserve"> Fig. </w:t></w:r>'
                '<w:r><w:rPr><w:rFonts w:hint="eastAsia"/></w:rPr><w:t>1），另见</w:t></w:r>'
                '<w:r><w:t xml:space="preserve"> Table</w:t></w:r>'
                '<w:r><w:rPr><w:rFonts w:hint="eastAsia"/></w:rPr><w:t> 1）。</w:t></w:r>'
                "</w:p>"
                "<w:p><w:r><w:t>DOCX_FIGURE_CAPTION_1</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>DOCX_TABLE_CAPTION_1</w:t></w:r></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>",
            )
            fig_meta = [
                {
                    "number": 1,
                    "image": Path(tmp) / "dummy.png",
                    "caption": "示意图",
                    "title_en": None,
                    "width_mm": 110.0,
                    "reference_prefixes": ["图", "Fig.", "Figure"],
                    "caption_label": "图",
                    "english_caption_label": "Fig.",
                    "sequence": "Figure",
                }
            ]
            tbl_meta = [
                {
                    "number": 1,
                    "caption": "指标表",
                    "title_en": None,
                    "reference_prefixes": ["表", "Table", "Tab."],
                    "caption_label": "表",
                    "english_caption_label": "Table",
                    "sequence": "Table",
                }
            ]
            convert.add_figure_fields(docx, fig_meta)
            tables.add_table_fields(docx, tbl_meta, explicit_anchors=True)
            info = zotero_bridge.inspect_docx(docx)
            self.assertEqual(info["ref_fields"], 3)  # 图1 + split Fig. 1 + split Table 1
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            first_p = root.find(f".//{W}body/{W}p")
            self.assertEqual(paragraph_text(first_p), "如图1所示（见 Fig. 1），另见 Table 1）。")

    def test_table_notes_and_academic_zh_style(self):
        with zipfile.ZipFile(profiles.resolve_reference_docx()) as z:
            styles_root = ET.fromstring(z.read("word/styles.xml"))
        table_note_style = next(
            (s for s in styles_root.findall(f"{W}style") if s.get(f"{W}styleId") == "TableNote"),
            None,
        )
        self.assertIsNotNone(table_note_style)

        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "notes.docx"
            _make_minimal_docx(
                docx,
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
                "<w:p><w:r><w:t>注：统计口径一致。</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Note: Source verified.</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>正文段落不应受影响。</w:t></w:r></w:p>",
            )
            styled = tables.apply_table_notes(docx)
            self.assertEqual(styled, 2)
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            paras = root.findall(f"{W}body/{W}p")
            for p in paras[:2]:
                ind = p.find(f"{W}pPr/{W}ind")
                self.assertEqual(ind.get(f"{W}firstLine"), "0")
                sz = p.find(f"{W}r/{W}rPr/{W}sz")
                self.assertEqual(sz.get(f"{W}val"), "19")
            self.assertIsNone(paras[2].find(f"{W}pPr"))

    def test_equation_seq_and_explicit_prefix_ref_preserve_omml_and_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "eq_refs.docx"
            _make_minimal_docx(
                docx,
                "<w:p>"
                '<w:r><w:t>如式（1）所示（see Eq. </w:t></w:r>'
                '<w:r><w:t>(1)），但列表 (1) 第一项不应误改，附录式 (A.1) 保持静态。</w:t></w:r>'
                "</w:p>"
                "<w:p><m:oMathPara><m:oMath><m:r><m:t>y=ax+b</m:t></m:r></m:oMath></m:oMathPara></w:p>"
                "<w:p><m:oMathPara><m:oMath><m:r><m:t>z=1</m:t></m:r></m:oMath></m:oMathPara></w:p>",
            )
            convert.restore_equation_tags(docx, ["(1)", "A.1"])
            info = zotero_bridge.inspect_docx(docx)
            self.assertEqual(info["equation_bookmarks"], ["_BPEquation1"])
            self.assertEqual(info["seq_fields"], 1)
            self.assertEqual(info["ref_fields"], 2)  # 式（1） + Eq. (1), NOT bare (1)
            self.assertEqual(info["equation_tables"], 2)

            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            first_p = root.find(f"{W}body/{W}p")
            self.assertEqual(
                paragraph_text(first_p),
                "如式（1）所示（see Eq. (1)），但列表 (1) 第一项不应误改，附录式 (A.1) 保持静态。",
            )
            eq_tables = root.findall(f"{W}body/{W}tbl")
            self.assertIsNotNone(eq_tables[0].find(f".//{M}oMathPara"))
            self.assertEqual(paragraph_text(eq_tables[1]), "A.1")

    def test_format_content_tables_centers_and_stretches_three_line_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "tbl_fmt.docx"
            _make_minimal_docx(
                docx,
                '<w:tbl>'
                '<w:tblPr><w:tblStyle w:val="Table"/><w:tblW w:type="auto" w:w="0"/></w:tblPr>'
                '<w:tblGrid><w:gridCol w:w="2640"/><w:gridCol w:w="2640"/><w:gridCol w:w="2640"/></w:tblGrid>'
                '<w:tr><w:trPr><w:tblHeader w:val="on"/></w:trPr>'
                '<w:tc><w:tcPr/><w:p><w:r><w:t>指标</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:tcPr/><w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:t>数值</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:tcPr/><w:p><w:r><w:t>单位</w:t></w:r></w:p></w:tc>'
                '</w:tr>'
                '<w:tr>'
                '<w:tc><w:tcPr/><w:p><w:r><w:t>一致性</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:tcPr/><w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:t>100</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:tcPr/><w:p><w:r><w:t>%</w:t></w:r></w:p></w:tc>'
                '</w:tr>'
                '</w:tbl>',
            )
            self.assertEqual(tables.format_content_tables(docx), 1)
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            tbl = root.find(f"{W}body/{W}tbl")
            tbl_pr = tbl.find(f"{W}tblPr")
            self.assertEqual(tbl_pr.find(f"{W}tblW").get(f"{W}w"), "8306")
            self.assertEqual(tbl_pr.find(f"{W}jc").get(f"{W}val"), "center")
            self.assertEqual(tbl_pr.find(f"{W}tblLayout").get(f"{W}type"), "fixed")
            borders = tbl_pr.find(f"{W}tblBorders")
            self.assertEqual(borders.find(f"{W}top").get(f"{W}sz"), "12")
            self.assertEqual(borders.find(f"{W}bottom").get(f"{W}sz"), "12")
            cols = [int(c.get(f"{W}w")) for c in tbl.findall(f"{W}tblGrid/{W}gridCol")]
            self.assertEqual(sum(cols), 8306)
            rows = tbl.findall(f"{W}tr")
            first_cell = rows[0].find(f"{W}tc")
            self.assertEqual(first_cell.find(f"{W}tcPr/{W}tcBorders/{W}bottom").get(f"{W}sz"), "6")
            hdr_rpr = first_cell.find(f"{W}p/{W}r/{W}rPr")
            self.assertIsNotNone(hdr_rpr.find(f"{W}b"))
            self.assertEqual(hdr_rpr.find(f"{W}sz").get(f"{W}val"), "21")
            # Default cell_align="center" centers all header and body cells
            for tr in rows:
                for tc in tr.findall(f"{W}tc"):
                    self.assertEqual(tc.find(f"{W}p/{W}pPr/{W}jc").get(f"{W}val"), "center")

            # Explicit cell_align="preserve" keeps per-column alignment
            self.assertEqual(tables.format_content_tables(docx, cell_align="preserve"), 1)
            with zipfile.ZipFile(docx) as z:
                preserved_root = ET.fromstring(z.read("word/document.xml"))
            preserved_rows = preserved_root.findall(f"{W}body/{W}tbl/{W}tr")
            self.assertEqual(preserved_rows[1].findall(f"{W}tc")[1].find(f"{W}p/{W}pPr/{W}jc").get(f"{W}val"), "center")

    def test_sanitize_custom_properties_preserves_zotero_pref(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "custom_props.docx"
            _make_minimal_docx(docx, "<w:p><w:r><w:t>Hello</w:t></w:r></w:p>")
            custom_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
                'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
                '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="bp_bibliography"><vt:lpwstr>refs.bib</vt:lpwstr></property>'
                '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="3" name="bibliography"><vt:lpwstr>/abs/path/refs.bib</vt:lpwstr></property>'
                '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="4" name="csl"><vt:lpwstr>/abs/path/style.csl</vt:lpwstr></property>'
                '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="5" name="ZOTERO_PREF_1"><vt:lpwstr>&lt;data/&gt;</vt:lpwstr></property>'
                "</Properties>"
            )
            with zipfile.ZipFile(docx, "a") as z:
                z.writestr("docProps/custom.xml", custom_xml)
            self.assertEqual(convert.sanitize_custom_properties(docx), 3)
            with zipfile.ZipFile(docx) as z:
                custom_raw = z.read("docProps/custom.xml").decode("utf-8")
                props = ET.fromstring(custom_raw.encode("utf-8"))
            self.assertEqual([el.get("name") for el in props], ["ZOTERO_PREF_1"])
            self.assertEqual([el.get("pid") for el in props], ["2"])
            self.assertNotIn("ns0:", custom_raw)
            self.assertIn("xmlns:vt=", custom_raw)

    def test_strip_unreferenced_visible_bookmarks_keeps_referenced_and_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "bookmarks.docx"
            _make_minimal_docx(
                docx,
                '<w:bookmarkStart w:id="1" w:name="introduction"/>'
                '<w:p><w:r><w:t>1 Intro</w:t></w:r></w:p>'
                '<w:bookmarkEnd w:id="1"/>'
                '<w:bookmarkStart w:id="2" w:name="sec2"/>'
                '<w:p><w:r><w:t>2 Sec</w:t></w:r></w:p>'
                '<w:bookmarkEnd w:id="2"/>'
                '<w:p><w:hyperlink w:anchor="sec2"><w:r><w:t>See 2</w:t></w:r></w:hyperlink></w:p>'
                '<w:p><w:bookmarkStart w:id="3" w:name="_BPFigure1"/><w:r><w:t>Fig 1</w:t></w:r><w:bookmarkEnd w:id="3"/></w:p>',
            )
            self.assertEqual(convert.strip_unreferenced_visible_bookmarks(docx), 1)
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            names = [el.get(f"{W}name") for el in root.iter(f"{W}bookmarkStart")]
            self.assertEqual(names, ["sec2", "_BPFigure1"])
            end_ids = [el.get(f"{W}id") for el in root.iter(f"{W}bookmarkEnd")]
            self.assertEqual(end_ids, ["2", "3"])

    def test_restore_fields_writes_clean_opc_namespaces_and_sequential_pids(self):
        from butterpaper import zotero_bridge

        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "restore_clean.docx"
            _make_minimal_docx(docx, "<w:p><w:r><w:t>ZOTEROBRIDGEc0001END</w:t></w:r></w:p>")
            prop_xml = (
                '<cp:property xmlns:cp="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
                'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes" '
                'fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="9" name="ZOTERO_PREF_1">'
                "<vt:lpwstr>&lt;data/&gt;</vt:lpwstr></cp:property>"
            )
            zotero_bridge.restore_fields(
                docx,
                {
                    "fields": [
                        {
                            "id": "c0001",
                            "field_code": 'ADDIN ZOTERO_ITEM CSL_CITATION {"citationID":"c1","citationItems":[{"id":1}]}',
                            "cached_text": "[1]",
                        }
                    ],
                    "custom_properties": [prop_xml],
                },
            )
            with zipfile.ZipFile(docx) as z:
                for member in ("[Content_Types].xml", "_rels/.rels", "docProps/custom.xml"):
                    raw = z.read(member).decode("utf-8")
                    self.assertNotIn("ns0:", raw, f"Unexpected ns0: in {member}")
                    self.assertNotIn("ns1:", raw, f"Unexpected ns1: in {member}")
                props = ET.fromstring(z.read("docProps/custom.xml"))
                self.assertEqual([p.get("pid") for p in props], ["2"])

    def test_ascii_captions_and_english_live_bibliography_heading_reuse(self):
        from butterpaper import zotero_bridge

        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "en_captions.docx"
            img = Path(tmp) / "pic.png"
            img.write_bytes(b"PNG")
            _make_minimal_docx(
                docx,
                '<w:p><w:pPr><w:pStyle w:val="ImageCaption"/></w:pPr><w:r><w:t>DOCX_FIGURE_CAPTION_1</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="TableCaption"/></w:pPr><w:r><w:t>DOCX_TABLE_CAPTION_1</w:t></w:r></w:p>'
                '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
                '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>References</w:t></w:r></w:p>',
            )
            convert.add_figure_fields(
                docx,
                [
                    {
                        "number": 1,
                        "image": img,
                        "caption": "Study area.",
                        "title_en": None,
                        "width_mm": 100.0,
                        "reference_prefixes": ["Fig.", "Figure"],
                        "caption_label": "Figure",
                        "english_caption_label": "Fig.",
                        "sequence": "Figure",
                    }
                ],
                require_references=False,
            )
            tables.add_table_fields(
                docx,
                [
                    {
                        "number": 1,
                        "caption": "Model metrics.",
                        "title_en": None,
                        "reference_prefixes": ["Table", "Tab."],
                        "caption_label": "Table",
                        "english_caption_label": "Table",
                        "sequence": "Table",
                    }
                ],
                explicit_anchors=False,
                require_references=False,
            )
            zotero_bridge.complete_live_document(
                docx,
                "chicago-author-date",
                bibliography_heading="References",
                locale="en-US",
            )
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
                custom = ET.fromstring(z.read("docProps/custom.xml"))
            paras = [paragraph_text(p) for p in root.findall(f"{W}body/{W}p")]
            self.assertIn("Figure 1. Study area.", paras)
            self.assertIn("Table 1. Model metrics.", paras)
            self.assertEqual(sum(1 for t in paras if t == "References"), 1)
            self.assertIn('locale="en-US"', custom[0][0].text)

    def test_apply_profile_style_map_remaps_and_skips_missing_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "style_map.docx"
            _make_minimal_docx(
                docx,
                '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>T</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="TableCaption"/></w:pPr><w:r><w:t>Tab 1</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="BodyText"/></w:pPr><w:r><w:t>Body</w:t></w:r></w:p>',
            )
            styles_xml = (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:styles xmlns:w="{W[1:-1]}">'
                f'<w:style w:type="paragraph" w:styleId="Articletitle"><w:name w:val="Article title"/></w:style>'
                f'<w:style w:type="paragraph" w:styleId="Tabletitle"><w:name w:val="Table title"/></w:style>'
                f'<w:style w:type="paragraph" w:styleId="BodyText"><w:name w:val="Body Text"/></w:style>'
                f"</w:styles>"
            )
            with zipfile.ZipFile(docx, "a") as z:
                z.writestr("word/styles.xml", styles_xml)
            count = convert.apply_profile_style_map(
                docx,
                {
                    "Title": "Articletitle",
                    "TableCaption": "Tabletitle",
                    "BodyText": "NonExistentStyle",
                },
            )
            self.assertEqual(count, 2)
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            ps = root.findall(f"{W}body/{W}p")
            self.assertEqual(ps[0].find(f"{W}pPr/{W}pStyle").get(f"{W}val"), "Articletitle")
            self.assertEqual(ps[1].find(f"{W}pPr/{W}pStyle").get(f"{W}val"), "Tabletitle")
            self.assertIsNotNone(ps[1].find(f"{W}pPr/{W}keepNext"))
            self.assertEqual(ps[2].find(f"{W}pPr/{W}pStyle").get(f"{W}val"), "BodyText")

    def test_normalize_bibliography_tabs_converts_literal_tab_to_word_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = Path(tmp) / "bib.docx"
            _make_minimal_docx(
                docx,
                '<w:p><w:pPr><w:pStyle w:val="Bibliography"/></w:pPr>'
                '<w:r><w:t>[1]</w:t></w:r>'
                '<w:r><w:t> </w:t></w:r>'
                '<w:r><w:t>\t</w:t></w:r>'
                '<w:r><w:t>Smith A. Test Paper.</w:t></w:r>'
                '</w:p>',
            )
            self.assertEqual(convert._normalize_bibliography_tabs(docx), 1)
            with zipfile.ZipFile(docx) as z:
                root = ET.fromstring(z.read("word/document.xml"))
            bib_p = root.find(f"{W}body/{W}p")
            self.assertIsNotNone(bib_p.find(f"{W}r/{W}tab"))
            self.assertNotIn("\t", paragraph_text(bib_p))
            self.assertEqual(paragraph_text(bib_p), "[1]Smith A. Test Paper.")


class FilterOriginTests(unittest.TestCase):
    def test_filter_origin_manifest_and_sha256_verification(self):
        origin = zotero_filter.load_filter_origin()
        self.assertEqual(origin["revision"], "5904ae6")
        self.assertEqual(len(origin["sha256"]), 64)

        with tempfile.TemporaryDirectory() as tmp:
            bad_filter = Path(tmp) / "zotero.lua"
            bad_filter.write_text("-- tampered\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                zotero_filter.verify_filter(bad_filter)
            report = zotero_filter.verify_filter(bad_filter, allow_unverified=True)
            self.assertFalse(report["verified"])

            # Verify import via fetch_filter fails on bad checksum
            dest = Path(tmp) / "installed" / "zotero.lua"
            with self.assertRaises(ValueError):
                zotero_filter.fetch_filter(dest=dest, from_file=bad_filter)
            self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
