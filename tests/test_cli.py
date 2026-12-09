"""CLI tests including full Pandoc end-to-end smoke test when pandoc is available."""
from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from butterpaper import cli, zotero_bridge
from butterpaper.docx_xml import find_pandoc

# Minimal valid 1x1 PNG
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class CliTests(unittest.TestCase):
    def test_profiles_and_filter_info_commands(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["profiles", "list"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(any(p["name"] == "academic-zh" for p in data))

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["filter", "info"])
        self.assertEqual(rc, 0)
        info = json.loads(buf.getvalue())
        self.assertEqual(info["origin"]["revision"], "5904ae6")

    def test_unknown_command_returns_2(self):
        rc = cli.main(["nonexistent-cmd"])
        self.assertEqual(rc, 2)

    @unittest.skipUnless(find_pandoc(), "pandoc not installed on this host")
    def test_end_to_end_pandoc_build_figures_tables_equations_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fig1.png").write_bytes(TINY_PNG)
            (root / "figures.json").write_text(
                json.dumps(
                    {
                        "figures": [
                            {
                                "number": 1,
                                "image": "fig1.png",
                                "caption": "测试示意图",
                                "title_en": "Test schematic diagram",
                                "width_mm": 80,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (root / "tables.json").write_text(
                json.dumps(
                    {
                        "tables": [
                            {
                                "number": 1,
                                "caption": "测试数据表",
                                "title_en": "Test data table",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            anchor = '[[@sample2024]]{.zotero-citation zotero-id="c0001"}'
            bib_anchor = '[参考文献由 Zotero 管理]{.zotero-citation zotero-id="c0002"}'
            cite_code = "ADDIN ZOTERO_ITEM CSL_CITATION " + json.dumps(
                {
                    "citationID": "cli-test-cit-1",
                    "properties": {"formattedCitation": "[1]", "plainCitation": "[1]"},
                    "citationItems": [
                        {
                            "id": "sample2024",
                            "uris": ["http://zotero.org/users/1/items/SAMPLE01"],
                            "itemData": {"id": "sample2024", "type": "article-journal", "title": "Sample Study"},
                        }
                    ],
                    "schema": "https://github.com/citation-style-language/schema/raw/master/csl-citation.json",
                }
            )
            bib_code = 'ADDIN ZOTERO_BIBL {"uncited":[],"omitted":[],"custom":[]} CSL_BIBLIOGRAPHY'
            archive = {
                "schema": "zotero-md-bridge/v1",
                "custom_properties": [],
                "fields": [
                    {
                        "id": "c0001",
                        "kind": "citation",
                        "markdown": anchor,
                        "field_code": cite_code,
                        "cached_text": "[1]",
                    },
                    {
                        "id": "c0002",
                        "kind": "bibliography",
                        "markdown": bib_anchor,
                        "field_code": bib_code,
                        "cached_text": "[1] Sample Study.",
                    },
                ],
            }
            md_path = root / "sample.md"
            md_path.write_text(
                "---\n"
                "title: 测试论文标题\n"
                "---\n\n"
                "# 引言\n\n"
                f"前人研究表明如图1所示，并汇总于表1 {anchor}。\n\n"
                "$$\n"
                "E = mc^2 \\tag{1}\n"
                "$$\n\n"
                "Table: [table:1]\n\n"
                "| 指标 | 数值 |\n"
                "|---|---|\n"
                "| A | 1.0 |\n\n"
                "# 参考文献\n\n"
                f"{bib_anchor}\n\n"
                "<!-- zotero-bridge:v1\n"
                + json.dumps(archive, ensure_ascii=False, indent=2)
                + "\n-->\n",
                encoding="utf-8",
            )
            out_docx = root / "sample.docx"
            rc = cli.main(
                [
                    "build",
                    str(md_path),
                    "--figure-manifest",
                    str(root / "figures.json"),
                    "--table-manifest",
                    str(root / "tables.json"),
                    "--zotero-restore",
                    "--output",
                    str(out_docx),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_docx.is_file())
            report = zotero_bridge.inspect_docx(out_docx)
            self.assertEqual(report["citation_fields"], 1)
            self.assertEqual(report["bibliography_fields"], 1)
            self.assertEqual(report["figure_bookmarks"], ["_BPFigure1"])
            self.assertEqual(report["table_bookmarks"], ["_BPTable1"])
            self.assertEqual(report["equation_bookmarks"], ["_BPEquation1"])
            self.assertEqual(report["equation_tables"], 1)
            self.assertEqual(report["content_tables"], 1)
            self.assertEqual(report["seq_fields"], 3)  # 1 figure + 1 table + 1 equation
            self.assertEqual(report["ref_fields"], 4)  # prose 图1 + Fig. 1 + prose 表1 + Table 1

    @unittest.skipUnless(find_pandoc(), "pandoc not installed on this host")
    def test_zero_flag_yaml_driven_build_and_plain_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fig1.png").write_bytes(TINY_PNG)
            (root / "figures.json").write_text(
                json.dumps(
                    {
                        "figures": [
                            {
                                "number": 1,
                                "image": "fig1.png",
                                "caption": "YAML 驱动图注",
                                "title_en": "YAML-driven figure caption",
                                "width_mm": 80,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (root / "tables.json").write_text(
                json.dumps(
                    {
                        "tables": [
                            {
                                "number": 1,
                                "caption": "YAML 驱动表题",
                                "title_en": "YAML-driven table caption",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            md_path = root / "obsidian-paper.md"
            md_path.write_text(
                "---\n"
                "title: Obsidian YAML 驱动论文测试\n"
                "bp_profile: academic-zh\n"
                "bp_mode: plain\n"
                "bp_figure_manifest: figures.json\n"
                "bp_table_manifest: tables.json\n"
                "bp_output: out/from-yaml.docx\n"
                "bp_force: true\n"
                "---\n\n"
                "# 1 引言\n\n"
                "如图1和表1所示。\n\n"
                "Table: [table:1]\n\n"
                "| 项 | 值 |\n"
                "|---|---|\n"
                "| X | 1 |\n",
                encoding="utf-8",
            )
            # Zero build flags: everything comes from YAML front matter!
            rc = cli.main(["build", str(md_path)])
            self.assertEqual(rc, 0)
            out_docx = root / "out" / "from-yaml.docx"
            self.assertTrue(out_docx.is_file())
            report = zotero_bridge.inspect_docx(out_docx)
            self.assertEqual(report["figure_bookmarks"], ["_BPFigure1"])
            self.assertEqual(report["table_bookmarks"], ["_BPTable1"])
            self.assertEqual(report["seq_fields"], 2)

            # Test --plain overrides YAML bp_mode: live for fast offline preview
            md_live = root / "live-preview.md"
            md_live.write_text(
                "---\n"
                "title: Live Preview Override\n"
                "bp_mode: live\n"
                "bp_output: out/preview.docx\n"
                "---\n\n"
                "# 引言\n\n"
                "正文含 [@demo2024]。\n",
                encoding="utf-8",
            )
            rc = cli.main(["build", str(md_live), "--plain", "--force"])
            self.assertEqual(rc, 0)
            self.assertTrue((root / "out" / "preview.docx").is_file())


if __name__ == "__main__":
    unittest.main()
