"""Bilingual flow-index provenance and bounded keyword regressions (#240)."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from report_archive import entry_search_text, flow_index, load_search_titles
from pr_search_fixture import cross_day_index

ROOT = Path(__file__).resolve().parents[1]


class PRSearchIndexTests(unittest.TestCase):
    def assert_verified_titles(self, entries, expected):
        for work_id, keyword in expected.items():
            rows = [row for row in entries if row["workId"] == work_id]
            self.assertTrue(rows, f"Missing observations for {work_id}")
            self.assertTrue(
                any(keyword in (row.get("originalTitle") or "").lower() for row in rows),
                f"No verified original title containing {keyword!r} for {work_id}",
            )

    def test_published_index_is_reproducible_and_preserves_fixed_links(self):
        root = ROOT / "public" / "word-reports"
        catalog = json.loads((root / "catalog.json").read_text(encoding="utf8"))
        actual = flow_index(root, catalog)
        self.assertEqual(actual, json.loads((root / "flow-index.json").read_text(encoding="utf8")))
        expected = {
            "github:vllm-project/vllm-ascend#20427": "sleep",
            "github:vllm-project/vllm-ascend#18604": "offload",
            "github:vllm-project/vllm-ascend#21256": "offload",
            "github:vllm-project/vllm#67279": "workspaces",
        }
        self.assert_verified_titles(actual["entries"], expected)
        for row in actual["entries"]:
            self.assertEqual(row["version"], catalog["days"][row["day"]]["current"])
        self.assertLess(len(json.dumps(actual).encode()), 800_000)

    def test_newer_unregistered_observation_keeps_the_older_verified_title(self):
        rows = cross_day_index()["entries"]
        work_id = "github:vllm-project/vllm-ascend#20427"
        observations = [row for row in rows if row["workId"] == work_id]
        self.assertEqual(len(observations), 2)
        self.assertGreater(observations[0]["day"], observations[1]["day"])
        self.assertNotIn("originalTitle", observations[0])
        self.assertNotIn("sleep", observations[0].get("searchText", "").lower())
        self.assertIn("sleep", observations[1]["originalTitle"].lower())
        self.assert_verified_titles(rows, {work_id: "sleep"})

    def test_title_coverage_still_rejects_missing_titles_and_other_repository_matches(self):
        work_id = "github:vllm-project/vllm-ascend#20427"
        expected = {work_id: "sleep"}
        for missing in ({}, {"originalTitle": None}, {"originalTitle": ""}):
            with self.subTest(missing=missing):
                with self.assertRaisesRegex(AssertionError, "No verified original title"):
                    self.assert_verified_titles([
                        {"workId": work_id, **missing},
                        {"workId": "github:vllm-project/vllm#20427", "originalTitle": "sleep"},
                    ], expected)

    def test_keywords_only_use_entry_text_with_a_fixed_budget(self):
        entry = {"paragraphs": [[{"text": "KV-Cache cuBLAS KV-Cache", "url": "https://unrelated.example/secret-alias"}]]}
        self.assertEqual(entry_search_text(entry), "kv-cache cublas")
        self.assertNotIn("secret-alias", entry_search_text(entry))
        many = {"paragraphs": [[{"text": " ".join("word" + str(i) for i in range(1000))}]]}
        self.assertEqual(len(entry_search_text(many).split()), 128)

    def test_original_titles_do_not_leak_to_another_report_version(self):
        titles = load_search_titles()
        key = next(iter(titles))
        self.assertNotIn(("0" * 64, key[1]), titles)

    def test_registry_rejects_mismatched_sources_and_duplicate_versions(self):
        data = json.loads((ROOT / "data" / "pr-search-titles.json").read_text())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "titles.json"
            bad = copy.deepcopy(data)
            bad["entries"][0]["url"] = "https://github.com/other/repo/pull/1"
            path.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                load_search_titles(path)
            bad = copy.deepcopy(data)
            bad["entries"].append(bad["entries"][0])
            path.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                load_search_titles(path)


if __name__ == "__main__":
    unittest.main()
