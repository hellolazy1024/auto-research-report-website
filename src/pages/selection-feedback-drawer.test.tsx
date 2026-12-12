// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, act, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { SelectionFeedback } from "./SelectionFeedback";
import * as sessionModule from "./WorkbenchSession";
import { WorkbenchApi } from "./workbench-api";
import { resolvePublicSelection } from "./public-content-source";
import golden from "../../docs/contracts/public-content-selection/golden.json";
import { projectTopic, sourceIdentity, encodePublicAnchor, type PublicSource } from "./public-content-source";
import type { ResearchReport } from "./topic-report";
const topic = golden.topic as ResearchReport;
const source: PublicSource = {kind:"topic",id:"sample",version:topic.version};
const selection = resolvePublicSelection(source, projectTopic(topic), {dailyReportId:sourceIdentity(source),anchor:encodePublicAnchor("/abstract",0,2)});
function session(readOnly = false) {
  const api = new WorkbenchApi();
  const value = {api,session:{member:{user_id:"drawer-reader",role:"admin",read_only:readOnly,authz_version:1}}} as sessionModule.WorkbenchSessionState;
  const spy = vi.spyOn(sessionModule,"useWorkbenchSession").mockReturnValue(value);
  return {api,value,spy};
}
afterEach(() => { cleanup(); sessionStorage.clear(); vi.restoreAllMocks(); });
it("closes on outside click and Escape, preserving the draft and supporting keyboard resize", async () => {
  session(); render(<MemoryRouter><SelectionFeedback selection={selection} preview={false}/></MemoryRouter>);
  fireEvent.click(screen.getByRole("button",{name:"反馈意见"}));
  fireEvent.change(await screen.findByLabelText("补充说明"),{target:{value:"保留草稿"}});
  const resize=screen.getByRole("separator",{name:"调整反馈面板宽度"});
  fireEvent.keyDown(resize,{key:"ArrowLeft"}); expect(resize.getAttribute("aria-valuenow")).toBe("412");
  fireEvent.pointerDown(document.body); expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"继续编辑反馈"}));
  expect((screen.getByLabelText("补充说明") as HTMLTextAreaElement).value).toBe("保留草稿");
  fireEvent.keyDown(screen.getByLabelText("补充说明"),{key:"Escape"}); expect(screen.queryByRole("dialog")).toBeNull();
});
it("submits the pinned original text through the existing feedback API",async () => {
  const {api}=session(); const save=vi.spyOn(api,"feedback").mockResolvedValue({id:"12345678-1234-1234-1234-123456789abc",revision:1});
  render(<MemoryRouter><SelectionFeedback selection={selection} preview={false}/></MemoryRouter>);
  fireEvent.click(screen.getByRole("button",{name:"反馈意见"}));
  fireEvent.change(await screen.findByLabelText("补充说明"),{target:{value:"讲解清楚"}});
  fireEvent.click(screen.getByRole("button",{name:"提交反馈"}));
  await screen.findByText("已收到反馈。");
  expect(save).toHaveBeenCalledWith("items","POST",{target:selection.target,highlightText:selection.highlightText,rating:"helpful",reason:null,note:"讲解清楚"},expect.any(String));
});
it("clears private drafts on session invalidation and changed permissions",async () => {
  const {value,spy}=session(); let clear: (()=>void)|undefined;
  value.onClearMemory=fn=>{clear=fn;return ()=>{};};
  const view=render(<MemoryRouter><SelectionFeedback selection={selection} preview={false}/></MemoryRouter>);
  fireEvent.click(screen.getByRole("button",{name:"反馈意见"}));
  fireEvent.change(await screen.findByLabelText("补充说明"),{target:{value:"私密草稿"}});
  act(()=>clear?.()); expect(screen.queryByRole("dialog")).toBeNull(); expect(screen.queryByText("私密草稿")).toBeNull();
  spy.mockReturnValue({...value,session:{...value.session!,member:{...value.session!.member,read_only:true,authz_version:2}}});
  view.rerender(<MemoryRouter><SelectionFeedback selection={selection} preview={false}/></MemoryRouter>);
  fireEvent.click(screen.getByRole("button",{name:"反馈意见"}));
  expect(screen.getByText("当前账号仅可查看。")).toBeTruthy(); expect(screen.queryByRole("button",{name:"提交反馈"})).toBeNull();
});
it("keeps preview read-only and mounts within an open native dialog",async () => {
  session(); const host=document.createElement("dialog");host.setAttribute("open","");document.body.append(host);
  const view=render(<MemoryRouter><SelectionFeedback selection={selection} preview/></MemoryRouter>,{container:host});
  fireEvent.click(screen.getByRole("button",{name:"反馈意见"}));
  await waitFor(()=>expect(host.querySelector(".selection-feedback-drawer")).not.toBeNull());
  expect(screen.getByText("公开预览仅展示选文。真实提交请进入工作台。")).toBeTruthy();
  expect(screen.queryByRole("button",{name:"提交反馈"})).toBeNull(); view.unmount();host.remove();
});

it("keeps the feedback tab reachable without a selection and reads only this source", async () => {
  const {api}=session();const read=vi.spyOn(api,"feedback").mockResolvedValue({items:[],total:0,countsByState:{active:0,withdrawn:0}});
  render(<MemoryRouter><SelectionFeedback selection={null} sourceId={sourceIdentity(source)} preview={false}/></MemoryRouter>);
  const tab=screen.getByRole("button",{name:"打开反馈面板"});
  expect(read).not.toHaveBeenCalled();fireEvent.click(tab);
  expect(await screen.findByText(/当前没有反馈/)).toBeTruthy();
  const args=read.mock.calls[0];expect(args[0]).toBe("items");expect(args[4]?.get("source")).toBe(sourceIdentity(source));
  fireEvent.click(screen.getByRole("button",{name:"关闭反馈面板"}));expect(tab.isConnected).toBe(true);
});
it("shows existing personal feedback and does not mislabel errors as empty", async () => {
  const {api}=session();const read=vi.spyOn(api,"feedback").mockRejectedValueOnce(new Error("暂时无法连接"));
  render(<MemoryRouter><SelectionFeedback selection={null} sourceId={sourceIdentity(source)} preview={false}/></MemoryRouter>);
  fireEvent.click(screen.getByRole("button",{name:"打开反馈面板"}));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent",expect.stringContaining("暂时无法连接"));
  expect(screen.queryByText(/当前没有反馈/)).toBeNull();
  read.mockResolvedValueOnce({items:[{id:"saved",rating:"problem",reason:"factual_error",state:"active",assessment:"pending",updated:"2026-12-08"}],total:1});
  fireEvent.click(screen.getByRole("button",{name:"重新加载反馈"}));
  expect(await screen.findByRole("link",{name:"存在问题 · 事实错误"})).toHaveProperty("href",expect.stringContaining("/feedback?id=saved"));
  expect(screen.queryByText(/当前没有反馈/)).toBeNull();
});
it("uses one feedback side tab when an external image editor takes over",async () => {
  session();
  function View({external}:{external:boolean}) {return <MemoryRouter>
    <SelectionFeedback selection={null} sourceId={sourceIdentity(source)} preview={false}/>
    {external && <SelectionFeedback selection={selection} persistent={false} preview={false}/>}</MemoryRouter>;}
  const view=render(<View external/>);
  expect(document.querySelectorAll('.selection-feedback-tab')).toHaveLength(1);
  fireEvent.click(screen.getByRole("button",{name:"反馈意见"}));await screen.findByLabelText("补充说明");
  expect(document.querySelectorAll('.selection-feedback-tab')).toHaveLength(1);
  view.rerender(<View external={false}/>);
  expect(screen.getByRole("button",{name:"打开反馈面板"})).toBeTruthy();
});
