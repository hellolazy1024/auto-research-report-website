// @vitest-environment jsdom
import {expect,it} from "vitest";
import {pageNoteSegments} from "./public-page-notes-range";
import {encodePublicAnchor,resolvePublicSelection,sourceIdentity} from "./public-content-source";
const source={kind:"page" as const,id:"topics-example",version:"a".repeat(64)};
it("maps verified technical-topic nodes across paragraphs without injecting report pointers",()=>{
 const root=document.createElement("main");root.innerHTML='<h1>主题</h1><p>甲<b>😀</b>乙</p><p>下一段</p>';
 const doc={page:source.id,route:"/topics/example",title:"主题",blocks:[{text:"主题",context:"主题"},{text:"甲😀乙",context:"主题"},{text:"下一段",context:"主题"}]};
 const blocks=new Map(doc.blocks.map((b,i)=>[`/blocks/${i}`,b.text]));
 const selected=resolvePublicSelection(source,blocks,{dailyReportId:sourceIdentity(source),anchor:encodePublicAnchor("/blocks/1",1,2,"/blocks/2")});
 expect(pageNoteSegments(root,doc,selected).map(p=>[p.key,p.start,p.end])).toEqual([["/blocks/1",1,3],["/blocks/2",0,2]]);
 expect(root.querySelector('[data-report-pointer]')).toBeNull();
 root.lastElementChild!.textContent="原文已改变";expect(pageNoteSegments(root,doc,selected)).toEqual([]);
});
it("refuses ambiguous repeats when the live page no longer matches the full published order",()=>{
 const root=document.createElement("main");root.innerHTML='<h1>主题</h1><p>重复</p><p>重复</p>';
 const doc={page:source.id,route:"/topics/example",title:"主题",blocks:[{text:"主题",context:"主题"},{text:"重复",context:"主题"}]};
 const selected=resolvePublicSelection(source,new Map(doc.blocks.map((b,i)=>[`/blocks/${i}`,b.text])),{dailyReportId:sourceIdentity(source),anchor:encodePublicAnchor("/blocks/1",0,2)});
 expect(pageNoteSegments(root,doc,selected)).toEqual([]);
});
