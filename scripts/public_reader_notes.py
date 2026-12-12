"""Public reader notes only; internal review queues stay in the source bundle."""

import re
import runpy
from pathlib import Path

# Reuse the backend's stdlib-only policy without importing service dependencies
# or changing sys.path. Importers run from the complete website checkout.
is_internal_review = runpy.run_path(
    str(
        Path(__file__).resolve().parents[1]
        / "server/src/research_workbench/public_reader_note_policy.py"
    )
)["is_internal_review"]


def clean_reader_notes(value):
    """Discard a contaminated note in full, never truncate IDs into public text."""
    notes = [value] if isinstance(value, str) else value or []
    return [
        re.sub(r"\s+", " ", note).strip()
        for note in notes
        if note.strip() and not is_internal_review(note)
    ]


def reader_summary(counts, pending):
    total = sum(counts.values())
    suffix = "；部分条目仍待核对。" if pending else "。"
    return f"本期共 {total} 条更新，含 {counts['papers']} 篇论文{suffix}"
