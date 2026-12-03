import type { AgentUsageSummary } from "./workbench-agent-contracts";

export function formatNusd(value: number): string { return `$${(value / 1_000_000_000).toFixed(2)}`; }
export default function WorkbenchAgentUsage({ usage, error, onRefresh }: { usage: AgentUsageSummary | null; error?: string; onRefresh?: () => void }) {
  return <section className="wb-agent-usage" aria-label="研究和 Agent 用量">
    {error && <p role="alert">{error}</p>}
    <div className="wb-agent-usage-track"><div className="wb-agent-usage-heading"><strong>Track 1 Deep Research</strong>
      <span className="wb-agent-timezone">北京时间日界 (Asia/Shanghai)</span></div>
      {usage ? <div className="wb-agent-usage-numbers">
        <p>研究额度 {usage.track1.charged} / {usage.track1.dailyGenerationLimit}，剩余 {Math.max(0, usage.track1.dailyGenerationLimit - usage.track1.charged)} 次</p>
        <p>活跃任务 {usage.track1.active} / {usage.track1.activeJobLimit}</p>
        <p>重置时间 <time dateTime={usage.track1.resetsAt}>{usage.track1.resetsAt}</time></p>
      </div> : <p>用量尚未读取</p>}
    </div>
    <div className="wb-agent-usage-track"><div className="wb-agent-usage-heading"><strong>Track 2 Agent</strong>
      <span className="wb-agent-timezone">UTC 日界 (UTC)</span></div>
      {usage && <div className="wb-agent-usage-numbers">
        {(!usage.track2.configured || usage.track2.state !== "ready") && <p role="status">Agent 额度尚未配置或当前不可用（{usage.track2.state}）。请联系管理员。</p>}
        <p>每日轮次 {usage.track2.used.turns} / {usage.track2.limits.turns}</p>
        <p>Tokens {usage.track2.used.tokens} / {usage.track2.limits.tokens}</p>
        <p>费用 {formatNusd(usage.track2.used.costNusd)} / {formatNusd(usage.track2.limits.costNusd)} USD</p>
        <p>活跃执行 {usage.track2.used.activeExecutions} / {usage.track2.limits.activeExecutions}</p>
        <p>活跃流 {usage.track2.used.activeStreams} / {usage.track2.limits.activeStreams}</p>
        <p>重置时间 <time dateTime={usage.track2.resetsAt}>{usage.track2.resetsAt}</time></p>
      </div>}
    </div>
    {onRefresh && <button type="button" onClick={onRefresh}>刷新用量</button>}
  </section>;
}
