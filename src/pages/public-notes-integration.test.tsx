// @vitest-environment jsdom
import {describe,it,expect,vi} from "vitest";
import {loadPublicNotes} from "./public-notes-load";
import {findPublicSelectionSegments,findPublicSelectionRange} from "./public-selection-range";
import {encodePublicAnchor,resolvePublicSelection,sourceIdentity} from "./public-content-source";
describe("integrated public notes",()=>{
  it("loads later pages so drawer and marker coverage share the same boundary",async()=>{
    const listItems=vi.fn().mockResolvedValueOnce({items:[{externalNoteId:"one"}],hasMore:true,nextCursor:"next"}).mockResolvedValueOnce({items:[{externalNoteId:"two"}],hasMore:false});
    const result=await loadPublicNotes({listItems});
    expect(result.items.map(x=>x.externalNoteId)).toEqual(["one","two"]);
    expect(listItems.mock.calls[1][0].cursor).toBe("next"); expect(result.truncated).toBe(false);
  });
  it("does not issue later pages after cancellation",async()=>{
    const abort=new AbortController();
    const listItems=vi.fn().mockImplementation(async()=>{abort.abort();return {items:[],hasMore:true,nextCursor:"next"};});
    await expect(loadPublicNotes({listItems},abort.signal)).rejects.toHaveProperty("name","AbortError");
    expect(listItems).toHaveBeenCalledTimes(1);
  });
  it("reports bounded or repeated pagination as incomplete",async()=>{
    const listItems=vi.fn().mockResolvedValue({items:[],hasMore:true,nextCursor:"repeat"});
    expect((await loadPublicNotes({listItems})).truncated).toBe(true);expect(listItems).toHaveBeenCalledTimes(2);
  });
  it("splits a code-point selection across paragraphs and rejects changed original text",()=>{
    const source={kind:"topic" as const,id:"example",version:"a".repeat(64)};
    const blocks=new Map([["/abstract","甲😀乙"],["/sections/0/paragraphs/0","下一段"]]);
    const selected=resolvePublicSelection(source,blocks,{dailyReportId:sourceIdentity(source),anchor:encodePublicAnchor("/abstract",1,2,"/sections/0/paragraphs/0")});
    const container=document.createElement("div");container.innerHTML='<p data-report-pointer="/abstract">甲<b>😀</b>乙<i data-selection-ignore="true">按钮</i></p><p data-report-pointer="/sections/0/paragraphs/0">下一段</p>';
    const pieces=findPublicSelectionSegments(container,selected,blocks);
    expect(pieces.map(x=>[x.start,x.end])).toEqual([[1,3],[0,2]]);
    expect(findPublicSelectionRange(container,selected,blocks)?.range.toString()).toContain("😀");
    container.lastElementChild!.textContent="已变化";
    expect(findPublicSelectionSegments(container,selected,blocks)).toEqual([]);
  });
});
