import type { LocalFileSegment } from "./workbench-local-files-types";

export async function originalText(blob: Blob): Promise<string> {
  const buffer = typeof blob.arrayBuffer === "function" ? await blob.arrayBuffer() : await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader(); reader.onload = () => resolve(reader.result as ArrayBuffer); reader.onerror = () => reject(reader.error); reader.readAsArrayBuffer(blob);
  });
  const bytes = new Uint8Array(buffer);
  const encoding = bytes[0] === 255 && bytes[1] === 254 ? "utf-16le" : bytes[0] === 254 && bytes[1] === 255 ? "utf-16be" : "utf-8";
  return new TextDecoder(encoding, { fatal: true }).decode(bytes).replace(/\r\n?/g, "\n");
}
export function textSegmentRanges(text: string, segments: LocalFileSegment[]) {
  const lineStarts = [0];
  for (let i = 0; i < text.length; i++) if (text[i] === "\n") lineStarts.push(i + 1);
  let after = 0;
  return segments.filter(segment => segment.location?.kind === "text" && segment.representation !== "visual_description").map(segment => {
    const location = segment.location!;
    const hint = location.kind === "text" ? lineStarts[(location.lineStart || 1) - 1] ?? after : after;
    const found = text.indexOf(segment.text, Math.max(after, hint));
    const start = found >= 0 ? found : hint, end = found >= 0 ? found + segment.text.length : location.kind === "text" ? lineStarts[location.lineEnd || location.lineStart || 1] ?? text.length : text.length;
    after = Math.max(after, end);
    return { segment, start: [...text.slice(0, start)].length, end: [...text.slice(0, end)].length };
  });
}
