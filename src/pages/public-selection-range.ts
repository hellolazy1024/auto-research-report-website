import { domBoundary, paragraphRange, paragraphText } from "./public-selection-dom";
import { selectionKeys, type PublicProjection, type PublicSelection } from "./public-content-source";
export function blockTextNodes(block: HTMLElement): Text[] {
  const nodes: Text[]=[]; const walker=block.ownerDocument.createTreeWalker(block,NodeFilter.SHOW_TEXT);
  for(let node=walker.nextNode() as Text | null;node;node=walker.nextNode() as Text | null) {
    if (!node.parentElement?.closest('[data-selection-ignore="true"]')) nodes.push(node);
  }
  return nodes;
}
export function blockTextRange(block: HTMLElement, start: number, end: number): Range | null {
  if (start >= end) return null;
  const a = domBoundary(block, start), b = domBoundary(block, end);
  if (!a || !b) return null;
  const range = block.ownerDocument.createRange(); range.setStart(...a); range.setEnd(...b); return range;
}
export function findPublicSelectionSegments(container: HTMLElement, selected: PublicSelection, blocks?: PublicProjection) {
  const nodes = paragraphRange(container, selected.blockPointer, selected.endBlockPointer ?? selected.blockPointer);
  if (!nodes.length) return [];
  if (blocks) {
    const keys = selectionKeys(blocks, selected.blockPointer, selected.endBlockPointer);
    if (keys.length !== nodes.length || nodes.some((node,i) => node.dataset.reportPointer !== keys[i] || paragraphText(node) !== blocks.get(keys[i]))) return [];
  }
  const segments = nodes.map((block,i) => ({block, start: i === 0 ? selected.start : 0, end: i === nodes.length-1 ? selected.end : Array.from(paragraphText(block)).length}));
  if (segments.map(({block,start,end}) => Array.from(paragraphText(block)).slice(start,end).join("")).join("\n") !== selected.highlightText) return [];
  return segments;
}
export function findPublicSelectionRange(container: HTMLElement, selected: PublicSelection, blocks?: PublicProjection) {
  const segments = findPublicSelectionSegments(container, selected, blocks);
  if (!segments.length) return null;
  const first=segments[0], last=segments[segments.length-1];
  const a=domBoundary(first.block,first.start), b=domBoundary(last.block,last.end);
  if (!a || !b) return null;
  const range=container.ownerDocument.createRange(); range.setStart(...a); range.setEnd(...b);
  return {range,block:first.block};
}
/** Never mutate React's DOM with mark wrappers. Use a browser Range for replay. */
export function revealPublicSelection(container: HTMLElement, selected: PublicSelection, blocks?: PublicProjection): boolean {
  const nodes = paragraphRange(container, selected.blockPointer, selected.endBlockPointer ?? selected.blockPointer);
  if (!nodes.length) return false;
  if (blocks) {
    const keys = selectionKeys(blocks, selected.blockPointer, selected.endBlockPointer);
    if (keys.length !== nodes.length || nodes.some((node,i) => node.dataset.reportPointer !== keys[i] || paragraphText(node) !== blocks.get(keys[i]))) return false;
  }
  const pieces = nodes.map((node, i) => Array.from(paragraphText(node)).slice(i === 0 ? selected.start : 0, i === nodes.length - 1 ? selected.end : undefined).join(""));
  if (pieces.join("\n") !== selected.highlightText) return false;
  const start = domBoundary(nodes[0], selected.start), end = domBoundary(nodes[nodes.length - 1], selected.end);
  if (!start || !end) return false;
  for (const node of nodes) {
    for (let parent: HTMLElement | null = node; parent && parent !== container; parent = parent.parentElement) {
      if (parent instanceof HTMLDetailsElement) parent.open = true;
    }
  }
  const range = container.ownerDocument.createRange();
  range.setStart(...start); range.setEnd(...end);
  nodes[0].scrollIntoView?.({ block: "center" });
  const selection = container.ownerDocument.defaultView?.getSelection();
  selection?.removeAllRanges(); selection?.addRange(range);
  return true;
}

export interface NoteMarkSegment { block: HTMLElement; nodes: Text[]; key: string; start: number; end: number }
/** Build a range against the adapter's verified text nodes, without adding DOM attributes. */
export function textNodesRange(nodes: Text[], start: number, end: number): Range | null {
  const text=nodes.map(n=>n.data).join("");
  if(start<0 || end<=start || end>Array.from(text).length || !nodes.length)return null;
  const boundary=(offset:number):[Text,number]|null=>{
    let units=Array.from(text).slice(0,offset).join("").length;
    for(const node of nodes){if(units<=node.length)return [node,units];units-=node.length;}
    return null;
  };
  const a=boundary(start),b=boundary(end);if(!a||!b)return null;
  const range=nodes[0].ownerDocument.createRange();range.setStart(...a);range.setEnd(...b);return range;
}
