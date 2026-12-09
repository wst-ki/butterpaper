"""Regression tests for Zotero bridge, audit, numbered-citation preparation, and cache identity checks."""
from __future__ import annotations

import json
import unittest
import xml.etree.ElementTree as ET

from butterpaper import zotero_audit as audit
from butterpaper import zotero_bridge as bridge
from butterpaper import zotero_prepare as manuscript
from butterpaper.docx_xml import W, field_runs
from butterpaper.zotero_cache import validate_item_identity


def code(identifier: str = "citation-1") -> str:
    return "ADDIN ZOTERO_ITEM CSL_CITATION " + json.dumps(
        {
            "citationID": identifier,
            "citationItems": [
                {"id": "item-1", "uris": ["http://zotero.org/users/1/items/ABCDEFGH"]}
            ],
            "properties": {},
        }
    )


def markdown() -> tuple[str, str]:
    anchor = '[[@realkey]]{.zotero-citation zotero-id="c0001"}'
    archive = {
        "schema": "zotero-md-bridge/v1",
        "fields": [
            {
                "id": "c0001",
                "kind": "citation",
                "markdown": anchor,
                "field_code": code(),
                "cached_text": "[1]",
            }
        ],
        "custom_properties": [],
    }
    return "正文 " + anchor + "。\n\n<!-- zotero-bridge:v1\n" + json.dumps(archive) + "\n-->\n", anchor


class BridgeTests(unittest.TestCase):
    def test_spanning_bibliography_can_be_inspected_but_not_archived(self):
        root = ET.Element(W + "document")
        first = ET.SubElement(root, W + "p")
        last = ET.SubElement(root, W + "p")
        runs = field_runs(
            'ADDIN ZOTERO_BIBL {"uncited":[],"omitted":[],"custom":[]} CSL_BIBLIOGRAPHY',
            "[1] Paper",
            None,
        )
        first.extend(runs[:-1])
        last.append(runs[-1])
        self.assertEqual(
            bridge.field_records(root, allow_bibliography_spanning=True)[0]["kind"],
            "bibliography",
        )
        with self.assertRaises(ValueError):
            bridge.field_records(root)

    def test_single_item_csl_export_array_is_normalized(self):
        ref = {"title": "题名", "doi": None, "year": "2024"}
        item = {"key": "A", "data": {"title": "题名", "date": "2024"}, "csljson": [{"title": "题名"}]}
        self.assertEqual(audit.match_reference(ref, [item])["item_data"], {"title": "题名"})

    def test_self_contained_archive_prepares_one_placeholder(self):
        text, _ = markdown()
        body, archive = bridge.prepare_markdown(text)
        self.assertEqual(body.count("ZOTEROBRIDGEc0001END"), 1)
        self.assertEqual(archive["fields"][0]["field_code"], code())
        self.assertNotIn("zotero-bridge:v1", body)

    def test_lost_and_duplicated_anchors_fail(self):
        text, anchor = markdown()
        for changed in [text.replace(anchor, "", 1), text.replace(anchor, anchor + anchor, 1)]:
            with self.assertRaises(ValueError):
                bridge.prepare_markdown(changed)

    def test_arbitrary_word_field_is_rejected(self):
        with self.assertRaises(ValueError):
            bridge.validate_code("INCLUDETEXT https://example.invalid/document")

    def test_split_field_instructions_are_joined(self):
        root = ET.Element(W + "document")
        paragraph = ET.SubElement(root, W + "p")
        runs = field_runs(code(), "[1]", None)
        node = runs[1].find(W + "instrText")
        original = node.text
        node.text = original[:20]
        extra = ET.Element(W + "r")
        ET.SubElement(extra, W + "instrText").text = original[20:]
        runs.insert(2, extra)
        paragraph.extend(runs)
        records = bridge.field_records(root)
        self.assertEqual(records[0]["field_code"].strip(), code())
        self.assertEqual(records[0]["cached_text"], "[1]")

    def test_cross_paragraph_field_fails_explicitly(self):
        root = ET.Element(W + "document")
        paragraph = ET.SubElement(root, W + "p")
        run = ET.SubElement(paragraph, W + "r")
        ET.SubElement(run, W + "fldChar", {W + "fldCharType": "begin"})
        ET.SubElement(run, W + "instrText").text = code()
        with self.assertRaises(ValueError):
            bridge.field_records(root)

    def test_duplicate_library_records_are_ambiguous(self):
        ref = {"title": "真实题名", "doi": None, "year": "2024"}
        items = [{"key": key, "data": {"title": "真实题名", "date": "2024"}} for key in ["A", "B"]]
        self.assertEqual(audit.match_reference(ref, items)["status"], "ambiguous")

    def test_doi_matching_different_title_is_conflict(self):
        ref = {"title": "河南城市空间", "doi": "10.1234/test", "year": "2024"}
        item = {"key": "A", "data": {"title": "海洋生态实验", "DOI": "10.1234/test", "date": "2024"}}
        self.assertEqual(audit.match_reference(ref, [item])["status"], "conflict")

    def test_manuscript_title_suffix_is_normalized(self):
        self.assertEqual(audit.normalize_title("题名——副标题_王小明"), audit.normalize_title("题名—副标题"))

    def test_first_author_difference_is_reported(self):
        ref = {"title": "真实题名", "doi": None, "year": "2024", "authors": "张三,王五"}
        item = {
            "key": "A",
            "data": {
                "title": "真实题名",
                "date": "2024",
                "creators": [{"creatorType": "author", "lastName": "李四"}],
            },
        }
        result = audit.match_reference(ref, [item])
        self.assertTrue(any("first author" in warning for warning in result["warnings"]))

    def test_extract_markdown_citekeys_ignores_code_and_math(self):
        md = (
            "正文引用 [@alpha2024; see @beta_2025, p. 12] 和重复 [@alpha2024]。\n"
            "行内代码 `[@ignored1]` 与公式 $[@ignored2]$ 不应提取。\n"
            "```markdown\n[@ignored3]\n```\n"
            "邮箱 user@example.com 不应误提。\n"
        )
        self.assertEqual(audit.extract_markdown_citekeys(md), ["alpha2024", "beta_2025"])

    def test_match_citekey_matches_unique_and_flags_ambiguous(self):
        items = [
            {
                "key": "ABCD1234",
                "data": {"citationKey": "smith2024", "title": "Paper A", "date": "2024"},
                "links": {"alternate": {"href": "https://www.zotero.org/users/1/items/ABCD1234"}},
                "csljson": {"title": "Paper A", "type": "article-journal"},
            },
            {
                "key": "EFGH5678",
                "data": {"citationKey": "dup2024", "title": "Paper B", "date": "2024"},
            },
            {
                "key": "IJKL9012",
                "data": {"citationKey": "dup2024", "title": "Paper C", "date": "2024"},
            },
        ]
        ok = audit.match_citekey("smith2024", items)
        self.assertEqual(ok["status"], "matched")
        self.assertEqual(ok["zotero_key"], "ABCD1234")
        self.assertEqual(audit.match_citekey("dup2024", items)["status"], "ambiguous")
        self.assertEqual(audit.match_citekey("missing2024", items)["status"], "unmatched")


class NumberedManuscriptTests(unittest.TestCase):
    def test_same_title_different_zotero_uri_is_rejected(self):
        expected = {
            "key": {
                "title": "同一题名",
                "custom": {"zotero_uri": "https://www.zotero.org/users/1/items/AAAA"},
            }
        }
        live = {
            "citationItems": [
                {"uris": ["http://zotero.org/users/1/items/BBBB"], "itemData": {"title": "同一题名"}}
            ]
        }
        with self.assertRaises(ValueError):
            validate_item_identity([{"citationId": "key"}], live, expected)
        live["citationItems"][0]["uris"] = ["http://zotero.org/users/1/items/AAAA"]
        validate_item_identity([{"citationId": "key"}], live, expected)

    def data(self):
        text = (
            "正文[1,2–3]，再引[2]。\n\n# 参考文献\n"
            + "\n".join(f"[{n}] 张三. 题名{n}[J]. 期刊, 2024." for n in range(1, 4))
        )
        records = [
            {
                **ref,
                "status": "matched",
                "citekey": "key" + str(ref["number"]),
                "item_data": {"title": ref["title"]},
                "uri": "http://zotero.org/users/1/items/KEY" + str(ref["number"]),
                "warnings": [],
            }
            for ref in audit.parse_references(text)
        ]
        return text, {"references": records}

    def test_ranges_repeated_citations_and_bibliography_removal(self):
        text, mapping = self.data()
        result, report, items = manuscript.prepare(text, mapping)
        self.assertIn("正文[@key1; @key2; @key3]，再引[@key2]", result)
        self.assertNotIn("# 参考文献", result)
        self.assertEqual(report["citation_groups"], 2)
        self.assertEqual(len(items), 3)

    def test_code_math_links_are_preserved(self):
        text, mapping = self.data()
        protected = "`[1]` $x[2]$ [3](https://example.com)\n```text\n[1]\n```\n"
        result, report, _ = manuscript.prepare(protected + text, mapping)
        self.assertTrue(result.startswith(protected))
        self.assertEqual(report["citation_groups"], 2)

    def test_stale_or_ambiguous_mapping_is_rejected(self):
        text, mapping = self.data()
        for property_, value in [("raw", "stale metadata"), ("status", "ambiguous")]:
            altered = json.loads(json.dumps(mapping))
            altered["references"][0][property_] = value
            with self.assertRaises(ValueError):
                manuscript.prepare(text, altered)

    def test_surplus_old_mapping_entry_is_rejected(self):
        text, mapping = self.data()
        mapping["references"].append({**mapping["references"][0], "number": 4, "citekey": "key4"})
        with self.assertRaises(ValueError):
            manuscript.prepare(text.replace("[1,2–3]", "[1–4]"), mapping)

    def test_unknown_reference_and_descending_range_are_rejected(self):
        text, mapping = self.data()
        for cluster in ["[1,2,4]", "[3–1]"]:
            with self.assertRaises(ValueError):
                manuscript.prepare(text.replace("[1,2–3]", cluster), mapping)

    def test_uncited_entry_requires_explicit_decision(self):
        text, mapping = self.data()
        with self.assertRaises(ValueError):
            manuscript.prepare(text.replace("[1,2–3]", "[1,2]"), mapping)

    def test_trailing_sections_are_not_discarded(self):
        text, mapping = self.data()
        with self.assertRaises(ValueError):
            manuscript.prepare(text + "\n# 附录\n保留内容", mapping)


if __name__ == "__main__":
    unittest.main()
