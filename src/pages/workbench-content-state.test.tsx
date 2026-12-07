// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import WorkbenchContentState, { contentFailure } from "./WorkbenchContentState";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import { WorkbenchApi, WorkbenchError } from "./workbench-api";

afterEach(cleanup);
describe("content read failures use actual status without inferring resource ownership", () => {
  it("offers login for an expired session", () => {
    render(<WorkbenchContentState failure={contentFailure(new WorkbenchError("private diagnostic", "session_expired", 401))} onRetry={vi.fn()} />);
    expect(screen.getByRole("alert").textContent).toContain("登录已过期，请重新登录");
    expect(screen.getByRole("link", { name: "重新登录" }).getAttribute("href")).toContain("/login");
    expect(screen.queryByRole("button")).toBeNull(); expect(document.body.textContent).not.toContain("private diagnostic");
  });
  it.each(["not_found", "unknown_owner", "report_deleted"])("shows the same 404 empty state for %s", code => {
    const retry = vi.fn();
    render(<WorkbenchContentState failure={contentFailure(new WorkbenchError("内容不存在、已到期或当前账号无法访问。", code, 404))} onRetry={retry} />);
    expect(screen.getByRole("status").textContent).toContain("找不到这条内容，可能已被删除");
    expect(screen.queryByRole("button")).toBeNull(); expect(screen.queryByRole("alert")).toBeNull();
    expect(retry).not.toHaveBeenCalled();
  });
  it.each([{ status: 410 }, { code: "source_deleted" }, { code: "report_archived" }, { code: "source_archived" }])("shows an archival empty state for %o", error => {
    render(<WorkbenchContentState failure={contentFailure(error)} onRetry={vi.fn()} />);
    expect(screen.getByRole("status").textContent).toContain("这份报告已超过 30 天，原文不再在线提供；摘要和你的笔记仍保留");
    expect(screen.queryByRole("button")).toBeNull();
  });
  it.each([new TypeError("Failed to fetch"), { status: 0 }, { status: 500 }, { status: 503 }])("only offers retries for transient reads: %o", error => {
    const retry = vi.fn(); render(<WorkbenchContentState failure={contentFailure(error)} onRetry={retry} />);
    expect(screen.getByRole("alert").textContent).toContain("加载失败，请稍后重试");
    fireEvent.click(screen.getByRole("button", { name: "重新读取记录" })); expect(retry).toHaveBeenCalledOnce();
  });
  it.each([404, 410, 401, 500])("keeps report-panel retry actions consistent for HTTP %s", status => {
    render(<WorkbenchReportPanel api={new WorkbenchApi()} available jobId="demo-report" context="演示" error={contentFailure({ status })} onClose={vi.fn()} onRetry={vi.fn()} />);
    expect(!!screen.queryByRole("button", { name: "重新读取记录" })).toBe(status === 500);
  });
});
