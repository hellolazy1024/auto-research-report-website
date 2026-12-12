"""Reconcile ACL Graph discovery leads without writing daily or survey history."""
from collections import Counter
from copy import deepcopy
from datetime import date
import argparse
import json
from pathlib import Path
import re

from report_archive import flow_index, write_json

REPO = Path(__file__).resolve().parents[1]
ROW_KEYS = ("day", "version", "stage", "number", "workId", "title")
IDENTITY = re.compile(r"^github:([^#]+)#([1-9][0-9]*)$")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def reconcile(index, catalog, flow, archive, repo=REPO):
    """Return a new index; reject fabricated flow rows before projecting anything."""
    if flow != flow_index(archive, catalog):
        raise ValueError("Daily flow differs from real current daily reports")
    source = load(repo / "topics/aclgraph/candidates.json")
    if source["schemaVersion"] != 1:
        raise ValueError("Unsupported ACL Graph candidate source")
    result = deepcopy(index)
    topic = next(t for t in result["topics"] if t["id"] == "aclgraph")
    rows = flow["entries"]
    real = {tuple(r[k] for k in ROW_KEYS) for r in rows}
    known = set()
    for entry in topic["entries"]:
        if tuple(entry[k] for k in ROW_KEYS) not in real or entry["workId"] in known:
            raise ValueError("Invalid or duplicate daily candidate: " + entry["workId"])
        known.add(entry["workId"])

    selected = set()
    for candidate in source["dailyCandidates"]:
        work_id = candidate["workId"]
        if work_id in selected or candidate["label"] not in topic["labels"]:
            raise ValueError("Invalid candidate selection: " + work_id)
        selected.add(work_id)
        matches = [r for r in rows if r["workId"] == work_id and r["day"] >= source["dailyFrom"]]
        if not matches:
            raise ValueError("Missing real daily candidate: " + work_id)
        if work_id in known:
            continue
        row = max(matches, key=lambda r: (r["day"], r["number"]))
        repository, number = IDENTITY.fullmatch(work_id).groups()
        report = load(archive / row["day"] / row["version"] / "report.json")
        block = next(b for s in report["sections"] if s["key"] == row["stage"]
                     for b in s["blocks"] if b.get("kind") == "entry" and b.get("number") == row["number"])
        method = next(("".join(p.get("text", "") for p in parts)
                       for parts in block.get("paragraphs", [])[1:]), "")
        topic["entries"].append({**{key: row[key] for key in ROW_KEYS}, "label": candidate["label"], "method": "manual",
            "reason": candidate["reason"] + "（日报候选，待一手核验）",
            "repository": repository.rsplit("/", 1)[-1], "summary": method,
            "url": f"https://github.com/{repository}/pull/{number}",
            "sourceScope": "daily_report", "verification": "pending_primary_review"})
        known.add(work_id)
    topic["entries"].sort(key=lambda r: (r["day"], r["workId"]), reverse=True)
    entries = topic["entries"]
    topic["counts"].update(total=len(entries),
        byRepository=dict(Counter(r["repository"] for r in entries)),
        byLabel=dict(Counter(r["label"] for r in entries)),
        manualIncluded=sum(r["method"] == "manual" for r in entries))
    first, last = min(catalog["days"]), max(catalog["days"])
    topic["coverage"] = {"firstDay": first, "lastDay": last,
        "days": len(catalog["days"]), "prs": len(rows),
        "distinctPrs": len({r["workId"] for r in rows}),
        "calendarDays": (date.fromisoformat(last) - date.fromisoformat(first)).days + 1,
        "scope": "catalog_current_daily_reports; days=archived days; prs=flow occurrences, not selected candidates"}

    problems = sum((load(repo / f"src/pages/aclgraph-data/problems-{part}.json")
                    for part in ("1-2", "3-4", "5-6")), [])
    analysis_prs, analysis_papers = [], []
    for problem in problems:
        for card in problem["papers"]:
            analysis_papers.append({"problemId": problem["id"], "cardId": card["id"], "sourceUrl": card["url"]})
        for card in problem["prs"]:
            primary = [{k: ref[k] for k in ("refId", "sourceUrl", "sourceRevision", "checkedAt", "level", "applicability")}
                       for ref in card["evidenceRefs"] if ref.get("sourceRevision") and ref.get("checkedAt")]
            daily = [{k: row[k] for k in ROW_KEYS} for row in rows if row["workId"] == card["prId"]]
            analysis_prs.append({"problemId": problem["id"], "cardId": card["id"], "workId": card["prId"],
                "sourceUrl": card["url"], "stateAtCardReview": card["state"],
                "sourceScope": "daily_report" if daily else "external_primary" if primary else "topic_card_unreviewed",
                "dailyOccurrences": daily, "primaryEvidence": primary})
    if len({r["workId"] for r in analysis_prs}) != len(analysis_prs):
        raise ValueError("Duplicate analysis PR identity")
    topic["evidenceIndex"] = {"schemaVersion": 1, "checkedAt": source["checkedAt"],
        "selectionSource": "topics/aclgraph/candidates.json", "boundary": source["boundary"],
        "dailyFrom": source["dailyFrom"], "dailyThrough": last,
        "analysisCounts": {"problems": len(problems), "papers": len(analysis_papers),
                           "prs": len(analysis_prs), "cards": len(analysis_papers) + len(analysis_prs)},
        "analysisPrs": analysis_prs, "analysisPapers": analysis_papers,
        "primaryReviewedPrs": sum(bool(r["primaryEvidence"]) for r in analysis_prs),
        "sourceScopeCounts": dict(Counter(r["sourceScope"] for r in analysis_prs))}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    archive = REPO / "public/word-reports"
    path = archive / "topics.json"
    before = load(path)
    after = reconcile(before, load(archive / "catalog.json"), load(archive / "flow-index.json"), archive)
    if args.check and before != after:
        parser.exit(1, "ACL Graph index is stale; run python -X utf8 scripts/aclgraph_curation.py\n")
    if not args.check:
        write_json(path, after)
    topic = next(t for t in after["topics"] if t["id"] == "aclgraph")
    print(f"ACL Graph index {'verified' if args.check else 'reconciled'}: {topic['counts']['total']} daily leads; "
          f"{topic['evidenceIndex']['analysisCounts']['cards']} analysis cards")


if __name__ == "__main__":
    main()
