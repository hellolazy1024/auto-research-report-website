"""Isolated flow-index input shared by Python and frontend regressions."""
import json
import tempfile
from pathlib import Path

from report_archive import flow_index, load_search_titles


def cross_day_index():
    work_id = "github:vllm-project/vllm-ascend#20427"
    older_version = next(version for version, identity in load_search_titles() if identity == work_id)
    newer_version = "0" * 64

    def entry(identity, number, title):
        return {"kind": "entry", "workId": identity, "number": number, "title": title,
                "paragraphs": [[{"text": "Literal entry evidence."}]]}

    reports = [
        {"day": "2026-12-09", "sha256": newer_version, "sections": [{
            "key": "startup", "title": "Startup", "blocks": [
                entry(work_id, "A2", "Newer display title"),
                entry("github:vllm-project/vllm#20427", "V1", "Other repository entry"),
            ],
        }]},
        {"day": "2026-10-31", "sha256": older_version, "sections": [{
            "key": "startup", "title": "Startup", "blocks": [entry(work_id, "A1", "Older display title")],
        }]},
    ]
    # These are temporary synthetic reports; published report.json and the title registry stay untouched.
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        catalog = {"days": {}}
        for report in reports:
            path = root / report["day"] / report["sha256"]
            path.mkdir(parents=True)
            (path / "report.json").write_text(json.dumps(report), encoding="utf-8")
            catalog["days"][report["day"]] = {"current": report["sha256"]}
        return flow_index(root, catalog)


if __name__ == "__main__":
    print(json.dumps(cross_day_index(), ensure_ascii=True))
