import WorkbenchLocalFileLimits from "./WorkbenchLocalFileLimits";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { WorkbenchError, errorMessage, isAbort, validUsageDay, type WorkbenchApi, type MemberPatch, type Member, type MemberResolution, type QueueItem, type AdminUsage } from "./workbench-api";
import { ConfirmDialog, Notice, listDateText } from "./workbench-ui";
import { QueueTable, UsageTable } from "./WorkbenchAdminTables";
import { beijingDay, shortId } from "./workbench-admin-model";
import WorkbenchAdminResearch from "./WorkbenchAdminResearch";
import WorkbenchAudit from "./WorkbenchAudit";
import { WorkbenchLocalFilesApi, localFileError } from "./workbench-local-files-api";
import type { LocalFileLimits } from "./workbench-local-files-types";
const mib = 1048576;
type MemberInputs = { daily: string; active: string; bytes: string; files: string };
type MemberDraft = MemberInputs & { baseline: MemberInputs };
const memberInputs = (member: Member): MemberInputs => ({ daily: String(member.daily_generation_limit), active: String(member.active_job_limit),
  bytes: member.local_file_bytes_limit == null ? "" : String(member.local_file_bytes_limit / mib), files: member.local_file_count_limit == null ? "" : String(member.local_file_count_limit) });
const memberDraft = (member: Member): MemberDraft => { const inputs = memberInputs(member); return { ...inputs, baseline: inputs }; };
type MemberResult = { error: boolean; message: string; uncertain?: boolean };
type MemberAction = "quota" | "status";
type Tab = "members" | "queue" | "usage" | "audit" | "research";
const titles: Record<Tab, string> = { members: "成员与额度", queue: "生成队列", usage: "用量统计", audit: "操作记录", research: "研究记录与存档" };
export default function WorkbenchAdmin({ api, available, readOnly = false }: { api: WorkbenchApi; available: boolean; readOnly?: boolean }) {
  const filesApi = useMemo(() => new WorkbenchLocalFilesApi(api), [api]);
  const [uploadDefaults, setUploadDefaults] = useState<LocalFileLimits>(), [uploadError, setUploadError] = useState("");
  const [uploadRevision, setUploadRevision] = useState(0), [uploadLoading, setUploadLoading] = useState(false);
  const [showUploadSettings, setShowUploadSettings] = useState(false), [defaultsBusy, setDefaultsBusy] = useState(false);
  const [tab, setTab] = useState<Tab>("members"), [loading, setLoading] = useState(true), [error, setError] = useState(""), [revision, setRevision] = useState(0);
  const activeTab = useRef(tab); activeTab.current = tab;
  const [members, setMembers] = useState<Member[]>([]), [queue, setQueue] = useState<QueueItem[]>([]);
  const [usage, setUsage] = useState<AdminUsage>();
  const [usageDay, setUsageDay] = useState(() => beijingDay()), [readAt, setReadAt] = useState<Partial<Record<Tab, string>>>({});
  const [login, setLogin] = useState(""), [resolution, setResolution] = useState<MemberResolution>(), [busy, setBusy] = useState(false), [moreBusy, setMoreBusy] = useState(false);
  const [toggle, setToggle] = useState<Member>();
  const [memberDrafts, setMemberDrafts] = useState<Record<string, MemberDraft>>({});
  const [memberActions, setMemberActions] = useState<Record<string, MemberAction | undefined>>({});
  const [memberResults, setMemberResults] = useState<Record<string, MemberResult | undefined>>({});
  const memberPending = useRef(new Set<string>()), unconfirmed = useRef(new Map<string, MemberPatch>());
  const [memberOffset, setMemberOffset] = useState<number>(), [queueTotal, setQueueTotal] = useState(0);
  const alive = useRef(true), readEpoch = useRef(0), readController = useRef<AbortController | undefined>(undefined), moreController = useRef<AbortController | undefined>(undefined);
  useEffect(() => { alive.current = true; return () => { alive.current = false; readController.current?.abort(); moreController.current?.abort(); }; }, []);
  function acceptMembers(items: Member[], append = false) {
    setMembers((old) => append ? [...old.filter((member) => !items.some((item) => item.user_id === member.user_id)), ...items] : items);
    for (const member of items) {
      const patch = unconfirmed.current.get(member.user_id);
      if (!patch) continue;
      unconfirmed.current.delete(member.user_id);
      const matches = Object.entries(patch).every(([key, value]) => member[key as keyof Member] === value);
      setMemberResults((old) => ({ ...old, [member.user_id]: { error: !matches, message: matches ? patch.status ? member.status === "disabled" ? "成员已停用" : "成员已重新启用" : "上限已更新" : "后台当前值已读取，请核对本行输入后再保存。" } }));
    }
  }
  useEffect(() => {
    const epoch = ++readEpoch.current, controller = new AbortController();
    readController.current = controller; moreController.current?.abort(); setMoreBusy(false);
    if (tab === "research" || tab === "audit") { setLoading(false); setError(""); return () => controller.abort(); }
    if (!available || (tab === "usage" && !validUsageDay(usageDay))) { setLoading(false); return () => controller.abort(); }
    setLoading(true); setError("");
    const current = () => alive.current && !controller.signal.aborted && epoch === readEpoch.current;
    const request = tab === "members" ? api.members(0, controller.signal).then((page) => { if (current()) { acceptMembers(page.items); setMemberOffset(page.nextOffset); } })
      : tab === "queue" ? api.queue(0, controller.signal).then((page) => { if (current()) { setQueue(page.items); setQueueTotal(page.total); } })
      : api.adminUsage(usageDay, controller.signal).then((page) => { if (current()) setUsage(page); });
    request.then(() => { if (current()) setReadAt((old) => ({ ...old, [tab]: new Date().toISOString() })); })
      .catch((failure) => { if (current() && !isAbort(failure)) setError(errorMessage(failure)); })
      .finally(() => { if (current()) setLoading(false); });
    return () => { controller.abort(); if (readEpoch.current === epoch) readEpoch.current++; };
  }, [api, tab, revision, usageDay, available]);
  useEffect(() => {
    const controller = new AbortController();
    if (!available || tab !== "members") { setUploadLoading(false); return () => controller.abort(); }
    setUploadError(""); setUploadLoading(true);
    void filesApi.limits(controller.signal).then((value) => { if (!controller.signal.aborted) setUploadDefaults(value); })
      .catch((cause) => { if (!controller.signal.aborted) { setUploadDefaults(undefined); setUploadError(localFileError(cause)); } })
      .finally(() => { if (!controller.signal.aborted) setUploadLoading(false); });
    return () => controller.abort();
  }, [filesApi, available, tab, uploadRevision]);
  useEffect(() => {
    setMemberDrafts((old) => {
      let next = old;
      for (const member of members) {
        const draft = old[member.user_id], inputs = memberInputs(member);
        if (!draft || (Object.keys(inputs) as (keyof MemberInputs)[]).every((key) => draft.baseline[key] === inputs[key])) continue;
        if (next === old) next = { ...old };
        next[member.user_id] = { ...draft, baseline: inputs };
        for (const key of Object.keys(inputs) as (keyof MemberInputs)[]) {
          if (draft[key] === draft.baseline[key]) next[member.user_id][key] = inputs[key];
        }
      }
      return next;
    });
  }, [members]);
  function editMember(member: Member, patch: Partial<MemberInputs>) {
    setMemberDrafts((old) => ({ ...old, [member.user_id]: { ...(old[member.user_id] ?? memberDraft(member)), ...patch } }));
    setMemberResults((old) => old[member.user_id]?.uncertain ? old : { ...old, [member.user_id]: undefined });
  }
  async function updateMember(id: string, patch: MemberPatch, action: MemberAction) {
    if (readOnly || !available || busy || memberPending.current.has(id) || unconfirmed.current.has(id)) return;
    memberPending.current.add(id); setMemberActions((old) => ({ ...old, [id]: action })); setMemberResults((old) => ({ ...old, [id]: undefined }));
    try {
      const confirmed = await api.updateMember(id, patch);
      if (!alive.current) return;
      // A read started before this confirmation may not overwrite the confirmed row.
      readEpoch.current++; readController.current?.abort(); moreController.current?.abort();
      setMembers((old) => old.map((member) => member.user_id === id ? confirmed : member));
      if (action === "quota") setMemberDrafts((old) => ({ ...old, [id]: memberDraft(confirmed) }));
      setMemberResults((old) => ({ ...old, [id]: { error: false, message: action === "quota" ? "上限已更新" : confirmed.status === "disabled" ? "成员已停用" : "成员已重新启用" } }));
      setLoading(false); setMoreBusy(false);
      if (activeTab.current !== "members") setRevision((value) => value + 1);
    } catch (failure) {
      if (alive.current && !isAbort(failure)) {
        const uncertain = failure instanceof WorkbenchError && failure.uncertain;
        if (uncertain) unconfirmed.current.set(id, patch);
        setMemberResults((old) => ({ ...old, [id]: { error: true, uncertain, message: uncertain ? "保存结果待确认，请刷新核对。" : errorMessage(failure) } }));
      }
    } finally {
      memberPending.current.delete(id); if (alive.current) setMemberActions((old) => ({ ...old, [id]: undefined }));
    }
  }
  async function mutate(action: () => Promise<unknown>) {
    if (busy || !available) return; setBusy(true); setError("");
    try { await action(); if (alive.current) { setResolution(undefined); setRevision((v) => v + 1); } }
    catch (failure) { if (alive.current && !isAbort(failure)) setError(errorMessage(failure)); } finally { if (alive.current) setBusy(false); }
  }
  async function more() {
    if (moreBusy || loading || !available) return;
    const controller = new AbortController(), epoch = readEpoch.current; moreController.current = controller; setMoreBusy(true); setError("");
    const current = () => alive.current && !controller.signal.aborted && epoch === readEpoch.current;
    try {
      if (tab === "members" && memberOffset !== undefined) { const page = await api.members(memberOffset, controller.signal); if (current()) { acceptMembers(page.items, true); setMemberOffset(page.nextOffset); } }
      if (tab === "queue") { const page = await api.queue(queue.length, controller.signal); if (current()) { setQueue((old) => [...old.filter((item) => !page.items.some((next) => next.id === item.id)), ...page.items]); setQueueTotal(page.total); } }
    } catch (failure) { if (current() && !isAbort(failure)) setError(errorMessage(failure)); } finally { if (current()) setMoreBusy(false); }
  }
  async function resolve(event: FormEvent) {
    event.preventDefault(); if (!login.trim() || busy || !available) return; setBusy(true); setError(""); setResolution(undefined);
    try { const result = await api.resolveMember(login.trim()); if (alive.current) setResolution(result); }
    catch (failure) { if (alive.current && !isAbort(failure)) setError(errorMessage(failure)); } finally { if (alive.current) setBusy(false); }
  }
  function refresh() { setRevision((value) => value + 1); setUploadRevision((value) => value + 1); }
  const moreButton = (label: string) => <button disabled={!available || moreBusy || loading} onClick={() => void more()}>{moreBusy ? "正在加载…" : label}</button>;
  return <section className="wb-card wb-admin"><h2>工作台管理</h2>{readOnly && <Notice>只读验收账号：可以浏览授权数据，不能修改成员、笔记或反馈，也不能启动生成任务。</Notice>}<p className="wb-muted">管理成员资格、生成上限和运行状态，并只读查看研究记录与未删除的报告存档。</p>
    <nav className="wb-tabs" aria-label="管理分类">{(Object.keys(titles) as Tab[]).map((key) => <button key={key} aria-pressed={tab === key} onClick={() => setTab(key)}>{titles[key]}</button>)}</nav>
    {tab !== "research" && tab !== "audit" && <div className="wb-section-heading"><h3>{titles[tab]}</h3><div className="wb-admin-tools">
      {tab === "usage" && <label className="wb-admin-date">统计日期<input type="date" value={usageDay} onChange={(event) => setUsageDay(event.target.value)} /><span>北京时间</span></label>}
      {tab === "queue" && readAt.queue && <small className="wb-muted">读取于 {listDateText(readAt.queue)}</small>}
      {tab === "members" && <button type="button" aria-expanded={showUploadSettings} aria-controls="wb-default-upload-settings" onClick={() => setShowUploadSettings((value) => !value)}>默认上传设置</button>}
      <button disabled={!available || loading || uploadLoading || defaultsBusy} onClick={refresh}>刷新</button></div></div>}
    {error && <Notice error>{error} <button disabled={!available || loading || defaultsBusy} onClick={refresh}>重试</button></Notice>}
    {loading && <Notice>正在读取{titles[tab]}…</Notice>}
    <div hidden={tab !== "members"}>
      {uploadError && <Notice error>默认上传设置读取失败：{uploadError} 请点击刷新重试。</Notice>}
      <div id="wb-default-upload-settings" hidden={!showUploadSettings}>
        <WorkbenchLocalFileLimits api={api} available={available && !uploadLoading} readOnly={readOnly} limits={uploadDefaults} onSaved={setUploadDefaults} onBusy={setDefaultsBusy} />
      </div>
      {!readOnly && <form className="wb-inline-form" onSubmit={resolve}><label>GitHub 用户名<input value={login} onChange={(e) => { setLogin(e.target.value); setResolution(undefined); }} required maxLength={100} placeholder="输入用户名，先核对身份" /></label><button disabled={!available || busy || !login.trim()}>新增用户</button></form>}
      {resolution && <aside className="wb-notice"><p>核对结果：@{resolution.github_login} · 稳定 GitHub ID {resolution.github_id}</p><p>请确认这是要邀请的成员。保存后自行发送工作台地址。</p><button className="wb-primary" disabled={!available || busy} onClick={() => void mutate(() => api.admit(resolution.confirmation_token))}>确认开通</button></aside>}
      {!members.length && !loading && !error && <p className="wb-empty">尚无成员记录</p>}
      {members.length > 0 && <div className="wb-members-scroll" role="region" aria-label="成员列表，可横向滚动" tabIndex={0}>
        <table className="wb-member-table" aria-label="成员与额度"><colgroup><col className="wb-member-user-col" /><col className="wb-member-role-col" /><col className="wb-member-state-col" /><col className="wb-member-daily-col" /><col className="wb-member-active-col" /><col className="wb-member-bytes-col" /><col className="wb-member-files-col" /><col className="wb-member-actions-col" /></colgroup>
          <thead><tr><th scope="col">用户名</th><th scope="col">身份</th><th scope="col">状态</th><th scope="col" id="wb-member-column-daily">每日生成上限</th><th scope="col" id="wb-member-column-active">未完成任务上限</th><th scope="col" id="wb-member-column-bytes">上传容量上限<span className="wb-member-unit">（MiB）</span></th><th scope="col" id="wb-member-column-files">文件数上限</th><th scope="col">操作</th></tr></thead>
          <tbody>{members.map((member) => <MemberRow key={member.user_id} member={member} draft={memberDrafts[member.user_id]} disabled={readOnly || !available || busy || !!memberActions[member.user_id]} action={memberActions[member.user_id]} result={memberResults[member.user_id]}
            onDraft={(patch) => editMember(member, patch)} onSave={(patch) => void updateMember(member.user_id, patch, "quota")} onToggle={() => setToggle(member)} />)}</tbody>
        </table>
      </div>}
      {memberOffset !== undefined && <button disabled={!available || moreBusy || loading} onClick={() => void more()}>加载更多成员</button>}
    </div>
    {tab === "members" ? null : tab === "research" ? <WorkbenchAdminResearch api={api} available={available} /> : tab === "queue" ? <>
      {!queue.length && !loading && !error && <p className="wb-empty">当前没有排队或运行的任务</p>}
      {!!queue.length && <QueueTable items={queue} />}{queue.length < queueTotal && moreButton("加载更多队列")}
    </> : tab === "usage" ? <>
      {!validUsageDay(usageDay) && <Notice error>请选择有效的统计日期。</Notice>}
      {usage?.day === usageDay && <><p className="wb-meta">{usage.day} 受理的任务 · 北京时间</p>{!usage.items.length && !loading && !error && <p className="wb-empty">该日没有生成用量</p>}{!!usage.items.length && <UsageTable usage={usage} />}</>}
    </> : <WorkbenchAudit api={api} available={available} />}
    {toggle && <ConfirmDialog title={toggle.status === "disabled" ? "重新启用成员" : "停用成员"} busy={busy || !!memberActions[toggle.user_id]} onCancel={() => setToggle(undefined)} onConfirm={() => { const member = toggle; setToggle(undefined); void updateMember(member.user_id, { status: member.status === "disabled" ? "active" : "disabled" }, "status"); }}>
      <p>{memberLabel(toggle)}（{memberId(toggle)}）</p><p>{toggle.status === "disabled" ? "重新启用后须重新登录。原研究和用量按保留规则继续，旧会话不会恢复。" : "保存后撤销该成员所有会话并拒绝新的研究访问。停用不会把其研究转交管理员。"}</p>
    </ConfirmDialog>}
  </section>;
}
const isLocal = (member: Member) => member.auth_provider === "local" || member.github_id == null;
const memberLabel = (member: Member) => isLocal(member) ? member.username
  : member.github_login || member.username ? `@${member.github_login || member.username}` : `账号 ${shortId(member.user_id)}`;
const memberId = (member: Member) => isLocal(member) ? `账号 ID ${shortId(member.user_id)}` : `GitHub ID ${member.github_id}`;
function MemberRow({ member, draft, disabled, action, result, onDraft, onSave, onToggle }: {
  member: Member; draft?: MemberDraft; disabled: boolean; action?: MemberAction; result?: MemberResult;
  onDraft: (patch: Partial<MemberInputs>) => void; onSave: (patch: MemberPatch) => void; onToggle: () => void;
}) {
  const inputs = draft ?? memberInputs(member), baseline = memberInputs(member);
  const { daily, active, bytes, files } = inputs;
  const hasBytes = member.local_file_bytes_limit != null, hasFiles = member.local_file_count_limit != null;
  const byteLimit = Number(bytes) * mib, fileLimit = Number(files);
  const validUpload = (!hasBytes || (bytes.trim() !== "" && Number.isSafeInteger(byteLimit) && byteLimit > 0))
    && (!hasFiles || (/^\d+$/.test(files) && Number.isSafeInteger(fileLimit) && fileLimit > 0));
  const valid = validUpload && /^\d+$/.test(daily) && /^\d+$/.test(active) && +daily <= 100000 && +active >= 1 && +active <= 100;
  const changed = (key: keyof MemberInputs) => inputs[key] !== baseline[key] && (inputs[key] === "" || baseline[key] === "" || Number(inputs[key]) !== Number(baseline[key]));
  const dirty = (Object.keys(baseline) as (keyof MemberInputs)[]).some(changed);
  const patch: MemberPatch = { daily_generation_limit: +daily, active_job_limit: +active,
    ...(hasBytes && changed("bytes") ? { local_file_bytes_limit: byteLimit } : {}), ...(hasFiles && changed("files") ? { local_file_count_limit: fileLimit } : {}) };
  const formId = `wb-member-form-${member.user_id}`, nameId = `wb-member-name-${member.user_id}`, resultId = `wb-member-result-${member.user_id}`;
  const knownStatus = member.status === "active" || member.status === "disabled";
  return <tr className="wb-member-row" data-testid={`member-row-${member.user_id}`}>
    <th scope="row"><span id={nameId} className="wb-member-login">{memberLabel(member)}</span>{isLocal(member) && member.display_name !== member.username && <small className="wb-member-id">{member.display_name}</small>}<span className={`wb-provider-badge wb-provider-${isLocal(member) ? "local" : "github"}`}>{isLocal(member) ? "本地账号" : "GitHub"}</span><small className="wb-member-id">{memberId(member)}</small></th>
    <td>{member.is_admin ? "管理员" : "成员"}</td><td><span className={`wb-member-state${member.status === "disabled" ? " wb-member-disabled" : ""}`}>{member.status === "active" ? "已开通" : member.status === "disabled" ? "已停用" : "状态未知"}</span></td>
    <td><input form={formId} name="daily" aria-labelledby={`${nameId} wb-member-column-daily`} aria-describedby={result ? resultId : undefined} type="number" min={0} max={100000} step={1} value={daily} onChange={(event) => onDraft({ daily: event.target.value })} required disabled={disabled} /></td>
    <td><input form={formId} name="active" aria-labelledby={`${nameId} wb-member-column-active`} aria-describedby={result ? resultId : undefined} type="number" min={1} max={100} step={1} value={active} onChange={(event) => onDraft({ active: event.target.value })} required disabled={disabled} /></td>
    <td><input form={formId} name="uploadSpace" aria-labelledby={`${nameId} wb-member-column-bytes`} aria-describedby={result ? resultId : undefined} type="number" min={1 / mib} step="any" value={bytes} onChange={(event) => onDraft({ bytes: event.target.value })} required disabled={disabled || !hasBytes} /></td>
    <td><input form={formId} name="uploadCount" aria-labelledby={`${nameId} wb-member-column-files`} aria-describedby={result ? resultId : undefined} type="number" min={1} max={Number.MAX_SAFE_INTEGER} step={1} value={files} onChange={(event) => onDraft({ files: event.target.value })} required disabled={disabled || !hasFiles} /></td>
    <td><form id={formId} onSubmit={(event) => { event.preventDefault(); if (valid && dirty && !disabled && !result?.uncertain) onSave(patch); }}>
      <div className="wb-member-row-actions"><button type="submit" aria-describedby={nameId} disabled={disabled || !valid || !dirty || result?.uncertain}>{action === "quota" ? "正在保存…" : "保存上限"}</button>
        <button type="button" aria-describedby={nameId} className="wb-danger-text" disabled={disabled || !knownStatus || result?.uncertain} onClick={onToggle}>{action === "status" ? "正在处理…" : member.status === "disabled" ? "重新启用" : "停用成员"}</button>
        {dirty && <span className="wb-draft-note" role="status">未保存</span>}
        {result && !result.error && <span id={resultId} className="wb-row-result" role="status">{result.message}</span>}</div>
      {dirty && !valid && <p className="wb-row-error" role="alert">每日生成须为0–100000整数，未完成任务须为1–100整数；上传容量和文件数均须填写，容量须为正数且精确到字节，文件数须为正整数。</p>}
      {result?.error && <p id={resultId} className="wb-row-error" role="alert">{result.message}</p>}
    </form></td>
  </tr>;
}
