"""Verify the reviewed producer before starting any execution or listener."""

import hashlib
import importlib.util
import json
from importlib.resources import files
from pathlib import Path

PRODUCER_COMMIT = "7463944f8cb4f845ef70efeb6ce7c78c9485128b"


def verify_producer():
    lock = json.loads(files("research_execution").joinpath("producer-lock.json").read_text())
    if lock["commit"] != PRODUCER_COMMIT:
        raise ValueError("producer lock does not match the reviewed revision")
    spec = importlib.util.find_spec("sage_vllm_daily")
    if spec is None or not spec.origin:
        raise ValueError("install the fixed daily research program in the engine environment")
    root = Path(spec.origin).resolve().parent
    expected_modules = {name for name in lock["files"] if name.endswith(".py")}
    actual_modules = {path.relative_to(root).as_posix() for path in root.rglob("*.py")}
    if actual_modules != expected_modules:
        raise ValueError("producer modules differ from the fixed unmodified revision")
    for name, digest in lock["files"].items():
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("producer bytes differ from the fixed unmodified revision")
    for name in ("topics.jobs", "topics.query", "topics.pdf", "topics.reports"):
        module = importlib.util.find_spec("sage_vllm_daily." + name)
        if (
            module is None
            or not module.origin
            or Path(module.origin).resolve() != root / (name.replace(".", "/") + ".py")
        ):
            raise ValueError("producer module resolution differs from the fixed revision")
    return {
        "commit": PRODUCER_COMMIT,
        "sourceTree": lock["sourceTree"],
        "files": len(lock["files"]),
    }


def producer_classes():
    verify_producer()
    from sage_vllm_daily.topics.jobs import InstanceLock, ResearchWorker

    return InstanceLock, ResearchWorker
