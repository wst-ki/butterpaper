"""Tests for Butterpaper v0.3 Obsidian multi-chapter workflow, inline figures/tables, and literature matrix."""
from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from butterpaper import chapters, cli, inline_assets, literature_matrix, scaffold, zotero_bridge
from butterpaper.docx_xml import find_pandoc

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class ScaffoldAndChaptersTests(unittest.TestCase):
    def test_init_creates_expected_obsidian_folder_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "paper-a"
            rep1 = scaffold.init_manuscript_folder(root, title="城市空间演化研究", collection="论文/城市")
            self.assertIn("00-总控.md", rep1["created"])
            self.assertIn("00-框架.md", rep1["created"])
            self.assertIn("00-文献规划表.md", rep1["created"])
            self.assertIn("01-引言.md", rep1["created"])
            self.assertTrue((root / "assets").is_dir())

            # Second run without --force skips existing files
            rep2 = scaffold.init_manuscript_folder(root, title="新标题")
            self.assertEqual(rep2["created"], [])
            self.assertIn("00-总控.md", rep2["skipped"])
            self.assertIn("城市空间演化研究", (root / "00-总控.md").read_text(encoding="utf-8"))

    def test_assemble_chapters_strips_child_frontmatter_and_rewrites_subdir_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "chapters").mkdir()
            img = root / "assets" / "map1.png"
            img.write_bytes(TINY_PNG)

            ch1 = root / "chapters" / "01-引言.md"
            ch1.write_text(
                "---\ntitle: 单章预览标题\nbp_mode: plain\n---\n\n"
                "# 1 引言\n\n"
                "如图1所示。\n\n"
                "![[map1.png|120mm]]\n"
                "图1 研究区地图\n",
                encoding="utf-8",
            )
            ch2 = root / "chapters" / "02-方法.md"
            ch2.write_text("# 2 方法\n\n见![](../assets/map1.png)。\n", encoding="utf-8")
            master = root / "00-总控.md"
            master_md = "---\ntitle: 全文总标题\nbp_chapters:\n  - chapters/01-引言.md\n  - chapters/02-方法.md\n---\n"
            master.write_text(master_md, encoding="utf-8")

            combined, recs = chapters.assemble_chapters(master, master_md, [ch1, ch2])
            self.assertEqual(len(recs), 2)
            self.assertIn("title: 全文总标题", combined)
            self.assertNotIn("单章预览标题", combined)
            self.assertIn(img.resolve().as_posix(), combined)


class InlineAssetsTests(unittest.TestCase):
    def test_inline_obsidian_wikilink_and_standard_figures_with_bilingual_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "assets" / "fig1.png").write_bytes(TINY_PNG)
            (root / "assets" / "fig2.png").write_bytes(TINY_PNG)
            (root / "assets" / "sketch.png").write_bytes(TINY_PNG)

            md = (
                "如图1和Fig. 1所示，另见图2。\n\n"
                "![[fig1.png|120mm]]\n"
                "图1：研究区空间演化格局\n"
                "Fig. 1. Spatial evolution pattern of the study area\n\n"
                "![图2 核密度变化](assets/fig2.png){width=90mm}\n"
                "Figure 2. Kernel density change\n\n"
                "![[sketch.png]]\n"
            )
            transformed, figs = inline_assets.extract_inline_figures(md, root, 146.5)
            self.assertEqual(len(figs), 2)
            self.assertEqual(figs[0]["number"], 1)
            self.assertEqual(figs[0]["caption"], "研究区空间演化格局")
            self.assertEqual(figs[0]["title_en"], "Spatial evolution pattern of the study area")
            self.assertAlmostEqual(figs[0]["width_mm"], 120.0)
            self.assertEqual(figs[1]["number"], 2)
            self.assertEqual(figs[1]["title_en"], "Kernel density change")
            self.assertIn("![DOCX_FIGURE_CAPTION_1](", transformed)
            self.assertIn("![DOCX_FIGURE_CAPTION_2](", transformed)
            # Unnumbered Obsidian wikilink still converted to standard Markdown image for Pandoc
            self.assertIn("sketch.png)", transformed)
            self.assertNotIn("![[sketch.png]]", transformed)

    def test_inline_tables_with_bilingual_captions_and_duplicate_rejection(self):
        md = (
            "结果见表1（Table 1）。\n\n"
            "表1 核心指标统计\n"
            "Table 1. Summary of core indicators\n\n"
            "| 指标 | 值 |\n"
            "|---|---|\n"
            "| A | 1 |\n\n"
            "```markdown\n"
            "表1 代码块里不应匹配\n"
            "| x | y |\n|---|---|\n| 1 | 2 |\n"
            "```\n"
        )
        transformed, tbls = inline_assets.extract_inline_tables(md)
        self.assertEqual(len(tbls), 1)
        self.assertEqual(tbls[0]["number"], 1)
        self.assertEqual(tbls[0]["caption"], "核心指标统计")
        self.assertEqual(tbls[0]["title_en"], "Summary of core indicators")
        self.assertIn("Table: DOCX_TABLE_CAPTION_1\n\n| 指标 | 值 |", transformed)
        # Code block left untouched
        self.assertIn("表1 代码块里不应匹配", transformed)

        dup_md = (
            "表1 第一个\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n"
            "表1 重复号\n\n| C | D |\n|---|---|\n| 3 | 4 |\n"
        )
        with self.assertRaises(ValueError):
            inline_assets.extract_inline_tables(dup_md)


class LiteratureMatrixTests(unittest.TestCase):
    def test_matrix_reconciliation_across_chapters_and_mocked_zotero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scaffold.init_manuscript_folder(
                root,
                title="矩阵核验测试",
                collection="论文/测试",
                chapters=["01-引言.md", "02-讨论.md"],
            )
            (root / "00-文献规划表.md").write_text(
                "# 文献规划表\n\n"
                "| citekey | 题名与年份 | 核心证据（全文/摘要） | 拟落位（章-节-段） | 引用角色 | Zotero状态 |\n"
                "| --- | --- | --- | --- | --- | --- |\n"
                "| `@alpha2024` | Alpha (2024) | [全文] 核心发现 A | 01-引言 / P1; 02-讨论 / P1 | 背景与对比 | matched |\n"
                "| `beta2025` | Beta (2025) | [摘要] 计划在讨论中引用 | 02-讨论 / P2 | 佐证 | pending |\n"
                "| `@待填示例2024` | 占位行 | - | - | - | pending |\n",
                encoding="utf-8",
            )
            (root / "01-引言.md").write_text(
                "# 1 引言\n\n背景研究 [@alpha2024] 与未入表文献 [@gamma2023]。\n",
                encoding="utf-8",
            )
            (root / "02-讨论.md").write_text(
                "# 2 讨论\n\n再次对比 [@alpha2024]。\n",
                encoding="utf-8",
            )

            report, _ = literature_matrix.check_literature_matrix(root / "00-总控.md")
            self.assertEqual(report["summary"]["planned_total"], 2)
            self.assertEqual(report["summary"]["cited_total"], 2)
            self.assertEqual(report["summary"]["planned_and_cited"], 1)
            self.assertEqual(report["summary"]["planned_not_cited"], 1)
            self.assertEqual(report["summary"]["cited_not_planned"], 1)
            self.assertEqual(report["summary"]["skipped_placeholders"], 1)
            self.assertEqual(report["planned_not_cited"][0]["citekey"], "beta2025")
            self.assertEqual(report["cited_not_planned"][0]["citekey"], "gamma2023")
            self.assertEqual(report["planned_and_cited"][0]["total_citations"], 2)

            # Three-way check with mocked Zotero items
            mock_items = [
                {
                    "key": "AAAA1111",
                    "data": {"citationKey": "alpha2024", "title": "Alpha Paper", "date": "2024"},
                    "links": {"alternate": {"href": "https://www.zotero.org/users/1/items/AAAA1111"}},
                    "csljson": {"title": "Alpha Paper", "type": "article-journal"},
                },
                {
                    "key": "BBBB2222",
                    "data": {"citationKey": "beta2025", "title": "Beta Paper", "date": "2025"},
                    "links": {"alternate": {"href": "https://www.zotero.org/users/1/items/BBBB2222"}},
                    "csljson": {"title": "Beta Paper", "type": "article-journal"},
                },
            ]
            with mock.patch(
                "butterpaper.literature_matrix.fetch_collection_items",
                return_value=(mock_items, [{"path": "论文/测试", "key": "COL1"}]),
            ):
                rep3, csl_items = literature_matrix.check_literature_matrix(
                    root / "00-总控.md", zotero=True
                )
            self.assertEqual(rep3["zotero"]["summary"], {"matched": 2, "ambiguous": 0, "unmatched": 1})
            self.assertEqual(rep3["zotero"]["unmatched"], ["gamma2023"])
            self.assertEqual(len(csl_items), 2)

    @unittest.skipUnless(find_pandoc(), "pandoc not installed on this host")
    def test_full_obsidian_multichapter_inline_assets_zero_json_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "obsidian-paper"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_init = cli.main(
                    [
                        "init",
                        str(root),
                        "--title",
                        "Obsidian 分章全链路实测",
                        "--chapters",
                        "01-引言.md,02-结果.md",
                    ]
                )
            self.assertEqual(rc_init, 0)
            (root / "assets" / "fig1.png").write_bytes(TINY_PNG)
            (root / "01-引言.md").write_text(
                "---\ntitle: 引言单章预览\nbp_mode: plain\n---\n\n"
                "# 1 引言\n\n"
                "空间演化机制如图1所示，核心数据见表1。\n\n"
                "$$\n"
                "y = ax + b \\tag{1}\n"
                "$$\n",
                encoding="utf-8",
            )
            (root / "02-结果.md").write_text(
                "---\ntitle: 结果单章预览\nbp_mode: plain\nbp_output: outputs/02-结果.docx\nbp_force: true\n---\n\n"
                "# 2 结果\n\n"
                "详见 Fig. 1 与 Table 1。\n\n"
                "![[fig1.png|110mm]]\n"
                "图1 研究区空间演化示意\n"
                "Fig. 1. Spatial evolution illustration\n\n"
                "表1 核心统计指标\n"
                "Table 1. Core statistical indicators\n\n"
                "| 指标 | 数值 |\n"
                "| --- | ---: |\n"
                "| 面积 | 123.4 |\n",
                encoding="utf-8",
            )

            # Build full multi-chapter manuscript with ZERO flags and ZERO JSON manifests!
            rc_full = cli.main(["build", str(root / "00-总控.md")])
            self.assertEqual(rc_full, 0)
            out_full = root / "outputs" / "manuscript.docx"
            self.assertTrue(out_full.is_file())
            report = zotero_bridge.inspect_docx(out_full)
            self.assertEqual(report["figure_bookmarks"], ["_BPFigure1"])
            self.assertEqual(report["table_bookmarks"], ["_BPTable1"])
            self.assertEqual(report["equation_tables"], 1)
            self.assertEqual(report["content_tables"], 1)
            self.assertEqual(report["seq_fields"], 2)
            # 图1 + Fig. 1 + English fig caption + 表1 + Table 1 + English tbl caption = 6 REF fields!
            self.assertEqual(report["ref_fields"], 6)

            # Also verify single-chapter quick preview works cleanly on 02-结果.md alone
            rc_ch = cli.main(["build", str(root / "02-结果.md")])
            self.assertEqual(rc_ch, 0)
            self.assertTrue((root / "outputs" / "02-结果.docx").is_file())

            # Verify CLI `matrix check` runs cleanly on the scaffolded paper folder
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_mat = cli.main(["matrix", "check", str(root / "00-总控.md")])
            self.assertEqual(rc_mat, 0)
            mat_json = json.loads(buf.getvalue())
            self.assertEqual(mat_json["scanned_files"], ["01-引言.md", "02-结果.md"])


if __name__ == "__main__":
    unittest.main()
