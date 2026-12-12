"""The live SpecDec topic must remain independent of archived publications."""
import hashlib
import json
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import unittest

from specdec_curation import sync

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "public/word-reports"


class SpecDecLivingTopic(unittest.TestCase):
    def setUp(self):
        self.index = json.loads((ARCHIVE / "topics.json").read_text(encoding="utf-8"))
        self.topic = next(t for t in self.index["topics"] if t["id"] == "speculative-decoding")

    def test_retired_publications_and_preserved_baseline(self):
        for field in ("report", "survey", "academicPaper"):
            self.assertNotIn(field, self.topic)
        # Retired from live navigation; already-published immutable URLs remain valid.
        frozen_paper = ARCHIVE / "topic-papers/speculative-decoding" / (
            "55a5ac0230875b20dc43011902adf41d3f47d466b4fc871309ac15c265a835ba"
        )
        expected = {
            "manifest.json": "7ada09fd0d19731a5b5dc02e75da8af9616bc601c6aa211f9175494bf3e8b772",
            "paper.docx": "984c86da97d53d5ac3b74205441c0d8995f8015cf928903189f3d3cc0012f7f4",
            "paper.html": "8befbafc19b4ada1a25f2243d4b06fc1df3850ac68fbef6137b2204ed9ad39f4",
            "paper.md": "72781e88cd5c560c836dedc4244c529ae00f33b2d2ab0c4de7352da076c87b38",
            "paper.pdf": "121f32199e361d8e457e3981ad01e092b520a4b25040243e966d4723aad2cdd3",
            "paper.tex": "0693f9d73c65b749959f5a9cc5d46ab42b25549a6cece57486124ce5d33d6783",
            "references.bib": "b0106817cf3bd52e5113a99d731e8b3543ac708c3c2e8b652350c1f55efd4e1d",
            "sources.zip": "67bef37a5518056409b25574fb6a513d5c698acf5f4a9bc21ea8bec60091bd17"
        }
        self.assertEqual({p.name for p in frozen_paper.iterdir()}, set(expected))
        for name, digest in expected.items():
            self.assertEqual(hashlib.sha256((frozen_paper / name).read_bytes()).hexdigest(), digest)
        version = self.topic["archivedSurvey"]["reportVersion"]
        frozen = ARCHIVE / "topic-reports/speculative-decoding" / version
        self.assertTrue((frozen / "manifest.json").is_file())
        self.assertTrue((frozen / "report.json").is_file())
        self.assertEqual(json.loads((frozen / "report.json").read_text(encoding="utf-8"))["version"], version)
        self.assertFalse((ROOT / "topics/speculative-decoding/weekly").exists())
        self.assertFalse((ROOT / "topics/speculative-decoding/survey.json").exists())
        baseline = self.topic["candidateBaseline"]
        self.assertEqual(len(set(baseline)), 105)
        self.assertTrue(set(baseline) <= {row["workId"] for row in self.topic["entries"]})

    def test_daily_report_intake_without_survey_or_weekly_files(self):
        day = (date.fromisoformat(self.topic["coverage"]["lastDay"]) + timedelta(days=1)).isoformat()
        version = "f" * 64
        work_id = "github:vllm-project/vllm#999999999"
        title = "Dynamic speculative verification"
        record = {"day": day, "version": version, "workId": work_id,
                  "stage": "speculative", "title": title, "number": "1"}
        incoming = {"day": day, "sha256": version, "sections": [{"blocks": [
            {"kind": "entry", "workId": work_id, "title": title, "number": "1", "paragraphs": []}
        ]}]}
        updated, added = sync(deepcopy(self.index), {"days": {day: {"current": version}}},
                              {"entries": [record]}, ARCHIVE, incoming=incoming)
        topic = next(t for t in updated["topics"] if t["id"] == self.topic["id"])
        self.assertEqual([row["workId"] for row in added], [work_id])
        self.assertEqual(topic["candidateBaseline"], self.topic["candidateBaseline"])
        self.assertEqual(topic["counts"]["total"], len(self.topic["entries"]) + 1)
        self.assertEqual(topic["coverage"]["lastDay"], day)
        self.assertEqual(topic["entries"][0]["version"], version)
        self.assertEqual(topic["archivedSurvey"], self.topic["archivedSurvey"])
        for field in ("report", "survey", "academicPaper"):
            self.assertNotIn(field, topic)
        self.assertEqual([t for t in updated["topics"] if t["id"] != topic["id"]],
                         [t for t in self.index["topics"] if t["id"] != topic["id"]])


if __name__ == "__main__":
    unittest.main()
