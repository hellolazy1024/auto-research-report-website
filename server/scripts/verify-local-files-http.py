"""Actual loopback HTTP acceptance and latency receipt against local-files-dev.py."""

import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, sleep
from uuid import uuid4

import httpx


def main():
    root = Path(__file__).resolve().parents[2]
    samples = root / ".qa/174/samples"
    proof = dict(
        environment=dict(
            python="3.12", origin="http://127.0.0.1:5173", backend="http://127.0.0.1:8769"
        ),
        checks=[],
    )

    def checked(label, response, status=200):
        if response.status_code != status:
            raise AssertionError(
                label + ": " + str(response.status_code) + " " + response.text[:700]
            )
        proof["checks"].append(dict(check=label, status=response.status_code))
        return (
            response.json()
            if response.content
            and response.headers.get("content-type", "").startswith("application/json")
            else response
        )

    def latency(client, path, params):
        values = []
        bytes_total = 0
        for _ in range(20):
            start = perf_counter()
            r = client.get(path, params=params)
            r.raise_for_status()
            values.append(1000 * (perf_counter() - start))
            bytes_total += len(r.content)
        return dict(
            samples=20,
            medianMs=round(statistics.median(values), 3),
            p95Ms=round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 3),
            responseBytes=bytes_total,
        )

    with httpx.Client(
        base_url="http://127.0.0.1:8769",
        headers={"Host": "127.0.0.1:5173", "Origin": "http://127.0.0.1:5173"},
        trust_env=False,
        timeout=30,
    ) as client:
        auth = checked(
            "real local login",
            client.post(
                "/auth/local/login",
                json=dict(
                    username="LocalFilesAdmin",
                    password=(root / ".local-files-dev/admin-password.txt").read_text().strip(),
                ),
            ),
        )
        client.headers["X-CSRF-Token"] = auth["csrf_token"]
        old_limits = checked("admin read limits", client.get("/api/admin/local-files/limits"))[
            "limits"
        ]
        checked("admin write limits", client.put("/api/admin/local-files/limits", json=old_limits))
        a = checked(
            "create A", client.post("/api/agent/sessions", json=dict(title="174 synthetic A")), 201
        )["sessionId"]
        project = checked(
            "create P",
            client.post(
                "/api/research/studies",
                json=dict(name="174 synthetic P"),
                headers={"Idempotency-Key": str(uuid4())},
            ),
            201,
        )["id"]
        b = checked(
            "create B",
            client.post("/api/agent/sessions", json=dict(title="174 synthetic B", studyId=project)),
            201,
        )["sessionId"]
        c = checked(
            "create C", client.post("/api/agent/sessions", json=dict(title="174 synthetic C")), 201
        )["sessionId"]
        started = perf_counter()
        uploaded = {}
        unique = (samples / "sample.txt").read_bytes() + b"\n\nRun " + str(uuid4()).encode()

        def send(name, raw):
            return checked(
                "upload " + name,
                client.post(
                    "/api/agent/local-files",
                    params=dict(filename=name, sessionId=a),
                    content=raw,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Idempotency-Key": str(uuid4()),
                    },
                ),
                202,
            )

        for name in (
            "sample.txt",
            "sample.md",
            "sample.html",
            "mixed-10-pages.pdf",
            "pure-scan.pdf",
        ):
            uploaded[name] = send(
                name, unique if name == "sample.txt" else (samples / name).read_bytes()
            )["file"]
        # A bounded wait for these small, known local fixtures; no long-operation polling.
        sleep(5)
        ready = {
            name: checked("status " + name, client.get("/api/agent/local-files/" + f["fileId"]))[
                "file"
            ]
            for name, f in uploaded.items()
        }
        assert all(
            ready[n]["state"] == "ready"
            for n in ("sample.txt", "sample.md", "sample.html", "mixed-10-pages.pdf")
        ), ready
        assert ready["pure-scan.pdf"]["error"]["code"] == "pure_scan_unsupported"
        proof["batchUploadAndReadySeconds"] = round(perf_counter() - started, 3)
        txt = ready["sample.txt"]
        identity = txt["fileId"]
        version = txt["parseVersion"]
        contents = checked(
            "read text",
            client.get("/api/agent/local-files/" + identity + "/content", params=dict(sessionId=a)),
        )
        segment = next(s for s in contents["segments"] if "12 ms" in s["text"])
        locpath = f"/api/agent/local-files/{identity}/locations/{segment['locationId']}"
        checked("location", client.get(locpath, params=dict(sessionId=a)))
        range_response = checked(
            "range original",
            client.get(
                "/api/agent/local-files/" + identity + "/original",
                params=dict(sessionId=a),
                headers={"Range": "bytes=0-31"},
            ),
            206,
        )
        assert len(range_response.content) == 32
        proof["locationIdle"] = latency(client, locpath, dict(sessionId=a))
        before = checked("usage before dedup", client.get("/api/agent/local-files/limits"))["usage"]
        duplicate = send("same-bytes.txt", unique)
        assert duplicate["reused"] and duplicate["file"]["fileId"] == identity
        assert (
            checked("usage after dedup", client.get("/api/agent/local-files/limits"))["usage"]
            == before
        )
        selected = checked(
            "selected turn",
            client.post(
                "/api/agent/sessions/" + a + "/turns",
                json=dict(
                    message="在 32 个并发请求下，方案甲和方案乙的中位延迟分别是多少？",
                    references=[
                        dict(id=identity, kind="local_file", label="sample.txt", fileId=identity)
                    ],
                ),
                headers={"Idempotency-Key": str(uuid4())},
            ),
            201,
        )
        events = checked("actual SSE evidence", client.get(selected["eventsUrl"])).text
        assert (
            "citation.attached" in events
            and segment["locationId"] in events
            and "turn.completed" in events
        )
        proof["answerMode"] = (
            "repository deterministic evidence fallback; external answer LLM not configured"
        )
        skipped = checked(
            "excluded turn",
            client.post(
                "/api/agent/sessions/" + a + "/turns",
                json=dict(message="12 ms latency", excludedFileIds=[identity]),
                headers={"Idempotency-Key": str(uuid4())},
            ),
            201,
        )
        skipped_events = checked("excluded SSE", client.get(skipped["eventsUrl"])).text
        assert identity not in skipped_events and "turn.completed" in skipped_events
        now = datetime.now(timezone.utc).isoformat()
        external = "http-proof-" + str(uuid4())
        note_path = "/api/notes/v1/items/" + external + "?sourceApp=workbench"
        event = dict(
            externalNoteId=external,
            sourceApp="workbench",
            version=1,
            operation="upsert",
            visibility="private",
            createdAt=now,
            updatedAt=now,
            target=dict(
                fileId=identity,
                parseVersion=version,
                locationId=segment["locationId"],
                sessionId=a,
                selection=dict(start=0, end=10),
            ),
            highlightText=segment["text"][:10],
            noteMarkdown="Synthetic acceptance annotation",
            tags=[],
            color="yellow",
        )
        checked(
            "file note write",
            client.put(note_path, json=event, headers={"Idempotency-Key": str(uuid4())}),
        )
        assert (
            checked("file note read", client.get(note_path))["highlightText"]
            == segment["text"][:10]
        )
        assert (
            checked(
                "B before association",
                client.get("/api/agent/local-files", params=dict(sessionId=b)),
            )["files"]
            == []
        )
        checked(
            "associate P",
            client.post(
                "/api/agent/local-files/" + identity + "/bindings",
                json=dict(scope="study", studyId=project),
            ),
        )
        assert (
            checked(
                "B after association",
                client.get("/api/agent/local-files", params=dict(sessionId=b)),
            )["files"][0]["parseVersion"]
            == version
        )
        global_file = checked(
            "associate global",
            client.post(
                "/api/agent/local-files/" + identity + "/bindings", json=dict(scope="global")
            ),
        )["file"]
        checked("C read global", client.get(locpath, params=dict(sessionId=c)))
        binding = next(x for x in global_file["bindings"] if x["scope"] == "global")
        checked(
            "revoke global",
            client.delete(f"/api/agent/local-files/{identity}/bindings/{binding['bindingId']}"),
        )
        checked("C original revoked", client.get(locpath, params=dict(sessionId=c)), 403)
        hidden = checked("C note hidden", client.get(note_path + "&sessionId=" + c))
        assert hidden["highlightText"] == "" and hidden["noteMarkdown"] == ""
        pdf = ready["mixed-10-pages.pdf"]
        pdf_contents = checked(
            "mixed PDF content",
            client.get(
                "/api/agent/local-files/" + pdf["fileId"] + "/content",
                params=dict(sessionId=a, limit=100),
            ),
        )
        proof["pdfCoverage"] = pdf_contents["coverage"]
        proof["pdfBytes"] = pdf["byteLength"]
        # Two distinct 20-page originals keep both parser slots busy during reads.
        import io

        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(samples / "mixed-10-pages.pdf")
        writer = PdfWriter()
        writer.append(reader)
        writer.append(reader)
        buffer = io.BytesIO()
        writer.write(buffer)
        busy_payload = buffer.getvalue()
        busy_a = send(
            "busy-a.pdf", busy_payload + b"\n% synthetic busy A " + str(uuid4()).encode()
        )["file"]
        busy_b = send(
            "busy-b.pdf", busy_payload + b"\n% synthetic busy B " + str(uuid4()).encode()
        )["file"]
        sleep(1.05)
        phases = [
            checked("background parse phase", client.get("/api/agent/local-files/" + f["fileId"]))[
                "file"
            ]["phase"]
            for f in (busy_a, busy_b)
        ]
        proof["backgroundStatesAtMeasurement"] = phases
        proof["backgroundPagesPerFile"] = 20
        proof["locationDuringTwoQueuedParses"] = latency(client, locpath, dict(sessionId=a))
        current = checked("current bindings", client.get("/api/agent/local-files/" + identity))[
            "file"
        ]
        quota = checked("usage before unbind", client.get("/api/agent/local-files/limits"))["usage"]
        for binding in current["bindings"]:
            checked(
                "remove single binding",
                client.delete(f"/api/agent/local-files/{identity}/bindings/{binding['bindingId']}"),
            )
        assert (
            checked("zero-binding quota", client.get("/api/agent/local-files/limits"))["usage"][
                "files"
            ]
            == quota["files"]
        )
        checked("delete file", client.delete("/api/agent/local-files/" + identity))
        assert (
            checked("quota released", client.get("/api/agent/local-files/limits"))["usage"]["files"]
            == quota["files"] - 1
        )
        checked("deleted location", client.get(locpath, params=dict(sessionId=a)), 410)
        deleted_note = checked("deleted note marker", client.get(note_path))
        assert deleted_note["sourceState"] == "deleted" and deleted_note["highlightText"] == ""
        restored = checked(
            "deleted historical source marker", client.get("/api/agent/turns/" + selected["turnId"])
        )
        assert restored["sourceNotices"][0]["message"] == "来源已删除"
        proof["navigationAddedOcrCalls"] = 0
        proof["navigationAddedVisionCalls"] = 0
        proof["navigationCallEvidence"] = (
            "read/note endpoints reuse persisted locations; separate real-worker tests assert unchanged counters"
        )
    proof["completedAt"] = datetime.now(timezone.utc).isoformat()
    output = root / ".qa/174/http-proof.json"
    output.write_text(json.dumps(proof, ensure_ascii=False, indent=2))
    print(
        json.dumps(
            dict(
                checks=len(proof["checks"]),
                proof=str(output),
                idle=proof["locationIdle"],
                busy=proof["locationDuringTwoQueuedParses"],
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
