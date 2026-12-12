// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkbenchApi, WorkbenchError } from "./workbench-api";
import WorkbenchJobCard from "./WorkbenchJobCard";
import WorkbenchReportFiles, { type ReportFileReader } from "./WorkbenchReportFiles";
const now = Date.parse("2026-11-29T02:00:00Z"), deadline = new Date(now + 30 * 86400000).toISOString();
let reader: ReturnType<typeof vi.fn>;
let createUrl: ReturnType<typeof vi.fn<typeof URL.createObjectURL>>;
let revokeUrl: ReturnType<typeof vi.fn<typeof URL.revokeObjectURL>>;
const display = (props: Partial<Parameters<typeof WorkbenchReportFiles>[0]> = {}) => <WorkbenchReportFiles id="report-a" formats={["html","pdf","json"]} readFile={reader as ReportFileReader} readableUntil={deadline} available {...props}/>;
beforeEach(async () => {
  const bufferModule = "node:buffer";
  const { Blob: FetchBlob } = await import(/* @vite-ignore */ bufferModule);
  vi.stubGlobal("Blob", FetchBlob);
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(now);
  reader=vi.fn(async()=>new Response("<h1>Controlled report</h1>",{headers:{"content-type":"text/html"}}).blob()); createUrl=vi.fn<typeof URL.createObjectURL>(()=>"blob:controlled");revokeUrl=vi.fn<typeof URL.revokeObjectURL>();
  vi.stubGlobal("URL",class extends URL {static createObjectURL=createUrl;static revokeObjectURL=revokeUrl;});
  vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
});
afterEach(()=>{cleanup();vi.unstubAllGlobals();vi.restoreAllMocks();vi.useRealTimers();});
const settle=()=>act(async()=>{await Promise.resolve();await Promise.resolve();});
describe("single-format report reading with owner deadline",()=>{
  it("uses only a CSP-protected blob src so internal anchors stay inside the sandbox", async () => {
    reader.mockResolvedValue(await new Response('<a href="#papers">相关论文</a><h2 id="papers">论文</h2>').blob());
    const view = render(display()); await settle();
    const frame = screen.getByTitle("当前报告预览");
    expect(frame.getAttribute("src")).toBe("blob:controlled");
    expect(frame.hasAttribute("srcdoc")).toBe(false);
    expect(frame.getAttribute("sandbox")).toBe("allow-popups allow-popups-to-escape-sandbox");
    expect(frame.getAttribute("sandbox")).not.toMatch(/allow-scripts|allow-same-origin/);
    expect(frame.getAttribute("referrerpolicy")).toBe("no-referrer");
    const html = await (createUrl.mock.calls[0][0] as Blob).text();
    expect(html).toContain("default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'");
    expect(html).toContain('href="#papers"');
    expect(html.indexOf("Content-Security-Policy")).toBeLessThan(html.indexOf('href="#papers"'));
    view.unmount(); expect(revokeUrl).toHaveBeenCalledWith("blob:controlled");
  });
  it("previews legacy UTF-8 HTML with an explicit charset and downloads the original blob",async()=>{
    const source="<p>受控 PRIVATE_RESULT</p>";
    const original=await new Response(source,{headers:{"content-type":"text/html"}}).blob();
    reader.mockResolvedValue(original);
    render(display());await settle();
    expect((createUrl.mock.calls[0][0] as Blob).type).toBe("text/html;charset=utf-8");
    fireEvent.click(screen.getByText("更多报告操作", { selector: "summary" }));fireEvent.click(screen.getByRole("button",{name:"下载 HTML"}));await settle();
    expect(createUrl.mock.calls.at(-1)?.[0]).toBe(original);
    expect(await original.text()).toBe(source);
  });
  it("opens only HTML and reads JSON or PDF only after explicit download",async()=>{
    render(display());await settle();expect(reader.mock.calls.map(call=>call[0])).toEqual(["html"]);expect(screen.getByTitle("当前报告预览")).toBeTruthy();
    fireEvent.click(screen.getByText("更多报告操作", { selector: "summary" }));fireEvent.click(screen.getByRole("button",{name:"下载 JSON"}));await settle();expect(reader.mock.calls.map(call=>call[0])).toEqual(["html","json"]);
    expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledOnce();
  });
  it("clears an open preview, revokes its blob and removes downloads exactly at expiry",async()=>{
    vi.useFakeTimers(); vi.setSystemTime(Date.parse(deadline)-1);render(display({ actions: <button>返回研究</button> }));await settle();expect(screen.getByTitle("当前报告预览")).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});expect(screen.queryByTitle("当前报告预览")).toBeNull();expect(screen.queryByRole("button",{name:/下载/})).toBeNull();expect(revokeUrl).toHaveBeenCalledWith("blob:controlled");
    expect(screen.getByText("这份报告已超过 30 天，原文不再在线提供；摘要和你的笔记仍保留")).toBeTruthy();expect(screen.getByRole("button",{name:"返回研究"})).toBeTruthy();
  });
  it("does not restore a late HTML response or finish an in-flight download after expiry",async()=>{
    const pending:((blob:Blob)=>void)[]=[];reader.mockImplementation(()=>new Promise<Blob>(done=>pending.push(done)));
    vi.useFakeTimers(); vi.setSystemTime(Date.parse(deadline)-1);render(display());fireEvent.click(screen.getByText("更多报告操作", { selector: "summary" }));fireEvent.click(screen.getByRole("button",{name:"下载 PDF"}));
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});await act(async()=>{pending.forEach(done=>done(new Blob(["late"])));});
    expect(createUrl).not.toHaveBeenCalled();expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();expect(screen.queryByTitle("当前报告预览")).toBeNull();
  });
  it("honors an authoritative archived response before the local clock reaches the cutoff",async()=>{
    render(display());await settle();expect(screen.getByTitle("当前报告预览")).toBeTruthy();
    reader.mockRejectedValueOnce(new WorkbenchError("报告已归档。","report_archived",410));fireEvent.click(screen.getByText("更多报告操作", { selector: "summary" }));fireEvent.click(screen.getByRole("button",{name:"下载 PDF"}));await settle();
    expect(screen.queryByTitle("当前报告预览")).toBeNull();expect(screen.queryByRole("button",{name:/下载/})).toBeNull();expect(screen.getByText("这份报告已超过 30 天，原文不再在线提供；摘要和你的笔记仍保留")).toBeTruthy();
  });
  it("does not carry an authoritative expiry into another report's reader", async () => {
    reader.mockRejectedValueOnce(new WorkbenchError("报告已归档。", "report_archived", 410));
    const view = render(display()); await settle(); expect(screen.queryByTitle("当前报告预览")).toBeNull();
    view.rerender(display({ id: "report-b" })); await settle();
    expect(screen.getByTitle("当前报告预览")).toBeTruthy();
    expect(reader.mock.calls.map(call => call[0])).toEqual(["html", "html"]);
  });
  it("does not read missing or expired owner deadlines, but allows explicit admin catalog reading",async()=>{
    const view=render(display({readableUntil:undefined}));await settle();expect(reader).not.toHaveBeenCalled();
    view.rerender(display({readableUntil:"2020-01-01T00:00:00Z",enforceDeadline:false}));await settle();expect(reader).toHaveBeenCalledOnce();expect(screen.getByTitle("当前报告预览")).toBeTruthy();
  });
  it("discards a previous report's late response after switching or unmounting",async()=>{
    let resolve!:(value:Blob)=>void;reader.mockImplementationOnce(()=>new Promise<Blob>(done=>resolve=done));
    const view=render(display());await settle();view.rerender(display({id:"report-b"}));await settle();expect(createUrl).toHaveBeenCalledOnce();
    await act(async()=>{resolve(new Blob(["report-a late"]));});expect(createUrl).toHaveBeenCalledOnce();view.unmount();expect(revokeUrl).toHaveBeenCalled();
  });
  it("clears previews and cancels pending reads once catalog reading is revoked",async()=>{
    const view=render(display());await settle();view.rerender(display({readAllowed:false}));await settle();expect(screen.queryByTitle("当前报告预览")).toBeNull();expect(screen.queryByRole("button",{name:/下载/})).toBeNull();expect(revokeUrl).toHaveBeenCalled();
  });
});

async function useTimedApiReader(stall: "fetch" | "blob", format: string) {
  const fetcher = vi.fn(async (path: string) => {
    const requested = path.split(".").at(-1);
    if (requested === format && stall === "fetch") return new Promise<Response>(() => {});
    const response = new Response("<h1>Controlled report</h1>", { headers: { "content-type": requested === "pdf" ? "application/pdf" : "text/html" } });
    if (requested === format && stall === "blob") response.blob = () => new Promise<Blob>(() => {});
    return response;
  });
  vi.stubGlobal("fetch", fetcher);
  const api = new WorkbenchApi(); reader.mockImplementation((format, signal) => api.report("s1", "report-a", format, signal));
  return fetcher;
}
describe("visible file deadline recovery", () => {
  it.each(["fetch", "blob"] as const)("ends preview loading after a %s timeout and retries HTML", async stall => {
    vi.useFakeTimers(); await useTimedApiReader(stall, "html"); render(display()); await settle();
    expect(screen.getByText("正在读取报告正文…")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(screen.queryByText("正在读取报告正文…")).toBeNull(); expect(screen.getByRole("alert").textContent).toContain("加载失败，请稍后重试");
    reader.mockResolvedValueOnce(await new Response("recovered").blob());
    fireEvent.click(screen.getByRole("button", { name: "重新读取报告" })); await settle();
    expect(screen.getByTitle("当前报告预览")).toBeTruthy(); expect(reader.mock.calls.map(call => call[0])).toEqual(["html", "html"]);
  });
  it.each(["fetch", "blob"] as const)("ends a %s download timeout, retains HTML and directly retries the failed format", async stall => {
    vi.useFakeTimers(); await useTimedApiReader(stall, "pdf"); render(display()); await settle();
    const preview = screen.getByTitle("当前报告预览"); fireEvent.click(screen.getByText("更多报告操作", { selector: "summary" })); fireEvent.click(screen.getByRole("button", { name: "下载 PDF" })); await settle();
    expect((screen.getByRole("button", { name: "下载 PDF" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(screen.getByTitle("当前报告预览")).toBe(preview); expect(screen.getByRole("button", { name: "重试下载 PDF" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "下载 PDF" }) as HTMLButtonElement).disabled).toBe(false);
    reader.mockResolvedValueOnce(await new Response("pdf").blob());
    fireEvent.click(screen.getByRole("button", { name: "重试下载 PDF" })); await settle();
    expect(reader.mock.calls.map(call => call[0])).toEqual(["html", "pdf", "pdf"]); expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByTitle("当前报告预览")).toBe(preview); expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledOnce();
  });
});

describe("job card download recovery", () => {
  it.each(["fetch", "blob"] as const)("ends a card's %s timeout and retries only the failed download", async stall => {
    vi.useFakeTimers(); const fetcher = await useTimedApiReader(stall, "pdf"); const api = new WorkbenchApi();
    const job = { id: "report-a", studyId: "s1", number: 1, query: "受控报告", days: 30, createdAt: new Date(now).toISOString(), status: "complete" as const, reportExpiresAt: deadline, report: { html: "/api/research/studies/s1/jobs/report-a/report.html", pdf: "/api/research/studies/s1/jobs/report-a/report.pdf" } };
    render(<ul><WorkbenchJobCard api={api} job={job} available busy={false} retryDisabled={false} interrupted={false} onOpen={() => {}} onRemove={() => {}} onRetry={() => {}} /></ul>);
    fireEvent.click(screen.getByLabelText("生成记录 #1 更多操作")); fireEvent.click(screen.getByRole("button", { name: "下载 PDF" })); await settle();
    expect(screen.getByText("正在下载…")).toBeTruthy(); await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(screen.queryByText("正在下载…")).toBeNull(); expect(screen.getByRole("alert").textContent).toContain("读取报告文件超时");
    const retry = screen.getByRole("button", { name: "重试下载 PDF" }); expect((retry as HTMLButtonElement).disabled).toBe(false);
    fetcher.mockResolvedValueOnce(new Response("pdf", { headers: { "content-type": "application/pdf" } })); fireEvent.click(retry); await settle();
    expect(fetcher.mock.calls.map(([path]) => path)).toEqual(Array(2).fill("/api/research/studies/s1/jobs/report-a/report.pdf"));
    expect(screen.queryByRole("alert")).toBeNull(); expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledOnce();
  });
});
