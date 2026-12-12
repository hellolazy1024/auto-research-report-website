// @vitest-environment jsdom
import { Blob as NodeBlob } from "node:buffer";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ResearchQuery from "./ResearchQuery";
import SiteLayout from "../shell/SiteLayout";
import { WorkbenchSessionProvider } from "./WorkbenchSession";
const created="2026-11-28T00:00:00Z",until=new Date(Date.parse(created)+30*86400000).toISOString();
const json=(value:unknown,status=200)=>new Response(JSON.stringify(value),{status,headers:{"content-type":"application/json"}});
const member={user_id:"a",github_id:11,github_login:"controlled-a",is_admin:true,status:"active",daily_generation_limit:50,active_job_limit:3};
const other={...member,user_id:"b",github_id:22,github_login:"controlled-b",is_admin:false,status:"disabled"};
const study={id:"s1",name:"原研究甲",description:"",createdAt:created,updatedAt:created,expiresAt:"2027-05-28T00:00:00Z",reportCount:1,activeJobCount:0};
const quality={reviewStatus:"needs_revision",synthesisStatus:"insufficient_evidence",issues:["真实目录质量原因"],issuesTruncated:false};
const job={id:"r1",reportId:"r1",studyId:"s1",number:7,query:"本人的在线报告",days:30,status:"complete",createdAt:created,finishedAt:created,userReadableUntil:until,quality,report:{html:"/api/research/studies/s1/jobs/r1/report.html",json:"/api/research/studies/s1/jobs/r1/report.json",pdf:"/api/research/studies/s1/jobs/r1/report.pdf"}};
const archive={reportId:"cold-1",studyId:"naturally-removed-parent",studyName:"已自然清理的原研究",number:12,finishedAt:"2026-09-01T00:00:00Z",userReadableUntil:"2026-10-01T00:00:00Z",archivedAt:null,deleteState:"none"};
const makeReport=(id:string,expired=false)=>({id,reportId:id,jobId:id,userId:expired?"b":"a",githubLogin:expired?"controlled-b":"controlled-a",studyId:expired?"old-study":"s1",studyName:expired?"原归档研究":"原研究甲",number:expired?12:7,query:expired?"他人的冷档提问":"管理员查看的在线问题",days:30,finishedAt:expired?archive.finishedAt:created,userReadableUntil:expired?archive.userReadableUntil:until,reportArchived:expired,contentState:"ready",reportVersion:"fixed-v1",quality,formats:Object.fromEntries(["html","pdf","json"].map(format=>[format,`/api/admin/research/reports/${id}/report.${format}`]))});
const records=["queued","running","failed","complete"].map((status,index)=>({id:`j-${status}`,userId:"b",githubLogin:"controlled-b",studyId:"s-old",studyName:"他人的研究",number:index+1,query:status==="failed"?"失败时的提问":`真实${status}提问`,days:30,status,stage:"reviewing",stageHistory:["searching","reviewing"],createdAt:created,finishedAt:status==="failed"||status==="complete"?created:null,errorCode:status==="failed"?"interrupted":null,reportId:status==="complete"?"r1":null}));
let fetcher:ReturnType<typeof vi.fn>,isAdmin:boolean,purgeComplete:boolean,loseDelete:boolean,nextArchive:string|null,nextRecords:string|null;
let hook:((path:string,options:RequestInit)=>Promise<Response>|undefined)|undefined;
let deleted:Map<string,"pending"|"complete">;
function show(path="/research/admin") { return render(<MemoryRouter initialEntries={[path]}><WorkbenchSessionProvider><SiteLayout days={[]}><ResearchQuery/></SiteLayout></WorkbenchSessionProvider></MemoryRouter>); }
async function administration(){show();await screen.findByRole("table",{name:"成员与额度"});fireEvent.click(screen.getByRole("button",{name:"研究记录与存档"}));await screen.findByRole("table",{name:"全部生成记录"});}
beforeEach(()=>{
  vi.stubGlobal("Blob", NodeBlob);
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-11-29T00:00:00Z"));
  vi.stubEnv("VITE_WORKBENCH_MODE","enabled");vi.spyOn(window,"scrollTo").mockImplementation(()=>{});
  vi.stubGlobal("ResizeObserver",class{observe(){}unobserve(){}disconnect(){}});
  Object.defineProperty(URL,"createObjectURL",{configurable:true,value:vi.fn(()=>"blob:controlled")});Object.defineProperty(URL,"revokeObjectURL",{configurable:true,value:vi.fn()});vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
  isAdmin=true;purgeComplete=false;loseDelete=false;nextArchive=null;nextRecords=null;hook=undefined;deleted=new Map();
  fetcher=vi.fn(async(input:string,options:RequestInit={})=>{
    const path=String(input),url=new URL(path,"http://localhost"),method=options.method||"GET";const special=hook?.(path,options);if(special)return special;
    if(path==="/api/session")return json({authenticated:true,member:{...member,is_admin:isAdmin},csrf_token:"controlled-csrf",expires_at:"2099-01-01T00:00:00Z"});
    const conversation = { ...study, id: "legacy-s1", projectId: study.id, storageStudyId: study.id, requestCount: 1, legacy: true, latestJob: job };
    if(path.startsWith("/api/research/conversations?"))return json({conversations:[conversation],offset:0,limit:20,total:1});
    if(path==="/api/research/conversations/legacy-s1")return json(conversation);
    if(path.startsWith("/api/research/conversations/legacy-s1/jobs?"))return json({jobs:[job],offset:0,limit:20,total:1});
    if(path==="/api/research/conversations/legacy-s1/jobs/r1")return json(job);
    if(path.startsWith("/api/research/studies?"))return json({studies:[study],offset:0,limit:20,total:1});
    if(path==="/api/research/studies/s1")return json(study);
    if(path.startsWith("/api/research/studies/s1/jobs?"))return json({jobs:[job],offset:0,limit:20,total:1});
    if(path==="/api/research/studies/s1/jobs/r1")return json(job);
    if(path==="/api/research/usage")return json({accepted:1,charged:1,refunded:0,succeeded:1,failed:0,active:0,dailyGenerationLimit:50,activeJobLimit:3});
    if(url.pathname==="/api/admin/members")return json(url.searchParams.get("offset")==="1"?{members:[other],next_offset:null}:{members:[{...member,is_admin:isAdmin}],next_offset:1});
    if(url.pathname==="/api/admin/research/records")return json({jobs:records.filter(row=>(!url.searchParams.get("status")||row.status===url.searchParams.get("status"))),next_cursor:nextRecords});
    const recordMatch=/^\/api\/admin\/research\/records\/([^/]+)$/.exec(url.pathname);if(recordMatch)return json(records.find(row=>row.id===recordMatch[1]));
    if(url.pathname==="/api/admin/research/reports")return json({reports:[makeReport("r1"),makeReport("cold-1",true)],next_cursor:null});
    const adminReportMatch=/^\/api\/admin\/research\/reports\/([^/]+)$/.exec(url.pathname);if(adminReportMatch)return json(makeReport(adminReportMatch[1],adminReportMatch[1]==="cold-1"));
    if(path.endsWith("/report.html"))return new Response("<h1>真实受控报告格式</h1>",{headers:{"content-type":"text/html"}});
    if(path.endsWith("/report.json"))return json({private:"full JSON should require explicit download"});
    if(url.pathname==="/api/research/archives")return json({reports:deleted.get("cold-1")==="complete"?[]:[{...archive,deleteState:deleted.get("cold-1")||"none",query:"must not show private archive question",quality,formats:{html:"private"}}],next_cursor:nextArchive});
    if(url.pathname.startsWith("/api/research/archives/")&&method==="DELETE"){
      const id=url.pathname.split("/").at(-1)!;deleted.set(id,purgeComplete?"complete":"pending");if(loseDelete){loseDelete=false;throw new TypeError("controlled receipt lost");}
      return json({reportId:id,deleteState:deleted.get(id),operationId:`purge-${id}`},purgeComplete?200:202);
    }
    throw new Error(`Unexpected controlled request ${method} ${path}`);
  });vi.stubGlobal("fetch",fetcher);
});
afterEach(()=>{cleanup();vi.unstubAllGlobals();vi.unstubAllEnvs();vi.restoreAllMocks();vi.useRealTimers();});
describe("owner archive lifecycle views",()=>{
  it("uses directory quality, opens only HTML, and downloads full JSON only on request",async()=>{
    isAdmin=false;show("/research?study=s1&job=r1");await screen.findByTitle("当前报告预览");expect(screen.getByText("真实目录质量原因")).toBeTruthy();expect(fetcher.mock.calls.filter(([path])=>path.endsWith("report.json"))).toHaveLength(0);
    fireEvent.click(within(screen.getByRole("complementary",{name:"报告阅读"})).getByRole("button",{name:"下载 JSON"}));await waitFor(()=>expect(fetcher.mock.calls.filter(([path])=>path.endsWith("report.json"))).toHaveLength(1));
  });
  it("does not label an online item from the shared deletion directory as an archive", async () => {
    hook = path => new URL(path, "http://localhost").pathname === "/api/research/archives" ? Promise.resolve(json({ reports: [archive, { ...archive, reportId: "online", studyName: "在线报告不冒称归档", userReadableUntil: "2099-01-01T00:00:00Z" }], next_cursor: null })) : undefined;
    isAdmin = false; show("/research/archives"); await screen.findByTestId("archive-cold-1");
    expect(screen.queryByTestId("archive-online")).toBeNull();
  });
  it("deletes an archive after parent cleanup, reflects pending purge, and confirms completion explicitly",async()=>{
    isAdmin=false;show("/research/archives");await screen.findByRole("table",{name:"本人归档报告删除目录"});expect(document.body.textContent).not.toContain("must not show private archive question");expect(document.body.textContent).not.toContain("真实目录质量原因");
    fireEvent.click(screen.getByRole("button",{name:/删除归档报告 #12/}));const dialog=screen.getByRole("dialog",{name:"删除归档报告"});expect(within(dialog).getByText(/确认后管理员也不能再读取/)).toBeTruthy();fireEvent.click(within(dialog).getByRole("button",{name:"确认"}));
    await screen.findByRole("button",{name:"检查清理状态"});expect(deleted.get("cold-1")).toBe("pending");expect(screen.queryByText("删除及文件清理已完成。")).toBeNull();
    purgeComplete=true;fireEvent.click(screen.getByRole("button",{name:"检查清理状态"}));await screen.findByText("删除及文件清理已完成。");expect(screen.queryByTestId("archive-cold-1")).toBeNull();
    expect(fetcher.mock.calls.filter(([,o])=>o.method==="DELETE").map(([path])=>path)).toEqual(["/api/research/archives/cold-1","/api/research/archives/cold-1"]);
    expect(fetcher.mock.calls.some(([path])=>path.includes("naturally-removed-parent"))).toBe(false);
  });
  it("does not retry an uncertain delete automatically or lose its original target",async()=>{
    loseDelete=true;isAdmin=false;show("/research/archives");await screen.findByRole("table",{name:"本人归档报告删除目录"});fireEvent.click(screen.getByRole("button",{name:/删除归档报告/}));fireEvent.click(within(screen.getByRole("dialog")).getByRole("button",{name:"确认"}));
    await screen.findByRole("button",{name:"检查删除结果"});expect(fetcher.mock.calls.filter(([,o])=>o.method==="DELETE")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button",{name:"检查删除结果"}));await screen.findByRole("button",{name:"检查清理状态"});expect(fetcher.mock.calls.filter(([,o])=>o.method==="DELETE").map(([path])=>path)).toEqual(["/api/research/archives/cold-1","/api/research/archives/cold-1"]);
  });
  it("checks an uncertain online deletion against the original report and blocks stale history", async () => {
    isAdmin = false; let lost = true;
    hook = (path, options) => {
      if (path !== "/api/research/archives/r1" || options.method !== "DELETE") return undefined;
      return (async () => {
        if (lost) { lost = false; throw new TypeError("controlled receipt lost"); }
        return json({ reportId: "r1", deleteState: "pending", operationId: "purge-r1" }, 202);
      })();
    };
    show("/research?study=s1"); await screen.findByTestId("job-r1");
    fireEvent.click(screen.getByLabelText("生成记录 #7 更多操作"));
    fireEvent.click(within(screen.getByTestId("job-r1")).getByRole("button", { name: "删除这份报告" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认" }));
    await screen.findByRole("button", { name: "检查删除结果" });
    expect(fetcher.mock.calls.filter(([, options]) => options.method === "DELETE")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "检查删除结果" }));
    await screen.findByRole("button", { name: "检查清理状态" });
    await waitFor(() => expect(screen.queryByTestId("job-r1")).toBeNull());
    expect(fetcher.mock.calls.filter(([, options]) => options.method === "DELETE").map(([path]) => path)).toEqual(["/api/research/archives/r1", "/api/research/archives/r1"]);
  });
  it("returns from archives to the selected study without losing its draft",async()=>{
    isAdmin=false;show("/research?study=s1");const draft=await screen.findByPlaceholderText("请输入你想生成的报告内容");fireEvent.change(draft,{target:{value:"保留未提交草稿"}});fireEvent.click(screen.getByRole("button",{name:"已归档报告"}));await screen.findByRole("table",{name:"本人归档报告删除目录"});fireEvent.click(screen.getByRole("link",{name:"返回我的研究"}));await screen.findByDisplayValue("保留未提交草稿");
  });
});
describe("explicit read-only admin records and reports",()=>{
  it("opens a record and its report together from one action and preserves its question, metadata, stages and filters", async () => {
    await administration(); fireEvent.change(screen.getByLabelText("研究编号", { exact: true }), { target: { value: "s-old" } });
    const row = within(screen.getByTestId("admin-generation-j-complete")); expect(row.getAllByRole("button")).toHaveLength(1);
    expect(row.queryByRole("button", { name: "查看报告" })).toBeNull(); expect(fetcher.mock.calls.some(([path]) => path.includes("/report."))).toBe(false);
    fireEvent.click(row.getByRole("button", { name: "查看详情" }));
    const question = await screen.findByRole("region", { name: "提问内容" }); expect(within(question).getByText("真实complete提问")).toBeTruthy();
    const stages = screen.getByText("执行阶段记录").closest("details")!; fireEvent.click(within(stages).getByText("执行阶段记录"));
    await screen.findByTitle("当前报告预览");
    expect(screen.getByRole("region", { name: "提问内容" })).toBe(question); expect(stages.open).toBe(true);
    expect(screen.getByText("@controlled-b")).toBeTruthy(); expect(screen.getByText("他人的研究")).toBeTruthy();
    expect((screen.getByLabelText("研究编号", { exact: true }) as HTMLInputElement).value).toBe("s-old");
    const expanded = screen.getByRole("region", { name: "本条记录的报告" });
    expect(question.compareDocumentPosition(expanded) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/admin/research/reports/r1/report.html")).toHaveLength(1);
    expect(fetcher.mock.calls.some(([path]) => path.endsWith("report.json"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "收起报告" }));
    expect(screen.queryByTitle("当前报告预览")).toBeNull(); expect(screen.getByRole("region", { name: "提问内容" })).toBe(question); expect(screen.getByRole("button", { name: "查看报告" }).getAttribute("aria-expanded")).toBe("false");
  });
  it("retries an inline report read without replacing or reloading the record", async () => {
    let attempts = 0; hook = path => path === "/api/admin/research/reports/r1" && attempts++ === 0 ? Promise.reject(new TypeError("controlled report metadata unavailable")) : undefined;
    await administration(); fireEvent.click(within(screen.getByTestId("admin-generation-j-complete")).getByRole("button", { name: "查看详情" }));
    const question = await screen.findByRole("region", { name: "提问内容" });
    await screen.findByRole("button", { name: "重新读取报告信息" }); expect(screen.getByRole("region", { name: "提问内容" })).toBe(question);
    fireEvent.click(screen.getByRole("button", { name: "重新读取报告信息" })); await screen.findByTitle("当前报告预览");
    expect(screen.getByRole("region", { name: "提问内容" })).toBe(question);
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/admin/research/records/j-complete")).toHaveLength(1);
  });
  it("discards a collapsed report's late content and clears an expanded report when admin access is lost", async () => {
    let resolve!: (response: Response) => void; hook = path => path === "/api/admin/research/reports/r1/report.html" ? new Promise(done => resolve = done) : undefined;
    await administration(); fireEvent.click(within(screen.getByTestId("admin-generation-j-complete")).getByRole("button", { name: "查看详情" }));
    await screen.findByRole("region", { name: "提问内容" });
    await waitFor(() => expect(resolve).toBeTypeOf("function")); fireEvent.click(screen.getByRole("button", { name: "收起报告" }));
    await act(async () => { resolve(new Response("<h1>late controlled report</h1>", { headers: { "content-type": "text/html" } })); });
    expect(screen.queryByTitle("当前报告预览")).toBeNull(); expect(screen.getByRole("region", { name: "提问内容" })).toBeTruthy();
    hook = undefined; fireEvent.click(screen.getByRole("button", { name: "查看报告" })); await screen.findByTitle("当前报告预览");
    isAdmin = false; fireEvent(window, new Event("focus")); await screen.findByText(/当前账号没有管理权限/);
    expect(screen.queryByTitle("当前报告预览")).toBeNull(); expect(screen.queryByText("真实complete提问")).toBeNull();
  });
  it("shows retained failed questions with no invented report and reads their real detail",async()=>{
    await administration();const row=within(screen.getByTestId("admin-generation-j-failed"));expect(row.getByText("失败时的提问")).toBeTruthy();expect(row.queryByRole("button",{name:"查看报告"})).toBeNull();fireEvent.click(row.getByRole("button",{name:"查看详情"}));
    await screen.findByText(/服务重启中断了生成/);expect(fetcher.mock.calls.some(([path])=>path.includes("/report."))).toBe(false);expect(within(screen.getByRole("region",{name:"研究记录与存档"})).queryByRole("button",{name:/删除|重试（/})).toBeNull();
  });
  it("reads another disabled member's cold report through only the admin namespace",async()=>{
    await administration();fireEvent.click(screen.getByRole("button",{name:"报告存档"}));await screen.findByRole("table",{name:"报告存档"});fireEvent.click(within(screen.getByTestId("admin-report-cold-1")).getByRole("button",{name:"查看报告"}));await screen.findByTitle("当前报告预览");
    expect(screen.getByText("他人的冷档提问")).toBeTruthy();expect(fetcher.mock.calls.some(([path])=>path==="/api/admin/research/reports/cold-1/report.html")).toBe(true);expect(fetcher.mock.calls.some(([path])=>path.endsWith("report.json"))).toBe(false);expect(fetcher.mock.calls.some(([path])=>path.includes("/api/research/studies/old-study"))).toBe(false);
  });
  it("loads further member choices and submits stable identity and Beijing time filters",async()=>{
    await administration();fireEvent.click(screen.getByRole("button",{name:"加载更多成员选项"}));await screen.findByRole("option",{name:"@controlled-b（已停用）"});fireEvent.change(screen.getByLabelText("成员",{exact:true}),{target:{value:"b"}});fireEvent.change(screen.getByLabelText("生成状态",{exact:true}),{target:{value:"failed"}});
    fireEvent.change(screen.getByLabelText("提交起始日",{exact:true}),{target:{value:"2026-11-28"}});fireEvent.change(screen.getByLabelText("提交截止日",{exact:false}),{target:{value:"2026-11-28"}});fireEvent.click(screen.getByRole("button",{name:"筛选"}));
    await waitFor(()=>expect(fetcher.mock.calls.some(([path])=>{const url=new URL(path,"http://localhost");return url.pathname==="/api/admin/research/records"&&url.searchParams.get("user_id")==="b"&&url.searchParams.get("status")==="failed"&&url.searchParams.get("from")==="2026-11-27T16:00:00.000Z"&&url.searchParams.get("until")==="2026-11-28T16:00:00.000Z";})).toBe(true));
  });
  it("discards a late previous cursor page after changing views",async()=>{
    nextRecords="records-cursor";await administration();let resolve!:(value:Response)=>void;hook=path=>path.includes("cursor=records-cursor")?new Promise(done=>resolve=done):undefined;
    fireEvent.click(screen.getByRole("button",{name:"加载更多"}));await waitFor(()=>expect(resolve).toBeTypeOf("function"));fireEvent.click(screen.getByRole("button",{name:"报告存档"}));await screen.findByRole("table",{name:"报告存档"});
    await act(async()=>{resolve(json({jobs:[{...records[0],id:"late",query:"迟到记录不得显示"}],next_cursor:null}));});expect(screen.queryByText("迟到记录不得显示")).toBeNull();
  });
  it("clears read-only private report content after the current admin role is lost",async()=>{
    await administration();fireEvent.click(screen.getByRole("button",{name:"报告存档"}));await screen.findByRole("table",{name:"报告存档"});fireEvent.click(within(screen.getByTestId("admin-report-cold-1")).getByRole("button",{name:"查看报告"}));await screen.findByTitle("当前报告预览");isAdmin=false;fireEvent(window,new Event("focus"));
    await screen.findByText(/当前账号没有管理权限/);expect(screen.queryByTitle("当前报告预览")).toBeNull();expect(screen.queryByText("他人的冷档提问")).toBeNull();
  });
});
