"""Extract one PDF page inside a resource-limited child, never in the API process."""

import json
import os
import re
import resource
import sys

# Set limits before importing or opening the untrusted PDF. Output is an anonymous FD;
# RLIMIT_FSIZE still bounds writes and no derivative is kept on disk.
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))


def unsupported_document(doc):
    catalog = doc.pdf_catalog()
    # insert_pdf does not preserve these document-wide rendering contexts.
    if any(
        doc.xref_get_key(catalog, key)[0] != "null" for key in ("OCProperties", "OutputIntents")
    ):
        return True
    if doc.need_appearances():
        return True
    kind, value = doc.xref_get_key(catalog, "AcroForm/XFA")
    return kind != "null"


def appearance_signature(page):
    annots = [(a.type[0], tuple(a.rect)) for a in page.annots() or ()]
    widgets = [
        (w.field_type, w.field_name, w.field_value, tuple(w.rect)) for w in page.widgets() or ()
    ]
    return annots, widgets


def invisible_link(doc, link):
    """Prove a dropped cross-page link has no canvas appearance.

    A missing border entry defaults to a visible border in the PDF contract;
    only explicit zero-width BS/Border plus absent AP is accepted.
    """
    xref = link.get("xref")
    if not isinstance(xref, int) or xref <= 0:
        return False
    if doc.xref_get_key(xref, "AP")[0] != "null":
        return False
    if doc.xref_get_key(xref, "BS")[0] != "null":
        kind, width = doc.xref_get_key(xref, "BS/W")
        return kind in {"int", "real"} and float(width) == 0
    kind, border = doc.xref_get_key(xref, "Border")
    if kind != "array":
        return False
    number = r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
    match = re.fullmatch(
        r"\[\s*(" + number + r")\s+(" + number + r")\s+(" + number + r")\s*\]", border
    )
    return match is not None and float(match[3]) == 0


def main():
    import pymupdf

    try:
        from research_workbench.local_files.fd_input import read_inherited

        page_no = int(sys.argv[2])
        with os.fdopen(int(sys.argv[1]), "rb") as original:
            raw = read_inherited(original.fileno())
        with pymupdf.open(stream=raw, filetype="pdf") as source:
            if source.needs_pass or not source.is_pdf:
                return dict(status="unavailable", reason="unsupported_structure")
            if not 1 <= page_no <= len(source):
                return dict(status="not_found")
            if sys.argv[3] == "probe":
                return dict(status="ok")
            if unsupported_document(source):
                return dict(status="unavailable", reason="unsupported_structure")
            page = source[page_no - 1]
            # These interactive media need a document context or external player.
            if any(a.type[0] in {18, 19, 20, 22, 26, 27} for a in page.annots() or ()):
                return dict(status="unavailable", reason="unsupported_structure")
            # insert_pdf drops cross-page destinations. PDF.js renders only
            # the canvas here, so a proven invisible link may safely be omitted;
            # any visible or uncertain appearance still requires the original.
            if any(
                link.get("kind") == pymupdf.LINK_GOTO
                and link.get("page") != page_no - 1
                and not invisible_link(source, link)
                for link in page.get_links()
            ):
                return dict(status="unavailable", reason="unsupported_structure")
            with pymupdf.open() as output:
                output.insert_pdf(
                    source,
                    from_page=page_no - 1,
                    to_page=page_no - 1,
                    links=True,
                    annots=True,
                    widgets=True,
                )
                copied = output[0]
                if (
                    copied.mediabox != page.mediabox
                    or copied.cropbox != page.cropbox
                    or copied.rotation != page.rotation
                    or appearance_signature(copied) != appearance_signature(page)
                ):
                    return dict(status="unavailable", reason="unsupported_structure")
                payload = output.tobytes(garbage=3, deflate=True)
                if len(payload) > 16 * 1024 * 1024:
                    return dict(status="unavailable", reason="resource_limit")
                view = memoryview(payload)
                while view:
                    view = view[os.write(int(sys.argv[3]), view) :]
            return dict(status="ok")
    except MemoryError:
        return dict(status="unavailable", reason="resource_limit")
    except Exception:
        return dict(status="unavailable", reason="extraction_failed")


if __name__ == "__main__":
    sys.stdout.write(json.dumps(main()))
