"""Offline import regressions for the real 12-09 notice and both import paths."""

import hashlib
import json
import runpy
import unittest
from pathlib import Path

import test_chapter_intros as word_fixture
import test_pipeline_report as pipeline_fixture
from public_reader_notes import clean_reader_notes, is_internal_review, reader_summary

ROOT = Path(__file__).resolve().parents[1]
OLD_VERSION = "0d2e3327157c7430a30f35b95fe0c2ed2ed22a829106be14a575df36c003fe95"
OLD = ROOT / "public/word-reports/2026-12-09" / OLD_VERSION / "report.json"
IMPORTER = runpy.run_path(str(Path(__file__).with_name("import-pipeline-report.py")))


class PublicReaderNotesTest(unittest.TestCase):
    def test_shared_contract_cases_in_both_official_importers(self):
        cases = json.loads((ROOT / "docs/contracts/public-reader-notes/cases.json").read_bytes())[
            "cases"
        ]
        for row in cases:
            with self.subTest(case=row["id"]):
                self.assertEqual(is_internal_review(row["text"]), row["internal"])
                self.assertEqual(
                    clean_reader_notes(row["text"]), [] if row["internal"] else [row["text"]]
                )
        # Exercise the import boundary itself, rather than only its predicate.
        case = self.pipeline_case()
        probes = [r for r in cases if r["id"].startswith("audit-")]
        for row in probes:
            case.report["reader_notes"] = row["text"]
            case.report["coverage_notice"] = None
            case.write_run()
            result = case.load()[0]
            if row["internal"]:
                self.assertEqual(
                    result["intro"], [[{"text": reader_summary(result["counts"], True)}]]
                )
            else:
                self.assertEqual(result["intro"][1][0]["text"], row["text"])

    def test_real_two_review_paragraphs_and_layout_variants_are_discarded_in_full(self):
        notice = json.loads(OLD.read_bytes())["intro"][1][0]["text"]
        self.assertEqual(len(notice), 12246)
        paragraphs = notice.split("\n\n")[-2:]
        self.assertTrue(paragraphs[0].startswith("待人工审稿签字"))
        self.assertTrue(paragraphs[1].startswith("待人工审稿："))
        for paragraph in [notice, *paragraphs, paragraphs[1].replace("：", ":", 1)]:
            self.assertEqual(clean_reader_notes(paragraph), [])
        for marker in (
            "待 人工\n审稿 签字",
            "待人工审稿 \n：private-id",
            "待人工审稿: private-id",
            "upstream_alert_unresolved:id",
            "claim_not_supported:id",
            "reader_receipt_missing:id",
            "needs_revision",
            "github: pull : repo#1",
            "arxiv:2612.11762@v1",
            "arxiv:hep-th/9901001@v2",
        ):
            with self.subTest(marker=marker):
                self.assertTrue(is_internal_review(marker))
                self.assertEqual(clean_reader_notes("说明\n\n" + marker), [])
        self.assertFalse(is_internal_review("https://arxiv.org/abs/2612.11762v1"))
        self.assertFalse(is_internal_review("https://github.com/vllm-project/vllm/pull/123"))

    def test_normal_204_character_reader_note_is_preserved(self):
        catalog = json.loads((ROOT / "public/word-reports/catalog.json").read_bytes())
        record = catalog["days"]["2026-12-07"]
        version = next(v for v in record["versions"] if v["sha256"] == record["current"])
        note = json.loads((ROOT / "public/word-reports" / version["path"]).read_bytes())["intro"][
            1
        ][0]["text"]
        self.assertEqual(len(note), 204)
        self.assertEqual(clean_reader_notes(note), [note])

    def pipeline_case(self):
        case = pipeline_fixture.PipelineReportTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_pipeline_prefers_new_string_or_list_contract_and_cleans_legacy_notes(self):
        case = self.pipeline_case()
        for notes in (
            "本期来源覆盖说明。",
            ["本期来源覆盖说明。", "仍有条目待核对。"],
            ["本期来源覆盖说明。", "claim_not_supported:secret"],
        ):
            case.report["reader_notes"] = notes
            case.report["coverage_notice"] = "待人工审稿：private-id"
            case.write_run()
            report = case.load()[0]
            self.assertEqual([p[0]["text"] for p in report["intro"]][1:], clean_reader_notes(notes))
            self.assertNotIn("secret", json.dumps(report))
        for notes in (None, [], "", ["待人工审稿：secret"]):
            case.report["reader_notes"] = notes
            case.report["coverage_notice"] = "正常旧版说明。"
            case.write_run()
            self.assertEqual(case.load()[0]["intro"][1][0]["text"], "正常旧版说明。")
        case.report["reader_notes"] = [123]
        case.write_run()
        with self.assertRaisesRegex(ValueError, "读者说明"):
            case.load()

    def test_fallback_uses_body_counts_and_actual_pending_state_even_with_empty_checklist(self):
        case = self.pipeline_case()
        case.report["coverage_notice"] = json.loads(OLD.read_bytes())["intro"][1][0]["text"]
        (case.run_dir / "review-checklist.json").write_text("[]", encoding="utf-8")
        case.write_run()
        report, figure, metadata = case.load()
        self.assertEqual(
            report["intro"], [[{"text": "本期共 1 条更新，含 0 篇论文；部分条目仍待核对。"}]]
        )
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["pipelineStatus"], "complete_with_pending")
        entry = next(b for b in report["sections"][2]["blocks"] if b["kind"] == "entry")
        self.assertTrue(entry["needsReview"])
        IMPORTER["save_report"](case.output, report, figure, reviewed=True)
        self.assertEqual(
            json.loads(
                (case.output / report["day"] / report["sha256"] / "report.json").read_bytes()
            )["publicationStatus"],
            "reviewed",
        )
        self.assertEqual(metadata["counts"], {"upstream": 1, "ascend": 0, "papers": 0})
        case.entry["card"]["needs_review"] = False
        case.report["coverage_notice"] = None
        case.write_run(status="completed_program_checks")
        self.assertEqual(case.load()[0]["intro"][0][0]["text"], "本期共 1 条更新，含 0 篇论文。")

    def test_view_v4_has_a_distinct_identity_and_keeps_the_old_archive_immutable(self):
        case = self.pipeline_case()
        case.write_run()
        report, figure, _ = case.load()
        raw = (case.run_dir / "report.json").read_bytes()
        payload = raw + hashlib.sha256(figure).digest() + b"complete_with_pending"
        old_digest = hashlib.sha256(b"pipeline-report-view/3\x00" + payload).hexdigest()
        self.assertEqual(
            report["sha256"], hashlib.sha256(b"pipeline-report-view/4\x00" + payload).hexdigest()
        )
        self.assertNotEqual(old_digest, report["sha256"])
        old = json.loads(json.dumps(report))
        old["sha256"] = old_digest
        old["sections"][1]["figure"] = f"{old['day']}/{old_digest}/flow.png"
        IMPORTER["save_report"](case.output, old, figure)
        path = case.output / old["day"] / old_digest / "report.json"
        before = path.read_bytes()
        IMPORTER["save_report"](case.output, report, figure, promote=True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(case.catalog()["current"], report["sha256"])

    def test_docx_noisy_preamble_is_cleaned_and_entry_source_is_intact(self):
        raw = word_fixture.fixture()
        from io import BytesIO
        from zipfile import ZipFile

        for noise in (
            "待人工审稿：private-id",
            "待人工审稿: private-id",
            "review_checklist: card_id=foo reasons=draft_missing",
            "待核条目：foo（checkpoint_receipt_missing_or_unconfirmed）",
            "待人工\u200b审稿：secret",
            json.loads(OLD.read_bytes())["intro"][1][0]["text"],
        ):
            buffer = BytesIO()
            with ZipFile(BytesIO(raw)) as source, ZipFile(buffer, "w") as output:
                for name in source.namelist():
                    content = source.read(name)
                    if name == "word/document.xml":
                        from xml.sax.saxutils import escape

                        paragraph = f"<w:p><w:r><w:t>{escape(noise)}</w:t></w:r></w:p>"
                        content = content.replace(b"<w:body>", ("<w:body>" + paragraph).encode())
                    output.writestr(name, content)
            report, _ = word_fixture.IMPORTER["parse"](word_fixture.NAME, buffer.getvalue())
            self.assertEqual(report["intro"][0][0]["text"], reader_summary(report["counts"], True))
            self.assertNotIn("private-id", json.dumps(report))
            entry = next(b for b in report["sections"][2]["blocks"] if b["kind"] == "entry")
            self.assertEqual(entry["workId"], "github:vllm-project/vllm#123")
            self.assertEqual(entry["paragraphs"][0][0]["text"], "原条目完整正文。")
            self.assertEqual(report["warnings"], [])

    def test_docx_keeps_a_legitimate_url_containing_a_machine_word(self):
        from io import BytesIO
        from zipfile import ZipFile

        note = "来源 https://example.org/needs_revision-guide"
        buffer = BytesIO()
        with ZipFile(BytesIO(word_fixture.fixture())) as source, ZipFile(buffer, "w") as output:
            for name in source.namelist():
                raw = source.read(name)
                if name == "word/document.xml":
                    raw = raw.replace(
                        b"<w:body>",
                        ("<w:body><w:p><w:r><w:t>" + note + "</w:t></w:r></w:p>").encode(),
                    )
                output.writestr(name, raw)
        report, _ = word_fixture.IMPORTER["parse"](word_fixture.NAME, buffer.getvalue())
        self.assertEqual(report["intro"], [[{"text": note}]])
