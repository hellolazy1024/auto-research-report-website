"""Portable reviewed cases for the existing generator FeedbackBatch contract.

This is a read-only handoff, not a candidate, evaluation or publication receipt.
The consumer must revalidate this material before each use and bind its actual
generator baseline separately. All case text remains untrusted data.
"""

import hashlib
import re

from .feedback_batches import CATEGORIES, verify
from .feedback_store import FeedbackError, encoded

CONTRACT_COMMIT = "461d5de22cb165a2fbae4c67340d89ee08af3d2e"
MAX_BYTES = 2_000_000


def material(store, resolver, batch):
    frozen = store.read_batch(batch, resolver)
    if not 1 <= frozen["originalCount"] <= 50 or frozen["validCount"] != frozen["originalCount"]:
        raise FeedbackError(409, "batch_source_changed")
    cases = []
    for group in frozen["groups"]:
        for ref in group["items"]:
            item = store.detail(ref["id"], reviewer=True)
            if (
                (item["revision"], item["decisionVersion"])
                != (ref["revision"], ref["decisionVersion"])
                or item["assessment"] != "accepted"
                or item["category"] not in CATEGORIES
                or item["category"] != group["category"]
                or item["snapshot"]["target"] != group["target"]
            ):
                raise FeedbackError(409, "feedback_conflict")
            verify(item["snapshot"], resolver)
            cases.append(
                {
                    "format": "website-reviewed-feedback-v1",
                    "feedbackId": item["id"],
                    "revision": item["revision"],
                    "decisionVersion": item["decisionVersion"],
                    "source": item["snapshot"],
                    "rating": item["rating"],
                    "reason": item["reason"],
                    "note": item["note"],
                    "category": item["category"],
                    "reviewResult": item["result"],
                    "evidenceStatus": "reviewed_observation",
                }
            )
    return sorted(cases, key=lambda case: case["feedbackId"])


def build(store, resolver, batch, baseline_version, authorize):
    """Return exact UTF-8 artifact bytes as text, without writing or dispatching."""
    authorize()
    if not isinstance(baseline_version, str) or not re.fullmatch("[a-f0-9]{40}", baseline_version):
        raise FeedbackError(422, "invalid_request")
    cases = material(store, resolver, batch)
    refs, artifacts = [], []
    for case in cases:
        text = encoded(case) + "\n"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        identifier = f"{case['feedbackId']}-r{case['revision']}-d{case['decisionVersion']}"
        ref = {"artifact_id": identifier, "path": "cases/" + digest + ".json", "sha256": digest}
        refs.append(ref)
        artifacts.append({**ref, "content": text})
    packet = {
        "format": "website-feedback-handoff-v1",
        "websiteBatchId": batch,
        "generatorContractCommit": CONTRACT_COMMIT,
        "baselineBinding": "declared_only",
        "status": "reviewed_material",
        "requiresRevalidation": True,
        "feedbackBatch": {
            "baseline_version": baseline_version,
            "traces": [],
            "reviewed_cases": refs,
        },
        "artifacts": artifacts,
    }
    packet["materialSha256"] = hashlib.sha256(encoded(cases).encode("utf-8")).hexdigest()
    if len(encoded(packet).encode("utf-8")) > MAX_BYTES:
        raise FeedbackError(422, "invalid_material")
    # Recheck after source resolution and authorization, which may be slow or
    # observe a concurrent edit/revocation. Do not silently shrink a frozen batch.
    authorize()
    if material(store, resolver, batch) != cases:
        raise FeedbackError(409, "feedback_conflict")
    authorize()
    final = store.read_batch(batch, resolver)
    expected = sorted((c["feedbackId"], c["revision"], c["decisionVersion"]) for c in cases)
    current = sorted(
        (i["id"], i["revision"], i["decisionVersion"]) for g in final["groups"] for i in g["items"]
    )
    if final["originalCount"] != final["validCount"] or current != expected:
        raise FeedbackError(409, "batch_source_changed")
    return packet
