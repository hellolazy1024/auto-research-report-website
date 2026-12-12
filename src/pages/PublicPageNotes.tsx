import {useCallback,useEffect,useMemo,useState} from "react";
import {createPortal} from "react-dom";
import PublicNotesDrawer from "./PublicNotesDrawer";
import PublicNotesMarks from "./PublicNotesMarks";
import {sourceIdentity,type PublicSelection,type PublicSource} from "./public-content-source";
import type {PageDocument} from "./public-page-dom";
import {pageNoteSegments} from "./public-page-notes-range";

export type PageNotesDocument={source:PublicSource;doc:PageDocument;container:HTMLElement};
export default function PublicPageNotes({document:page,selection,onSelectionHandled}:{document:PageNotesDocument;selection:PublicSelection|null;onSelectionHandled:()=>void}){
  const [requested,setRequested]=useState<string[]|null>(null);
  const [native,setNative]=useState(()=>Boolean(page.container.querySelector('[data-report-pointer]')));
  const blocks=useMemo(()=>new Map(page.doc.blocks.map((b,i)=>[`/blocks/${i}`,b.text])),[page.doc]);
  const resolve=useCallback((selection:PublicSelection)=>pageNoteSegments(page.container,page.doc,selection),[page]);
  useEffect(()=>{
    const root=page.container;
    root.classList.add('public-page-notes-root');
    const detect=()=>setNative(Boolean(root.querySelector('[data-report-pointer]')));
    detect(); const observer=new MutationObserver(detect);observer.observe(root,{childList:true,subtree:true});
    return ()=>{observer.disconnect();root.classList.remove('public-page-notes-root');};
  },[page.container]);
  if(native)return null;
  const host=page.container.matches('dialog,[role=dialog]') ? page.container : document.body;
  return <>{createPortal(<PublicNotesMarks source={page.source} blocks={blocks} container={page.container} resolveSegments={resolve} onOpenNotes={setRequested}/>,page.container)}
    {createPortal(<PublicNotesDrawer key={sourceIdentity(page.source)} source={page.source} selection={selection} onSelectionHandled={onSelectionHandled} requestedNotes={requested} onRequestedNotesHandled={()=>setRequested(null)}/>,host)}</>;
}
