"""Reconcile discovery leads with real daily entries and versioned topic cards."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import unittest

from report_archive import flow_index

REPO = Path(__file__).resolve().parents[1]
ARCHIVE = REPO / "public/word-reports"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class AclGraphCurationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = load(ARCHIVE / "topics.json")
        cls.topic = next(t for t in cls.index["topics"] if t["id"] == "aclgraph")
        cls.catalog = load(ARCHIVE / "catalog.json")
        cls.flow = load(ARCHIVE / "flow-index.json")

    def test_counts_and_coverage_describe_real_archive(self):
        topic = self.topic
        entries = topic["entries"]
        self.assertEqual(len(entries), len({r["workId"] for r in entries}))
        self.assertEqual(topic["counts"]["total"], len(entries))
        self.assertEqual(topic["counts"]["byRepository"], dict(Counter(r["repository"] for r in entries)))
        self.assertEqual(topic["counts"]["byLabel"], dict(Counter(r["label"] for r in entries)))
        self.assertEqual(topic["coverage"]["firstDay"], min(self.catalog["days"]))
        self.assertEqual(topic["coverage"]["lastDay"], max(self.catalog["days"]))
        self.assertEqual(topic["coverage"]["days"], len(self.catalog["days"]))
        self.assertEqual(topic["coverage"]["prs"], len(self.flow["entries"]))

    def test_every_candidate_and_flow_row_has_a_real_daily_source(self):
        self.assertEqual(self.flow, flow_index(ARCHIVE, self.catalog))
        keys = ("day", "version", "stage", "number", "workId", "title")
        real = {tuple(row[k] for k in keys) for row in self.flow["entries"]}
        for row in self.topic["entries"]:
            self.assertIn(tuple(row[k] for k in keys), real, row["workId"])

    def test_analysis_and_external_sources_are_separate_from_daily_leads(self):
        evidence = self.topic["evidenceIndex"]
        problems = sum((load(p) for p in sorted((REPO / "src/pages/aclgraph-data").glob("problems-*.json"))), [])
        prs = [c for p in problems for c in p["prs"]]
        papers = [c for p in problems for c in p["papers"]]
        self.assertEqual(evidence["analysisCounts"], {
            "problems": len(problems), "papers": len(papers), "prs": len(prs), "cards": len(prs) + len(papers),
        })
        self.assertEqual({r["workId"] for r in evidence["analysisPrs"]}, {c["prId"] for c in prs})
        self.assertEqual({r["cardId"] for r in evidence["analysisPapers"]}, {c["id"] for c in papers})
        external = {r["workId"]: r for r in evidence["analysisPrs"] if r["sourceScope"] == "external_primary"}
        for number in (22737, 23481, 23804):
            identity = f"github:vllm-project/vllm-ascend#{number}"
            daily = [r for r in self.flow["entries"] if r["workId"] == identity]
            if number == 23804 and daily:
                source = next(r for r in evidence["analysisPrs"] if r["workId"] == identity)
                self.assertEqual(source["sourceScope"], "daily_report")
                keys = ("day", "version", "stage", "number", "workId", "title")
                self.assertEqual(source["dailyOccurrences"], [{k: r[k] for k in keys} for r in daily])
            else:
                self.assertIn(identity, external)
                source = external[identity]
                self.assertEqual(source["dailyOccurrences"], [])
                self.assertNotIn(identity, {r["workId"] for r in self.flow["entries"]})
            self.assertTrue(source["primaryEvidence"])
            self.assertNotIn(identity, {r["workId"] for r in self.topic["entries"]})
        for row in evidence["analysisPrs"]:
            for ref in row["primaryEvidence"]:
                self.assertRegex(ref["sourceRevision"], r"^[a-f0-9]{40}$")
                self.assertEqual(ref["checkedAt"], evidence["checkedAt"])

    def test_historical_candidates_and_survey_remain_reachable(self):
        old = {21519, 21373, 21281, 21259, 21172, 19512, 20254, 20279, 19976, 19909, 19716}
        actual = {int(r["workId"].split("#")[1]) for r in self.topic["entries"] if r["repository"] == "vllm-ascend"}
        self.assertTrue(old <= actual)
        self.assertEqual(self.topic["survey"], load(REPO / "topics/aclgraph/survey.json"))

    def test_historical_daily_report_and_card_entrypoints_are_retained(self):
        public = load(REPO / "public/feedback-pages/index.json")
        self.assertIn("/topics/aclgraph", public)
        for day, record in self.catalog["days"].items():
            self.assertIn(f"/reports/{day}", public)
            for version in record["versions"]:
                self.assertIn(f"/reports/{day}?version={version['sha256']}", public)
        for folder in (ARCHIVE / "topic-reports/aclgraph").iterdir():
            if folder.is_dir():
                self.assertIn(f"/topics/aclgraph?view=report&version={folder.name}", public)
        for row in self.topic["evidenceIndex"]["analysisPrs"] + self.topic["evidenceIndex"]["analysisPapers"]:
            self.assertIn(f"/topics/aclgraph?view=analysis&card={row['cardId']}&problem={row['problemId']}", public)

    def test_projection_is_idempotent_and_preserves_existing_content(self):
        from aclgraph_curation import reconcile
        before = deepcopy(self.index)
        result = reconcile(self.index, self.catalog, self.flow, ARCHIVE, REPO)
        self.assertEqual(self.index, before)
        self.assertEqual(result, before)
        original = {r["workId"]: r for r in self.topic["entries"]}
        current = {r["workId"]: r for r in next(t for t in result["topics"] if t["id"] == "aclgraph")["entries"]}
        self.assertTrue(all(current[k] == v for k, v in original.items()))

    def test_fabricated_daily_row_is_rejected(self):
        from aclgraph_curation import reconcile
        broken = deepcopy(self.flow)
        broken["entries"].append({**broken["entries"][0], "workId": "github:vllm-project/vllm-ascend#22737"})
        with self.assertRaisesRegex(ValueError, "daily|Daily"):
            reconcile(self.index, self.catalog, broken, ARCHIVE, REPO)

    def test_missing_candidate_and_stale_counts_are_repaired_without_changing_history(self):
        from aclgraph_curation import reconcile
        stale = deepcopy(self.index)
        topic = next(t for t in stale["topics"] if t["id"] == "aclgraph")
        topic["entries"] = [r for r in topic["entries"] if r["workId"] != "github:vllm-project/vllm#70926"]
        topic["counts"]["total"] = -1
        topic["coverage"]["lastDay"] = "2026-11-11"
        repaired = reconcile(stale, self.catalog, self.flow, ARCHIVE, REPO)
        self.assertEqual(repaired, self.index)
        # Search-only fields on the source flow must not change curated candidates.
        source_row = next(r for r in self.flow["entries"] if r["workId"] == "github:vllm-project/vllm#70926")
        self.assertIn("searchText", source_row)
        repaired_row = next(r for t in repaired["topics"] if t["id"] == "aclgraph"
                            for r in t["entries"] if r["workId"] == source_row["workId"])
        self.assertNotIn("searchText", repaired_row)
        self.assertNotIn("originalTitle", repaired_row)
        for old, new in zip(stale["topics"], repaired["topics"]):
            if old["id"] != "aclgraph":
                self.assertEqual(old, new)
            else:
                for key in ("report", "academicPaper", "survey"):
                    self.assertEqual(old[key], new[key])

    def test_false_historical_candidate_is_rejected(self):
        from aclgraph_curation import reconcile
        broken = deepcopy(self.index)
        topic = next(t for t in broken["topics"] if t["id"] == "aclgraph")
        topic["entries"][0]["number"] = "FAKE"
        with self.assertRaisesRegex(ValueError, "daily"):
            reconcile(broken, self.catalog, self.flow, ARCHIVE, REPO)
