import { codePointOffsetToUtf16Offset, utf16OffsetToCodePointOffset } from "./WorkbenchReportSelection";

export function paragraphAt(node: Node): HTMLElement | null {
  const element = node.nodeType === Node.ELEMENT_NODE ? node as Element : node.parentElement;
  return element?.closest('[data-selection-ignore="true"]') ? null : element?.closest<HTMLElement>("[data-report-pointer]") ?? null;
}

export function paragraphRange(container: HTMLElement, first: string, last: string): HTMLElement[] {
  const nodes = Array.from(container.querySelectorAll<HTMLElement>("[data-report-pointer]"));
  const a = nodes.findIndex(node => node.dataset.reportPointer === first);
  const b = nodes.findIndex(node => node.dataset.reportPointer === last);
  return a >= 0 && b >= a ? nodes.slice(a, b + 1) : [];
}

function includedText(root: DocumentFragment) {
  root.querySelectorAll('[data-selection-ignore="true"]').forEach(node => node.remove());
  return root.textContent ?? "";
}

export function paragraphText(block: HTMLElement): string {
  const range = block.ownerDocument.createRange();
  range.selectNodeContents(block);
  return includedText(range.cloneContents());
}

export function paragraphOffset(block: HTMLElement, node: Node, offset: number, text: string): number {
  const prefix = block.ownerDocument.createRange();
  prefix.selectNodeContents(block);
  prefix.setEnd(node, offset);
  return utf16OffsetToCodePointOffset(text, includedText(prefix.cloneContents()).length);
}

export function domBoundary(block: HTMLElement, offset: number): [Node, number] | null {
  const walker = block.ownerDocument.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  let units = codePointOffsetToUtf16Offset(paragraphText(block), offset);
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    if (node.parentElement?.closest('[data-selection-ignore="true"]')) continue;
    if (units <= node.length) return [node, units];
    units -= node.length;
  }
  return units === 0 ? [block, 0] : null;
}
