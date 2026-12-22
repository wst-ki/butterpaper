"""Tests for full BibTeX entry parsing, pre-import deduplication, and read-only Zotero duplicate audit."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from butterpaper import bib_dedup, bibtex, cli, zotero_audit


SAMPLE_BIB = """\ufeff@string{gisj = "Journal of GIS"}

@article{smith2024a,
  author = {Smith, Alice and Jones, Bob},
  title = {Spatial {G}raphs in \\emph{Urban} Systems},
  journal = gisj,
  year = 2024,
  month = jan,
  doi = {https://doi.org/10.1234/ABC.2024.01},
}

@article{dup_doi_richer,
  author = {Smith, Alice and Jones, Bob},
  title = {Spatial Graphs in Urban Systems},
  journal = {Journal of GIS},
  year = {2024},
  volume = {12},
  pages = {1--15},
  doi = {10.1234/abc.2024.01},
}

@article{chen2023,
  author = {陈明 and 李华},
  title = {城市空间演化模拟方法研究 - 中国知网},
  journal = {地理学报},
  year = {2023},
  url = {https://example.org/paper?doi=10.5678%2Fgeo.2023.09},
}

@article{brandnew2025,
  author = {Patel, Neha},
  title = {Reproducible Pipelines for Cartographic Design},
  journal = {Cartography Letters},
  year = {2025},
  doi = {10.9999/carto.2025.77},
}
"""


def _zitem(
    key: str,
    *,
    title: str,
    item_type: str = "journalArticle",
    doi: str = "",
    url: str = "",
    extra: str = "",
    date: str = "",
    isbn: str = "",
    citekey: str = "",
    creators: list[dict] | None = None,
    collections: list[str] | None = None,
    date_added: str = "2024-01-01T00:00:00Z",
    volume: str = "",
) -> dict:
    data: dict[str, object] = {
        "key": key,
        "itemType": item_type,
        "title": title,
        "DOI": doi,
        "url": url,
        "extra": extra,
        "date": date,
        "ISBN": isbn,
        "creators": creators or [],
        "collections": collections or [],
        "dateAdded": date_added,
    }
    if citekey:
        data["citationKey"] = citekey
    if volume:
        data["volume"] = volume
    return {"key": key, "data": data}


class BibtexEntryParserTests(unittest.TestCase):
    def test_parse_bibtex_entries_handles_macros_accents_bom_and_raw(self):
        text = SAMPLE_BIB.lstrip("\ufeff") + (
            '\n@article{muller2022,\n'
            '  author = {M\\"uller, Hans},\n'
            '  title = {Caf\\\'e Geometry & {Map} Design},\n'
            '  year = {2022},\n'
            '  note = "See \\& verify"\n'
            '}\n'
        )
        entries = bibtex.parse_bibtex_entries(text, source_name="test.bib")
        self.assertEqual(len(entries), 5)

        first = entries[0]
        self.assertEqual(first["citekey"], "smith2024a")
        self.assertEqual(first["title"], "Spatial Graphs in Urban Systems")
        self.assertEqual(first["journal"], "Journal of GIS")
        self.assertEqual(first["doi"], "10.1234/abc.2024.01")
        self.assertEqual(first["year"], "2024")
        self.assertIn("\\emph{Urban}", str(first["raw"]))

        accented = entries[-1]
        self.assertEqual(accented["author"], "Müller, Hans")
        self.assertEqual(accented["title"], "Café Geometry & Map Design")

    def test_hidden_doi_and_cnki_title_cleanup(self):
        self.assertEqual(
            bib_dedup.clean_title_for_match("城市空间演化模拟方法研究 - 中国知网"),
            "城市空间演化模拟方法研究",
        )
        dois = bib_dedup.extract_dois(
            "",
            "https://example.org/paper?id=10.5678%2Fgeo.2023.09.",
            "DOI: 10.1111/extra.2020.01",
            "Note mentions 10.2222/note.2021.02;",
        )
        self.assertEqual(
            dois,
            {"10.5678/geo.2023.09", "10.1111/extra.2020.01", "10.2222/note.2021.02"},
        )

    def test_examples_minimal_paper_bib_parses_cleanly(self):
        bib_path = Path(__file__).resolve().parent.parent / "examples" / "minimal-paper" / "references.bib"
        entries = bibtex.load_bibtex_entries([bib_path])
        self.assertGreaterEqual(len(entries), 2)
        self.assertTrue(all(str(e["raw"]).startswith("@") for e in entries))


class BibDedupTests(unittest.TestCase):
    def test_first_author_particle_normalization(self):
        self.assertEqual(
            bib_dedup.extract_first_author_token("Anita de Waard and Henk Pander Maat"),
            bib_dedup.extract_first_author_token(
                [{"creatorType": "author", "firstName": "Anita", "lastName": "de Waard"}]
            ),
        )
        self.assertEqual(
            bib_dedup.extract_first_author_token("Jan van der Berg"),
            "berg",
        )

    def test_dedup_batch_picks_richer_entry_and_flags_conflict(self):
        bib = (
            "@article{k1, author={Smith, A.}, title={Alpha Study}, year={2024}, doi={10.1000/a}}\n"
            "@article{k2, author={Smith, A.}, title={Alpha Study}, year={2024}, volume={5}, pages={1-9}, doi={10.1000/a}}\n"
            "@article{k3, author={Lee, B.}, title={Beta Study}, year={2023}, doi={10.1000/b}}\n"
            "@article{k4, author={Lee, B.}, title={Completely Different Title}, year={2023}, doi={10.1000/b}}\n"
            "@article{k5, author={Wu, C.}, title={Gamma Paper}, year={2022}, doi={10.1000/g1}}\n"
            "@article{k6, author={Wu, C.}, title={Gamma Paper}, year={2022}, doi={10.1000/g2}}\n"
        )
        entries = bibtex.parse_bibtex_entries(bib)
        kept, dups, conflicts = bib_dedup.dedup_batch(entries)
        self.assertEqual([e["citekey"] for e in kept], ["k2", "k3", "k5"])
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["kept_citekey"], "k2")
        self.assertEqual(dups[0]["dropped_citekey"], "k1")
        reasons = {c["input_citekey"]: c["reason"] for c in conflicts}
        self.assertEqual(reasons["k4"], "batch_doi_title_conflict")
        self.assertEqual(reasons["k6"], "batch_title_doi_conflict")

    def test_dedup_against_library_classifies_all_buckets(self):
        incoming_bib = (
            # 1. Exact DOI hidden inside Zotero extra field -> existing + citekey remap
            "@article{in_extra_doi, author={Li, A.}, title={Hidden DOI Study}, year={2021}, doi={10.1000/hid.1}}\n"
            # 2. Normalized Chinese title + author -> existing
            "@article{cn_in, author={陈明}, title={空间格局演化分析 - CNKI}, year={2023}}\n"
            # 3. Title only, no year/author/DOI/citekey corroboration -> review
            "@article{title_only, title={Shared Uncorroborated Title}}\n"
            # 4. Same DOI, wildly different title -> review (doi_title_conflict)
            "@article{bad_doi, author={Doe, J.}, title={Quantum Banana Farming}, year={2024}, doi={10.1000/ok.2}}\n"
            # 5. Citekey collision against different paper -> review
            "@article{usedkey, author={New, P.}, title={Totally Distinct Manuscript}, year={2025}, doi={10.1000/distinct}}\n"
            # 6. Multiple library matches -> review
            "@article{multi_hit, author={Kim, S.}, title={Duplicate Library Paper}, year={2022}, doi={10.1000/dup.9}}\n"
            # 7. Fuzzy near-title (len >= 24, ratio >= 0.92) -> review
            "@article{fuzzy_in, author={Zhou, Y.}, title={Spatio-Temporal Analysis of Urban Land Cover Dynamics in China}, year={2024}}\n"
            # 8. Truly new entry -> new
            "@article{truly_new, author={Patel, N.}, title={Brand New Cartographic Benchmark}, year={2025}, doi={10.1000/new.1}}\n"
        )
        entries = bibtex.parse_bibtex_entries(incoming_bib)
        library = [
            _zitem(
                "ZKEY0001",
                title="Hidden DOI Study",
                extra="Citation Key: li2021_bbt\nDOI: 10.1000/hid.1",
                date="2021",
                creators=[{"creatorType": "author", "lastName": "Li", "firstName": "Alice"}],
                collections=["COL1"],
            ),
            _zitem(
                "ZKEY0002",
                title="空间格局演化分析",
                date="2023",
                creators=[{"creatorType": "author", "name": "陈明"}],
                citekey="chen2023",
            ),
            _zitem(
                "ZKEY0003",
                title="Shared Uncorroborated Title",
                date="2020",
                creators=[{"creatorType": "author", "lastName": "Other", "firstName": "X."}],
            ),
            _zitem(
                "ZKEY0004",
                title="Urban Traffic Simulation Framework",
                doi="10.1000/ok.2",
                date="2024",
            ),
            _zitem(
                "ZKEY0005",
                title="Older Unrelated Paper",
                citekey="usedkey",
                doi="10.1000/old.5",
                date="2019",
            ),
            _zitem("ZKEY0006", title="Duplicate Library Paper", doi="10.1000/dup.9", date="2022"),
            _zitem("ZKEY0007", title="Duplicate Library Paper", doi="10.1000/dup.9", date="2022"),
            _zitem(
                "ZKEY0008",
                title="Spatio-Temporal Analyses of Urban Land Cover Dynamics in China",
                date="2024",
            ),
        ]
        res = bib_dedup.dedup_entries_against_library(
            entries,
            library,
            collection_paths_by_key={"COL1": "Thesis/Ch1"},
            target_collection_key="COL1",
        )
        self.assertEqual([r["input_citekey"] for r in res["new"]], ["truly_new"])
        existing_by_in = {r["input_citekey"]: r for r in res["existing"]}
        self.assertEqual(set(existing_by_in), {"in_extra_doi", "cn_in"})
        self.assertEqual(existing_by_in["in_extra_doi"]["zotero_key"], "ZKEY0001")
        self.assertEqual(existing_by_in["in_extra_doi"]["collections"], ["Thesis/Ch1"])
        self.assertTrue(existing_by_in["in_extra_doi"]["in_target_collection"])
        self.assertEqual(res["citekey_remaps"], {"in_extra_doi": "li2021_bbt", "cn_in": "chen2023"})

        review_by_in = {r["input_citekey"]: r["reason"] for r in res["review"]}
        self.assertEqual(review_by_in["title_only"], "title_only_uncorroborated")
        self.assertEqual(review_by_in["bad_doi"], "doi_title_conflict")
        self.assertEqual(review_by_in["usedkey"], "citekey_collision_different_title")
        self.assertEqual(review_by_in["multi_hit"], "multiple_library_candidates")
        self.assertEqual(review_by_in["fuzzy_in"], "fuzzy_title_candidate")

    def test_find_library_duplicates_and_recommended_master(self):
        library = [
            # Group 1: shared DOI (one hidden in extra), earlier + citekey + richer -> Z1000001 recommended
            _zitem(
                "Z1000001",
                title="Habitat Quality Assessment",
                doi="10.3390/land10080857",
                citekey="li2021",
                collections=["C1", "C2"],
                date="2021",
                date_added="2022-01-01T00:00:00Z",
                volume="10",
            ),
            _zitem(
                "Z1000002",
                title="Habitat Quality Assessment",
                extra="doi: 10.3390/land10080857",
                date="2021",
                date_added="2024-06-01T00:00:00Z",
            ),
            # Group 2: valid ISBN book duplicate
            _zitem(
                "Z2000001",
                title="GIS Fundamentals",
                item_type="book",
                isbn="978-0-306-40615-7",
                date="2020",
                date_added="2023-05-01T00:00:00Z",
            ),
            _zitem(
                "Z2000002",
                title="GIS Fundamentals",
                item_type="book",
                isbn="9780306406157",
                date="2020",
                date_added="2021-02-01T00:00:00Z",
            ),
            # Group 3: normalized title + year + author
            _zitem(
                "Z3000001",
                title="Neural Spatial Interpolation",
                date="2022",
                creators=[{"creatorType": "author", "lastName": "Wang", "firstName": "Bo"}],
                citekey="wang2022",
            ),
            _zitem(
                "Z3000002",
                title="Neural spatial interpolation.",
                date="2023",
                creators=[{"creatorType": "author", "lastName": "Wang", "firstName": "B."}],
            ),
            # Unique item
            _zitem("Z4000001", title="Standalone Paper", date="2025", doi="10.9999/unique"),
        ]
        report = bib_dedup.find_library_duplicates(
            library,
            collection_paths_by_key={"C1": "Main", "C2": "Ch1"},
        )
        self.assertTrue(report["read_only"])
        self.assertEqual(report["total_items"], 7)
        self.assertEqual(report["total_groups"], 3)
        self.assertEqual(report["total_duplicate_items"], 3)
        masters = {g["reason"]: g["recommended_master"] for g in report["groups"]}
        self.assertEqual(masters["doi"], "Z1000001")
        self.assertEqual(masters["isbn"], "Z2000002")
        self.assertEqual(masters["normalized_title"], "Z3000001")

    def test_cli_bib_dedup_offline_and_against_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            incoming = root / "incoming.bib"
            baseline = root / "baseline.bib"
            out_new = root / "new_only.bib"
            out_rev = root / "review.bib"
            rep_path = root / "report.json"

            incoming.write_text(SAMPLE_BIB, encoding="utf-8")
            baseline.write_text(
                "@article{existing_smith,\n"
                "  author = {Smith, Alice},\n"
                "  title = {Spatial Graphs in Urban Systems},\n"
                "  year = {2024},\n"
                "  doi = {10.1234/abc.2024.01}\n"
                "}\n",
                encoding="utf-8",
            )
            rc = cli.main(
                [
                    "bib",
                    "dedup",
                    str(incoming),
                    "--against",
                    str(baseline),
                    "--out-new",
                    str(out_new),
                    "--out-review",
                    str(out_rev),
                    "--report",
                    str(rep_path),
                ]
            )
            self.assertEqual(rc, 0)
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertEqual(rep["summary"]["new"], 2)
            self.assertEqual(rep["summary"]["existing"], 1)
            self.assertEqual(rep["summary"]["batch_duplicates"], 1)
            self.assertEqual(rep["citekey_remaps"], {"dup_doi_richer": "existing_smith"})

            new_text = out_new.read_text(encoding="utf-8")
            self.assertIn("chen2023", new_text)
            self.assertIn("brandnew2025", new_text)
            self.assertNotIn("smith2024a", new_text)
            self.assertEqual(out_rev.read_text(encoding="utf-8"), "")

            # Overwrite guard without --force
            rc_guard = cli.main(["bib", "dedup", str(incoming), "--no-zotero", "--out-new", str(out_new)])
            self.assertEqual(rc_guard, 2)

            # Offline intra-batch only with --no-zotero --force
            rc_no_z = cli.main(
                ["bib", "dedup", str(incoming), "--no-zotero", "--out-new", str(out_new), "--force"]
            )
            self.assertEqual(rc_no_z, 0)
            self.assertEqual(len(bibtex.load_bibtex_entries([out_new])), 3)

    def test_cli_bib_duplicates_with_mocked_zotero_api(self):
        fake_cols = [{"key": "C1", "data": {"name": "Research", "parentCollection": False}}]
        fake_items = [
            _zitem("AAA11111", title="Dup A", doi="10.1234/dup", citekey="dupa", collections=["C1"]),
            _zitem("BBB22222", title="Dup A", doi="10.1234/dup", date="2024"),
            _zitem("CCC33333", title="Unique B", doi="10.1234/uni", date="2024"),
        ]

        def _fake_get_json(base: str, path: str):
            if path.startswith("users/0/collections"):
                return fake_cols
            if path.startswith("users/0/items/top"):
                return fake_items
            raise AssertionError(f"Unexpected path: {path}")

        with tempfile.TemporaryDirectory() as tmp:
            rep = Path(tmp) / "dups.json"
            with mock.patch.object(zotero_audit, "get_json", side_effect=_fake_get_json):
                rc = cli.main(["bib", "duplicates", "--report", str(rep)])
            self.assertEqual(rc, 0)
            data = json.loads(rep.read_text(encoding="utf-8"))
            self.assertEqual(data["total_groups"], 1)
            self.assertEqual(data["groups"][0]["reason"], "doi")
            self.assertEqual(data["groups"][0]["recommended_master"], "AAA11111")
            self.assertEqual(data["groups"][0]["items"][0]["collections"], ["Research"])


if __name__ == "__main__":
    unittest.main()
