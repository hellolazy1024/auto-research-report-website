// @vitest-environment node
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { getDocument, GlobalWorkerOptions, PDFDataRangeTransport } from "pdfjs-dist";
import type { PDFDocumentLoadingTask, PDFPageProxy } from "pdfjs-dist";
import { rotatedFileBox } from "./WorkbenchLocalPdfPage";

// Use PDF.js's supported Node build, with its native DOMMatrix implementation.
vi.mock("pdfjs-dist", () => vi.importActual<typeof import("pdfjs-dist")>("pdfjs-dist/legacy/build/pdf.mjs"));
function syntheticPdf() {
  const content = "q 0 0 1 rg 40 330 60 60 re f Q\n%" + "-".repeat(180000) + "\n";
  const page = (stream: number) => `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 240 460] /CropBox [20 30 220 430] /UserUnit 2 /Rotate 90 /Resources << >> /Contents ${stream} 0 R >>`;
  const stream = `<< /Length ${content.length} >>\nstream\n${content}endstream`;
  const objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R 5 0 R 7 0 R] /Count 3 >>", page(4), stream, page(6), stream, page(8), stream];
  let text = "%PDF-1.7\n", offsets = [0];
  for (const [index, object] of objects.entries()) { offsets.push(text.length); text += `${index + 1} 0 obj\n${object}\nendobj\n`; }
  const xref = text.length;
  text += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets.slice(1)) text += `${String(offset).padStart(10, "0")} 00000 n \n`;
  text += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return { bytes: new TextEncoder().encode(text), streamMidpoints: [4, 6, 8].map(id => offsets[id] + Math.floor(objects[id - 1].length / 2)) };
}
let task: PDFDocumentLoadingTask, page: PDFPageProxy;
beforeAll(async () => {
  GlobalWorkerOptions.workerSrc = new URL("../../node_modules/pdfjs-dist/legacy/build/pdf.worker.min.mjs", import.meta.url).href;
  task = getDocument({ data: syntheticPdf().bytes, isEvalSupported: false });
  page = await (await task.promise).getPage(2);
});
afterAll(async () => { await task?.destroy(); });

describe.each([0, 90, 180, 270])("actual PDF.js viewport, rotation %i", rotation => {
  it.each([0.5, 1.3, 2.75])("aligns the crop-relative citation at scale %s", scale => {
    expect(page.view).toEqual([20, 30, 220, 430]); expect(page.rotate).toBe(90); expect(page.userUnit).toBe(2);
    const viewport = page.getViewport({ rotation, scale });
    // PDF coordinates have a bottom-left origin and include the CropBox offset.
    const [x0, y0, x1, y1] = viewport.convertToViewportRectangle([40, 330, 100, 390]);
    const actual = rotatedFileBox({ kind: "pdf", page: 2, bbox: [20, 40, 80, 100], pageWidth: 200, pageHeight: 400, rotation });
    expect(actual).not.toBeNull();
    expect(actual!.left).toBeCloseTo(Math.min(x0, x1) / viewport.width * 100, 8);
    expect(actual!.top).toBeCloseTo(Math.min(y0, y1) / viewport.height * 100, 8);
    expect(actual!.width).toBeCloseTo(Math.abs(x1 - x0) / viewport.width * 100, 8);
    expect(actual!.height).toBeCloseTo(Math.abs(y1 - y0) / viewport.height * 100, 8);
  });
});

it("reads the target stream through real PDF.js Range loading without downloading the other pages", async () => {
  const { bytes, streamMidpoints } = syntheticPdf(), requests: [number, number][] = [];
  class SourceRange extends PDFDataRangeTransport {
    requestDataRange(begin: number, end: number) {
      requests.push([begin, end]); queueMicrotask(() => this.onDataRange(begin, bytes.slice(begin, end)));
    }
  }
  const range = new SourceRange(bytes.length, new Uint8Array(), true);
  const loading = getDocument({ range, length: bytes.length, disableAutoFetch: true, disableStream: true, rangeChunkSize: 65536, isEvalSupported: false });
  try {
    const document = await loading.promise; expect(document.numPages).toBe(3);
    const target = await document.getPage(2), operators = await target.getOperatorList();
    expect(operators.fnArray.length).toBeGreaterThan(0);
    const wasRead = (offset: number) => requests.some(([start, end]) => start <= offset && offset < end);
    expect(wasRead(streamMidpoints[1])).toBe(true);
    expect(wasRead(streamMidpoints[0])).toBe(false); expect(wasRead(streamMidpoints[2])).toBe(false);
    const merged: [number, number][] = [];
    for (const [start, end] of [...requests].sort((a, b) => a[0] - b[0])) {
      const previous = merged.at(-1);
      if (previous && start <= previous[1]) previous[1] = Math.max(previous[1], end);
      else merged.push([start, end]);
    }
    const readBytes = merged.reduce((sum, [start, end]) => sum + end - start, 0);
    expect(readBytes).toBeLessThan(bytes.length * 0.85);
    console.info(`PDF fixture: ${bytes.length} bytes; requested ${readBytes} bytes across ${requests.length} ranges; target page 2 only.`);
  } finally { await loading.destroy(); }
});
