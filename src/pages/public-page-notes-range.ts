import {pageBlocks, matchPageRange, type PageDocument} from "./public-page-dom";
import type {PublicSelection} from "./public-content-source";
import type {NoteMarkSegment} from "./public-selection-range";
/** Replay only uniquely matched, unchanged frozen text. Never guess a repeated paragraph. */
export function pageNoteSegments(container: HTMLElement,doc: PageDocument,selected: PublicSelection): NoteMarkSegment[] {
  const from=Number(selected.blockPointer.match(/^\/blocks\/(\d+)$/)?.[1]);
  const to=Number((selected.endBlockPointer ?? selected.blockPointer).match(/^\/blocks\/(\d+)$/)?.[1]);
  if(!Number.isInteger(from)||!Number.isInteger(to)||from<0||to<from||to>=doc.blocks.length)return [];
  const rendered=pageBlocks(container),length=to-from+1;
  for(let i=0;i+length<=rendered.length;i++){
    if(matchPageRange(rendered,i,i+length-1,doc.blocks)!==from)continue;
    const rows=rendered.slice(i,i+length);
    if(rows.some(row=>row.graphic || !(row.element instanceof HTMLElement)))return [];
    const parts=rows.map((row,j)=>({block:row.element as HTMLElement,nodes:row.nodes,key:`/blocks/${from+j}`,start:j===0?selected.start:0,end:j===length-1?selected.end:Array.from(row.text).length}));
    const quote=parts.map(p=>Array.from(p.nodes.map(n=>n.data).join("")).slice(p.start,p.end).join("")).join("\n");
    return quote===selected.highlightText ? parts : [];
  }
  return [];
}
