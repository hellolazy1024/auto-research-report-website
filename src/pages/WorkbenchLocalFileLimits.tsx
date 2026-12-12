import "./workbench-local-files.css";
import { useEffect, useMemo, useRef, useState } from "react";
import type { WorkbenchApi } from "./workbench-api";
import { WorkbenchLocalFilesApi, localFileError } from "./workbench-local-files-api";
import type { LocalFileFormat, LocalFileLimits } from "./workbench-local-files-types";
const formats: LocalFileFormat[] = ["pdf", "txt", "md", "html"];
const mib = 1048576;
const inputs = (limits?: LocalFileLimits): Record<string, string> => limits ? Object.fromEntries([
  ...formats.map(format => [format, String(limits.singleFileBytes[format] / mib)]),
  ["accountBytes", String(limits.accountBytes / mib)], ["accountFiles", String(limits.accountFiles)],
]) : {};
export default function WorkbenchLocalFileLimits({ api, available, readOnly = false, limits, onSaved, onBusy }: {
  api: WorkbenchApi; available: boolean; readOnly?: boolean; limits?: LocalFileLimits;
  onSaved: (limits: LocalFileLimits) => void; onBusy: (busy: boolean) => void;
}) {
  const files = useMemo(() => new WorkbenchLocalFilesApi(api), [api]);
  const [draft, setDraft] = useState(() => inputs(limits)), [error, setError] = useState("");
  const [notice, setNotice] = useState(""), [busy, setBusy] = useState(false);
  const baseline = useRef(inputs(limits)), controller = useRef<AbortController | undefined>(undefined);
  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => {
    if (!limits) return;
    const next = inputs(limits), previous = baseline.current;
    setDraft(old => Object.fromEntries(Object.keys(next).map(key => [key, old[key] === undefined || old[key] === previous[key] ? next[key] : old[key]])));
    baseline.current = next;
  }, [limits]);
  const valid = !!limits && [...formats, "accountBytes", "accountFiles"].every(key => (draft[key] || "").trim() !== ""
    && +draft[key] > 0 && Number.isSafeInteger(+draft[key] * (key === "accountFiles" ? 1 : mib)));
  const dirty = Object.keys(baseline.current).some(key => Number(draft[key]) !== Number(baseline.current[key]));
  const disabled = !available || readOnly || !limits || busy;
  async function save() {
    if (!valid || !dirty || disabled) return;
    setBusy(true); onBusy(true); setError(""); setNotice("");
    const next = new AbortController(); controller.current = next;
    try {
      const value = await files.saveLimits({ singleFileBytes: Object.fromEntries(formats.map(format => [format, +draft[format] * mib])) as LocalFileLimits["singleFileBytes"],
        accountBytes: +draft.accountBytes * mib, accountFiles: +draft.accountFiles }, next.signal);
      if (next.signal.aborted) return;
      baseline.current = inputs(value); setDraft(baseline.current); onSaved(value);
      setNotice("上传设置已保存，成员初始额度仅用于之后创建的新成员。");
    } catch (cause) { if (!next.signal.aborted) setError(localFileError(cause)); }
    finally { if (!next.signal.aborted) { setBusy(false); onBusy(false); } }
  }
  return <section className="wb-file-limits" aria-label="默认上传设置"><h3>默认上传设置</h3>
    <p>新成员创建时保存当时的初始额度；修改初始值不影响已有成员。各格式单文件上限对所有成员的新上传生效，已有文件仍可阅读或添加关联。</p>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    {!limits && <p role="status">默认设置尚未读取，请点击刷新。</p>}
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <fieldset disabled={disabled}><legend>新成员初始额度</legend>
        <label>新成员初始上传容量（MiB）<input type="number" min={1 / mib} step="any" required value={draft.accountBytes || ""} onChange={event => { setDraft(old => ({ ...old, accountBytes: event.target.value })); setNotice(""); }} /></label>
        <label>新成员初始文件数<input type="number" min={1} max={Number.MAX_SAFE_INTEGER} step={1} required value={draft.accountFiles || ""} onChange={event => { setDraft(old => ({ ...old, accountFiles: event.target.value })); setNotice(""); }} /></label>
      </fieldset>
      <fieldset disabled={disabled}><legend>全站各格式单文件上限</legend>{formats.map(format => <label key={format}>{format.toUpperCase()}（MiB）<input type="number" min={1 / mib} step="any" required value={draft[format] || ""} onChange={event => { setDraft(old => ({ ...old, [format]: event.target.value })); setNotice(""); }} /></label>)}</fieldset>
      {dirty && !valid && <p role="alert">容量须为正数且精确到字节，文件数须为正整数。</p>}
      <button type="submit" disabled={disabled || !valid || !dirty}>{busy ? "正在保存…" : "保存默认上传设置"}</button>
    </form>
  </section>;
}
