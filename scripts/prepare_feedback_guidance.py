"""Prepare an approved exact-task guidance seed for the existing generator.

Does not run generation or publish. Authentication is read from an external file;
every invocation obtains a fresh, source-checked approval from the website.
"""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SUMMARY_TASKS = frozenset({"daily-summary:bound", "daily-summary:bound:reselect"})
SUMMARY_PAIR = "daily-summary:bound-pair"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Redirects are not allowed for authenticated requests")


def prepare(packet, checkout, seed):
    if (
        packet.get("format") != "website-approved-guidance-v1"
        or packet.get("status") != "approved_not_published"
    ):
        raise ValueError("A current approved strategy is required")
    checkout = Path(checkout).resolve(strict=True)
    actual = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if actual != packet["candidate"]["baseline_version"]:
        raise ValueError("Generator baseline differs from the approved strategy")
    if subprocess.check_output(
        ["git", "-C", str(checkout), "status", "--porcelain"], text=True
    ).strip():
        raise ValueError("Generator checkout must match its clean baseline")
    adapter = checkout / "deploy/daily-report/assemble_current_guidance.py"
    if not adapter.is_file():
        raise ValueError("Existing generator guidance adapter is unavailable")
    artifact = packet["artifact"]
    if hashlib.sha256(artifact["content"].encode("utf-8")).hexdigest() != artifact[
        "sha256"
    ] or any(
        artifact[k] != packet["candidate"]["change_artifact"][k]
        for k in ("sha256", "path", "artifact_id")
    ):
        raise ValueError("Strategy artifact digest does not match")
    guidance = json.loads(artifact["content"])
    if not guidance["guidance"].strip() or not guidance["taskId"]:
        raise ValueError("Empty guidance is not applicable")
    # The upstream adapter loads an immutable release, not a source checkout.
    # Keep the caller's released paths and bind its receipt to the approved
    # baseline before writing an otherwise unusable seed.
    if not isinstance(seed, dict):
        raise ValueError("Generator seed must be an object")
    entry = Path(seed.get("entrypoint", ""))
    source = Path(seed.get("generator_src", ""))
    if not entry.is_absolute() or not source.is_absolute():
        raise ValueError("Generator seed requires absolute active-release paths")
    if entry.is_symlink() or not entry.is_file():
        raise ValueError("Released entrypoint must be a regular file")
    entry = entry.resolve(strict=True)
    if source.resolve(strict=True) != entry.parent / "generator" / "src":
        raise ValueError("Entrypoint and generator/src must belong to the same release")
    receipt_path = entry.parent / "release-receipt.json"
    if receipt_path.is_symlink():
        raise ValueError("Release receipt must be a regular file")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if receipt.get("base_commit") != actual:
        raise ValueError("Active generator release differs from the approved baseline")
    files = receipt.get("files_sha256", {})
    if (
        not isinstance(files, dict)
        or entry.name not in files
        or not any(name.startswith("generator/src/") for name in files)
    ):
        raise ValueError("Incomplete generator release receipt")
    for name, digest in files.items():
        path = entry.parent / name
        if (
            not path.resolve().is_relative_to(entry.parent)
            or path.is_symlink()
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != digest
        ):
            raise ValueError("Generator release checksum differs")
    result = dict(seed)
    tasks = dict(result.get("request_guidance", {}))
    task = guidance["taskId"]
    if task in SUMMARY_TASKS:
        raise ValueError(f"Summary guidance requires approval for both tasks as {SUMMARY_PAIR}")
    if task in tasks or task in result.get("placement_guidance", {}):
        raise ValueError("Existing exact-task guidance must be reconciled manually")
    if task == SUMMARY_PAIR:
        if "overview_checkpoint" in result:
            raise ValueError("Summary guidance cannot be used with an existing overview checkpoint")
        if SUMMARY_TASKS.intersection(tasks) or SUMMARY_TASKS.intersection(
            result.get("placement_guidance", {})
        ):
            raise ValueError("Existing exact-task guidance must be reconciled manually")
        if result.get("summary_context"):
            raise ValueError("Existing summary guidance must be reconciled manually")
        # The upstream summary_context applies to both summary tasks.
        result["summary_context"] = guidance["guidance"]
    else:
        tasks[task] = guidance["guidance"]
        result["request_guidance"] = tasks
    result.setdefault("placement_guidance", {})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument(
        "--cookie-file",
        required=True,
        help="External private file containing the authenticated Cookie header",
    )
    parser.add_argument("--generator-checkout", required=True)
    parser.add_argument(
        "--seed", required=True, help="Existing generator entrypoint seed"
    )
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    from uuid import UUID

    job = str(UUID(args.job))
    origin = urlsplit(args.site)
    if (
        origin.username
        or origin.password
        or origin.path not in {"", "/"}
        or origin.query
        or origin.fragment
        or (
            origin.scheme != "https"
            and not (
                origin.scheme == "http"
                and origin.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        )
    ):
        parser.error("Use an HTTPS website origin or local HTTP origin")
    cookie_path = Path(args.cookie_file)
    if os.name != "nt" and cookie_path.stat().st_mode & 0o077:
        parser.error("Cookie file must only be readable by its owner")
    cookie = cookie_path.read_text().strip()
    if not cookie or "\n" in cookie or "\r" in cookie:
        parser.error("Invalid cookie file")
    request = Request(
        args.site.rstrip("/")
        + "/api/feedback/v1/review/ai-jobs/"
        + job
        + "/improvement/export",
        headers={"Cookie": cookie, "Accept": "application/json"},
    )
    with build_opener(NoRedirect).open(request, timeout=30) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Strategy response exceeds the size limit")
    packet = json.loads(raw)
    result = prepare(
        packet, args.generator_checkout, json.loads(Path(args.seed).read_text())
    )
    # Exclusive creation avoids replacing a configuration or an earlier candidate.
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print("Approved strategy seed prepared. Generation and publication were not run.")


if __name__ == "__main__":
    main()
