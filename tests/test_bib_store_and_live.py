"""Tests for unified bib store (`bp bib sync/subset/rewrite`) and native live Word Zotero fields."""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from butterpaper import bib_store, bibtex, cli, literature_matrix, scaffold, zotero_audit, zotero_bridge, zotero_live
from butterpaper.docx_xml import W, find_pandoc


def _synthetic_item(
    key: str,
    *,
    title: str,
    authors: list[tuple[str, str]] | None = None,
    date: str = "2024",
    doi: str = "",
    journal: str = "Journal of Demo Science",
    volume: str = "12",
    issue: str = "3",
    pages: str = "10-25",
    citekey: str = "",
    extra: str = "",
    collections: list[str] | None = None,
    date_added: str = "2025-01-01T00:00:00Z",
    item_type: str = "journalArticle",
    lib_id: int = 1,
    lib_type: str = "user",
    csl_note: str = "",
    include_csljson: bool = True,
) -> dict:
    creators = [
        {"creatorType": "author", "lastName": ln, "firstName": fn}
        for ln, fn in (authors if authors is not None else [("Smith", "Alice")])
    ]
    data: dict = {
        "key": key,
        "itemType": item_type,
        "title": title,
        "creators": creators,
        "date": date,
        "DOI": doi,
        "publicationTitle": journal,
        "volume": volume,
        "issue": issue,
        "pages": pages,
        "extra": extra,
        "collections": collections or [],
        "dateAdded": date_added,
    }
    if citekey:
        data["citationKey"] = citekey
    csl = {
        "id": key,
        "type": "article-journal" if item_type == "journalArticle" else "article",
        "title": title,
        "author": [{"family": ln, "given": fn} for ln, fn in (authors if authors is not None else [("Smith", "Alice")])],
        "issued": {"date-parts": [[int(date[:4])]]} if date[:4].isdigit() else None,
        "container-title": journal,
        "volume": volume,
        "issue": issue,
        "page": pages,
        "DOI": doi,
    }
    if csl_note:
        csl["note"] = csl_note
    if csl["issued"] is None:
        csl.pop("issued")
    base = f"https://www.zotero.org/{'groups' if lib_type == 'group' else 'users'}/{lib_id}/items/{key}"
    rec = {
        "key": key,
        "library": {"type": lib_type, "id": lib_id, "name": "Demo Library"},
        "links": {"alternate": {"href": base}},
        "data": data,
    }
    if include_csljson:
        rec["csljson"] = csl
    return rec


class BibStoreTests(unittest.TestCase):
    def test_canonical_zotero_uri_normalizes_and_avoids_localhost(self):
        it_https = _synthetic_item("DEMO0001", title="T", lib_id=42)
        self.assertEqual(
            zotero_audit.canonical_zotero_uri(it_https),
            "http://zotero.org/users/42/items/DEMO0001",
        )
        it_local = {
            "key": "LOCA0001",
            "library": {"type": "user", "id": 0},
            "links": {"self": {"href": "http://127.0.0.1:23119/api/users/0/items/LOCA0001"}},
        }
        self.assertEqual(
            zotero_audit.canonical_zotero_uri(it_local),
            "http://zotero.org/users/local/0/items/LOCA0001",
        )
        it_group = _synthetic_item("GRUP0001", title="G", lib_id=99, lib_type="group")
        self.assertEqual(
            zotero_audit.canonical_zotero_uri(it_group),
            "http://zotero.org/groups/99/items/GRUP0001",
        )

    def test_strip_plugin_notes_and_protect_title_terms(self):
        note = (
            "Important archival note\n"
            "[Journal Scout]\nIF: 9.9\nJSON: {\"a\": 1}\n[/Journal Scout]\n"
            "Keep this line."
        )
        cleaned = bib_store.strip_plugin_notes(note)
        self.assertNotIn("Journal Scout", cleaned)
        self.assertIn("Important archival note", cleaned)
        self.assertIn("Keep this line.", cleaned)

        title = "A GIS and {LLM} framework for GIS analysis"
        protected = bib_store.protect_title_terms(title, ["GIS", "LLM"])
        self.assertEqual(protected, "A {GIS} and {LLM} framework for {GIS} analysis")

    def test_sync_recursive_dedup_overrides_cited_only_and_offline(self):
        fake_cols = [
            {"key": "ROOT1", "data": {"name": "Project", "parentCollection": False}},
            {"key": "SUB01", "data": {"name": "Core", "parentCollection": "ROOT1"}},
        ]
        # Duplicate pair across parent & child collection; AAA has citekey so wins as master.
        item_master = _synthetic_item(
            "AAA00001",
            title="Spatial GIS Pipelines for Research",
            authors=[("Smith", "Alice"), ("Jones", "Bob")],
            date="2024",
            doi="10.1234/demo.001",
            citekey="smith2024",
            collections=["ROOT1"],
            csl_note="[Journal Scout]\nNoise\n[/Journal Scout]\nScholar note",
        )
        item_dup = _synthetic_item(
            "BBB00002",
            title="Spatial GIS Pipelines for Research",
            authors=[("Smith", "Alice")],
            date="2024",
            doi="10.1234/demo.001",
            collections=["SUB01"],
            date_added="2025-02-01T00:00:00Z",
        )
        # Item without citekey -> fallback citekey must remain stable across re-sync
        item_nokey = _synthetic_item(
            "CCC00003",
            title="Deterministic Citations & Markup",
            authors=[("Chen", "Ming")],
            date="2023",
            doi="10.1234/demo.002",
            collections=["SUB01"],
            include_csljson=False,
        )
        # Preprint item -> should emit lint warning
        item_preprint = _synthetic_item(
            "DDD00004",
            title="Draft Systems Survey",
            authors=[("Lee", "Han")],
            date="2025",
            doi="10.48550/arXiv.2501.00001",
            journal="arXiv",
            citekey="lee2025pre",
            item_type="preprint",
            collections=["SUB01"],
        )

        def _fake_get_json(base: str, path: str):
            if path.startswith("users/0/collections/ROOT1/items/top"):
                return [item_master]
            if path.startswith("users/0/collections/SUB01/items/top"):
                return [item_dup, item_nokey, item_preprint]
            if path.startswith("users/0/collections"):
                return fake_cols
            raise AssertionError(f"Unexpected API path: {path}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "paper"
            scaffold.init_manuscript_folder(root, title="Demo Paper", collection="Project")
            (root / "01-引言.md").write_text(
                "# 1 引言\n\n参见 [@smith2024] 与 [@Chen2023_deterministic]。\n",
                encoding="utf-8",
            )
            (root / "00-文献规划表.md").write_text(
                "# 文献规划表\n\n"
                "| citekey | 题名 |\n| --- | --- |\n"
                "| `@smith2024` | Spatial GIS |\n"
                "| `@Chen2023_deterministic` | Deterministic |\n",
                encoding="utf-8",
            )
            (root / "bib" / "overrides.json").write_text(
                json.dumps(
                    {
                        "protect_terms": ["GIS"],
                        "field_overrides": {"smith2024": {"pages": "101-120"}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            master = root / "00-总控.md"

            with mock.patch.object(zotero_audit, "get_json", side_effect=_fake_get_json):
                rc = cli.main(["bib", "sync", str(master), "--recursive"])
            self.assertEqual(rc, 0)

            bib_text = (root / "references.bib").read_text(encoding="utf-8")
            parsed_entries = bibtex.load_bibtex_entries([root / "references.bib"])
            self.assertEqual(len(parsed_entries), 3)
            self.assertIn("{GIS}", bib_text)
            self.assertIn("101--120", bib_text)
            self.assertIn(r"\&", bib_text)
            self.assertNotIn("Journal Scout", bib_text)
            self.assertNotIn("local_md", bib_text)

            manifest = json.loads((root / "bib" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema"], "butterpaper-bib/v1")
            self.assertEqual(manifest["summary"]["duplicates_collapsed"], 1)
            self.assertEqual(manifest["bibliography"], "references.bib")
            self.assertEqual(manifest["csl_json"], "bib/zotero-items.csl.json")
            self.assertNotIn(str(root), json.dumps(manifest))
            self.assertIn("preprint_entry", manifest["entries"]["lee2025pre"]["warnings"])

            csl_items = json.loads((root / "bib" / "zotero-items.csl.json").read_text(encoding="utf-8"))
            smith_csl = next(x for x in csl_items if x["id"] == "smith2024")
            self.assertEqual(smith_csl["custom"]["zotero_uri"], "http://zotero.org/users/1/items/AAA00001")
            self.assertEqual(smith_csl["note"], "Scholar note")
            self.assertEqual(smith_csl["page"], "101-120")

            # Matrix check includes bib_manifest summary
            rep, _ = literature_matrix.check_literature_matrix(master)
            self.assertEqual(rep["bib_manifest"]["cited_linked"], 2)
            self.assertEqual(rep["bib_manifest"]["cited_missing_zotero_uri"], [])
            self.assertEqual(rep["bib_manifest"]["duplicates_collapsed"], 1)

            # Offline rebuild with --cited-only filters cleanly to the 2 cited items
            rc_off = cli.main(["bib", "sync", str(master), "--offline", "--cited-only"])
            self.assertEqual(rc_off, 0)
            off_entries = bibtex.load_bibtex_entries([root / "references.bib"])
            self.assertEqual(len(off_entries), 2)

            # Missing cited key check fails loudly under --strict
            (root / "01-引言.md").write_text("# 1 引言\n\n见 [@smith2024; @ghost2099]。\n", encoding="utf-8")
            rc_strict = cli.main(["bib", "sync", str(master), "--offline", "--cited-only", "--dry-run", "--strict"])
            self.assertEqual(rc_strict, 1)

    def test_bib_subset_and_missing_key_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scaffold.init_manuscript_folder(root, title="Subset Demo")
            (root / "01-引言.md").write_text("# 1 引言\n\n引用 [@alpha2024]。\n", encoding="utf-8")
            (root / "references.bib").write_text(
                "@article{alpha2024,\n  title={Alpha},\n  year={2024}\n}\n\n"
                "@article{unused2023,\n  title={Unused},\n  year={2023}\n}\n",
                encoding="utf-8",
            )
            (root / "bib" / "zotero-items.csl.json").write_text(
                json.dumps(
                    [
                        {"id": "alpha2024", "type": "article-journal", "title": "Alpha", "custom": {"zotero_uri": "http://zotero.org/users/1/items/ALPH0001"}},
                        {"id": "unused2023", "type": "article-journal", "title": "Unused", "custom": {"zotero_uri": "http://zotero.org/users/1/items/UNUS0001"}},
                    ]
                ),
                encoding="utf-8",
            )
            out_bib = root / "outputs" / "sub.bib"
            out_csl = root / "outputs" / "sub.csl.json"
            rc = cli.main(
                ["bib", "subset", str(root / "00-总控.md"), "-o", str(out_bib), "--csl-out", str(out_csl)]
            )
            self.assertEqual(rc, 0)
            self.assertEqual([e["citekey"] for e in bibtex.load_bibtex_entries([out_bib])], ["alpha2024"])
            self.assertEqual([x["id"] for x in json.loads(out_csl.read_text(encoding="utf-8"))], ["alpha2024"])

            # Missing cited key fails loudly
            (root / "01-引言.md").write_text("# 1 引言\n\n引用 [@missing9999]。\n", encoding="utf-8")
            rc_fail = cli.main(
                ["bib", "subset", str(root / "00-总控.md"), "-o", str(root / "outputs" / "sub2.bib")]
            )
            self.assertEqual(rc_fail, 1)

    def test_bib_rewrite_dry_run_and_apply_preserves_code_and_math(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scaffold.init_manuscript_folder(root, title="Rewrite Demo")
            ch1 = root / "01-引言.md"
            original = (
                "# 1 引言\n\n"
                "正文 [@oldKey; see @keepKey, p. 5] 和 @oldKey。\n"
                "行内代码 `[@oldKey]` 和公式 $[@oldKey]$ 不变。\n"
                "```markdown\n[@oldKey]\n```\n"
            )
            ch1.write_text(original, encoding="utf-8")
            matrix = root / "00-文献规划表.md"
            matrix.write_text(
                "| citekey | 题名 |\n| --- | --- |\n| `@oldKey` | Old |\n",
                encoding="utf-8",
            )
            map_path = root / "dedup.json"
            map_path.write_text(json.dumps({"citekey_remaps": {"oldKey": "newKey"}}), encoding="utf-8")

            # Dry-run leaves files untouched
            rc_dry = cli.main(["bib", "rewrite", str(root / "00-总控.md"), "--map", str(map_path)])
            self.assertEqual(rc_dry, 0)
            self.assertEqual(ch1.read_text(encoding="utf-8"), original)

            # Apply updates citation brackets and matrix, skips code/math
            rc_apply = cli.main(["bib", "rewrite", str(root / "00-总控.md"), "--map", str(map_path), "--apply"])
            self.assertEqual(rc_apply, 0)
            updated = ch1.read_text(encoding="utf-8")
            self.assertIn("正文 [@newKey; see @keepKey, p. 5]", updated)
            self.assertIn("`[@oldKey]`", updated)
            self.assertIn("$[@oldKey]$", updated)
            self.assertIn("```markdown\n[@oldKey]\n```", updated)
            self.assertIn("`@newKey`", matrix.read_text(encoding="utf-8"))


class NativeLiveZoteroBuildTests(unittest.TestCase):
    def _sample_csl_items(self) -> list[dict]:
        return [
            {
                "id": "smith2024",
                "citation-key": "smith2024",
                "type": "article-journal",
                "title": "Spatial Pipelines for Academic Publishing",
                "author": [{"family": "Smith", "given": "Alice"}],
                "issued": {"date-parts": [[2024]]},
                "container-title": "Journal of Demo Science",
                "volume": "10",
                "issue": "2",
                "page": "12-30",
                "DOI": "10.1234/demo.2024.1",
                "custom": {
                    "zotero_uri": "https://www.zotero.org/users/1/items/DEMO0001",
                    "zotero_key": "DEMO0001",
                },
            },
            {
                "id": "chen2025",
                "citation-key": "chen2025",
                "type": "article-journal",
                "title": "中文与英文混排引文域方法",
                "author": [{"family": "陈", "given": "明"}, {"family": "李", "given": "华"}],
                "issued": {"date-parts": [[2025]]},
                "container-title": "地理测试学报",
                "custom": {
                    "zotero_uri": "http://zotero.org/users/1/items/DEMO0002",
                    "zotero_key": "DEMO0002",
                },
            },
        ]

    @unittest.skipUnless(find_pandoc(), "pandoc is required for end-to-end live DOCX test")
    def test_end_to_end_manifest_live_build_generates_valid_zotero_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "paper"
            scaffold.init_manuscript_folder(
                root,
                title="Live Manifest Test",
                zotero_style="apa",
                chapters=["01-引言.md"],
            )
            (root / "bib" / "zotero-items.csl.json").write_text(
                json.dumps(self._sample_csl_items(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (root / "references.bib").write_text(
                "@article{smith2024, title={Spatial Pipelines}, year={2024}}\n"
                "@article{chen2025, title={中文与英文混排引文域方法}, year={2025}}\n",
                encoding="utf-8",
            )
            (root / "01-引言.md").write_text(
                "# 1 引言\n\n"
                "单篇引用 [@smith2024]。\n\n"
                "合并引用 [see @smith2024, p. 12; @chen2025, pp. 3-5]。\n\n"
                "抑制著者 [-@smith2024]。\n\n"
                "叙述式引用：@chen2025 提出了确定性流程。\n",
                encoding="utf-8",
            )
            out_docx = root / "outputs" / "live.docx"
            rc = cli.main(
                [
                    "build",
                    str(root / "00-总控.md"),
                    "--zotero-live",
                    "--zotero-live-backend",
                    "manifest",
                    "-o",
                    str(out_docx),
                    "--force",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_docx.is_file())

            info = zotero_bridge.inspect_docx(out_docx)
            self.assertEqual(info["citation_fields"], 4)
            self.assertEqual(info["bibliography_fields"], 1)
            self.assertIn("ZOTERO_PREF_1", info["zotero_preferences"])

            with zipfile.ZipFile(out_docx) as z:
                self.assertIsNone(z.testzip())
                doc_xml = z.read("word/document.xml").decode("utf-8")
                custom_xml = z.read("docProps/custom.xml").decode("utf-8")
            self.assertNotIn("ns0:", custom_xml)
            self.assertNotIn("bp_profile", custom_xml)
            self.assertIn("陈明和李华", doc_xml)

            # Parse every ADDIN ZOTERO_ITEM payload and check canonical URI & clean itemData
            item_codes = [c for c in info["field_codes"] if "ZOTERO_ITEM" in c]
            self.assertEqual(len(item_codes), 4)
            payloads = [
                json.JSONDecoder().raw_decode(c[c.index("{"):])[0]
                for c in item_codes
            ]
            # First citation: canonical http://zotero.org URI, no custom leaked into itemData
            ci0 = payloads[0]["citationItems"][0]
            self.assertEqual(ci0["uris"], ["http://zotero.org/users/1/items/DEMO0001"])
            self.assertNotIn("custom", ci0["itemData"])
            self.assertNotIn("plainCitation", payloads[0]["properties"])
            # Second citation: prefix + locator parsed properly
            ci1a, ci1b = payloads[1]["citationItems"]
            self.assertEqual(ci1a.get("prefix"), "see ")
            self.assertEqual(ci1a.get("label"), "page")
            self.assertEqual(ci1a.get("locator"), "12")
            self.assertEqual(ci1b.get("locator"), "3-5")
            # Third citation: suppress-author
            self.assertTrue(payloads[2]["citationItems"][0].get("suppress-author"))
            # Fourth citation: AuthorInText sets suppress-author inside field
            self.assertTrue(payloads[3]["citationItems"][0].get("suppress-author"))

    @unittest.skipUnless(find_pandoc(), "pandoc is required for missing key test")
    def test_manifest_live_build_fails_loudly_on_unlinked_citekey(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "paper"
            scaffold.init_manuscript_folder(root, title="Missing Key", chapters=["01-引言.md"])
            (root / "bib" / "zotero-items.csl.json").write_text(
                json.dumps(self._sample_csl_items(), ensure_ascii=False),
                encoding="utf-8",
            )
            (root / "01-引言.md").write_text("# 1 引言\n\n见 [@not_synced_2026]。\n", encoding="utf-8")
            rc = cli.main(
                [
                    "build",
                    str(root / "00-总控.md"),
                    "--zotero-live",
                    "--zotero-live-backend",
                    "manifest",
                    "-o",
                    str(root / "outputs" / "fail.docx"),
                ]
            )
            self.assertEqual(rc, 1)

    def test_parse_csl_locator_and_narrative_authors(self):
        self.assertEqual(zotero_live.parse_csl_locator(", p. 12"), ("page", "12", ""))
        self.assertEqual(zotero_live.parse_csl_locator(", pp. 3–5, note"), ("page", "3-5", ", note"))
        self.assertEqual(zotero_live.parse_csl_locator("第 8 页"), ("page", "8", ""))
        self.assertEqual(zotero_live.format_narrative_authors({"author": [{"family": "Smith"}]}), "Smith")
        self.assertEqual(
            zotero_live.format_narrative_authors({"author": [{"family": "Smith"}, {"family": "Lee"}]}),
            "Smith & Lee",
        )
        self.assertEqual(
            zotero_live.format_narrative_authors({"author": [{"family": "Smith"}, {"family": "Lee"}, {"family": "Wu"}]}),
            "Smith et al.",
        )


if __name__ == "__main__":
    unittest.main()
