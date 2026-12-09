"""Tests for zero-dependency YAML Front Matter Butterpaper configuration."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from butterpaper import frontmatter, profiles


class FrontMatterTests(unittest.TestCase):
    def test_flat_obsidian_bp_properties_and_relative_paths(self):
        md = (
            "---\n"
            "title: 论文主标题\n"
            "bp_profile: academic-zh # Obsidian comment\n"
            "bp_mode: live\n"
            "bp_zotero_style: butterpaper-gbt7714-numeric-superscript\n"
            "bp_zotero_cache_csl: builtin\n"
            "bp_figure_manifest: assets/figures.json\n"
            "bp_table_manifest: assets/tables.json\n"
            "bp_output: out/paper.docx\n"
            "bp_zotero_collection:\n"
            "  - 论文/研究区\n"
            "  - 论文/方法\n"
            "bp_toc: true\n"
            "bp_toc_depth: 2\n"
            "bp_number_sections: false\n"
            "---\n\n"
            "# 引言\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = frontmatter.load_butterpaper_config(md, root)
            self.assertEqual(cfg["profile"], "academic-zh")
            self.assertEqual(cfg["mode"], "live")
            self.assertEqual(cfg["zotero_style"], "butterpaper-gbt7714-numeric-superscript")
            self.assertEqual(cfg["zotero_cache_csl"], profiles.DEFAULT_CSL_PATH.resolve())
            self.assertEqual(cfg["figure_manifest"], (root / "assets/figures.json").resolve())
            self.assertEqual(cfg["table_manifest"], (root / "assets/tables.json").resolve())
            self.assertEqual(cfg["output"], (root / "out/paper.docx").resolve())
            self.assertEqual(cfg["zotero_collection"], ["论文/研究区", "论文/方法"])
            self.assertIs(cfg["toc"], True)
            self.assertEqual(cfg["toc_depth"], 2)
            self.assertIs(cfg["number_sections"], False)

    def test_nested_butterpaper_block_and_flat_override(self):
        md = (
            "---\n"
            "title: Nested\n"
            "butterpaper:\n"
            "  profile: academic-zh\n"
            "  mode: restore\n"
            "  zotero_collection: \"论文/主分类\"\n"
            "  force: true\n"
            "bp_mode: plain\n"
            "---\n\n"
            "正文。\n"
        )
        cfg = frontmatter.load_butterpaper_config(md)
        self.assertEqual(cfg["profile"], "academic-zh")
        self.assertEqual(cfg["mode"], "plain")  # flat bp_* overrides nested
        self.assertEqual(cfg["zotero_collection"], ["论文/主分类"])
        self.assertIs(cfg["force"], True)

    def test_invalid_frontmatter_values_fail_explicitly(self):
        with self.assertRaises(ValueError):
            frontmatter.load_butterpaper_config("---\nbp_mode: magic\n---\n")
        with self.assertRaises(ValueError):
            frontmatter.load_butterpaper_config("---\nbp_toc_depth: 9\n---\n")
        with self.assertRaises(ValueError):
            frontmatter.load_butterpaper_config("---\nbp_toc: yes-please\n---\n")

    def test_markdown_without_frontmatter_returns_empty_config(self):
        self.assertEqual(frontmatter.load_butterpaper_config("# Just a heading\n"), {})

    def test_bibliography_csl_and_asset_dirs_normalization(self):
        md = (
            "---\n"
            "bp_bibliography: refs/main.bib\n"
            "bp_csl: builtin\n"
            "bp_asset_dirs:\n"
            "  - assets\n"
            "  - ../shared-figures\n"
            "---\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "paper"
            root.mkdir()
            cfg = frontmatter.load_butterpaper_config(md, root)
            self.assertEqual(cfg["bibliography"], [(root / "refs/main.bib").resolve()])
            self.assertEqual(cfg["csl"], profiles.DEFAULT_CSL_PATH.resolve())
            self.assertEqual(
                cfg["asset_dirs"],
                [(root / "assets").resolve(), (root / "../shared-figures").resolve()],
            )

        md_multi = "---\nbp_bibliography: [a.bib, b.bib]\nbp_csl: custom.csl\n---\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg2 = frontmatter.load_butterpaper_config(md_multi, root)
            self.assertEqual(cfg2["bibliography"], [(root / "a.bib").resolve(), (root / "b.bib").resolve()])
            self.assertEqual(cfg2["csl"], (root / "custom.csl").resolve())

        with self.assertRaises(ValueError):
            frontmatter.load_butterpaper_config("---\nbp_bibliography: []\n---\n")


if __name__ == "__main__":
    unittest.main()
