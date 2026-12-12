// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ContentFeedbackImprovement from "./ContentFeedbackImprovement";
import { WorkbenchApi } from "./workbench-api";

afterEach(()=>{cleanup();vi.restoreAllMocks();});
const base={job:"38cc8f17-66cc-4aa2-b201-52ea73219ea3",version:0,status:"not_created",guidance:"补充来源",hypothesis:"减少无依据结论",taskId:"daily-summary:bound-pair",baselineVersion:"a".repeat(40)};
it("requires a saved version for approval and disables export after local edits",async()=>{
 const api=new WorkbenchApi();
 const call=vi.spyOn(api,"feedback").mockImplementation(async(path,method)=>method==="PUT"?{...base,version:1,status:"draft"}:method==="POST"?{...base,version:2,status:"approved"}:base);
 render(<ContentFeedbackImprovement api={api} job={base.job}/>);
 expect(call).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"编辑生成策略草案"}));
 await screen.findByDisplayValue("补充来源");
 expect((screen.getByRole("button",{name:"批准此版草案"}) as HTMLButtonElement).disabled).toBe(true);
 fireEvent.click(screen.getByRole("button",{name:"保存待批准草案"}));
 await waitFor(()=>expect((screen.getByRole("button",{name:"批准此版草案"}) as HTMLButtonElement).disabled).toBe(false));
 fireEvent.click(screen.getByRole("button",{name:"批准此版草案"}));
 await screen.findByText("状态：已批准，未发布");
 expect((screen.getByRole("button",{name:"导出已批准策略"}) as HTMLButtonElement).disabled).toBe(false);
 fireEvent.change(screen.getByLabelText("审核后的生成指导"),{target:{value:"重新修改"}});
 expect((screen.getByRole("button",{name:"导出已批准策略"}) as HTMLButtonElement).disabled).toBe(true);
 expect(call.mock.calls.some(([path,method,body])=>path.endsWith('/approve')&&method==="POST"&&(body as {expectedVersion:number}).expectedVersion===1)).toBe(true);
});
