import { useState } from "react";
import { Link } from "react-router-dom";
import { diagnosisScenarios } from "./inference-diagnosis-data/scenarios";
import { INFERENCE_DIAGNOSIS_PATH as path, INFERENCE_DIAGNOSIS_PROBLEMS as problems } from "./inference-diagnosis";

export default function InferenceDiagnosisExplorer() {
  const [scenarioId, setScenarioId] = useState<string>(diagnosisScenarios[0].id);
  const scenario = diagnosisScenarios.find(item => item.id === scenarioId)!;
  return <section className="inference-explorer" aria-labelledby="inference-explorer-title">
    <h2 id="inference-explorer-title" tabIndex={-1}>拿到负载，先从哪里开始？</h2>
    <p>选择最接近的场景，建立第一轮测量与验证计划。以下为教学检查路径，不会根据场景名称自动判定瓶颈。</p>
    <label htmlFor="inference-scenario">选择推理场景</label>
    <select id="inference-scenario" value={scenarioId} onChange={event => setScenarioId(event.target.value)} aria-controls="inference-scenario-result">
      {diagnosisScenarios.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
    </select>
    <div id="inference-scenario-result" aria-live="polite" aria-atomic="true">
      <h3>{scenario.label}：先测量，再选择优化</h3>
      <dl className="inference-diagnostic-grid">
        {[
          ["目标指标", scenario.target], ["保存负载与环境", scenario.record],
          ["首轮证据", scenario.observation], ["排除竞争解释", scenario.alternatives],
          ["条件化优化候选", scenario.candidate], ["最小对照验证", scenario.validation],
        ].map(([label, text]) => <div key={label}><dt>{label}</dt><dd>{text}</dd></div>)}
      </dl>
      <nav aria-label="当前场景的深入阅读" className="inference-scenario-links">
        {scenario.questions.map(id => <Link key={id} to={`${path}?view=analysis&problem=${id}`}>{problems.find(problem => problem.id === id)!.shortTitle}</Link>)}
      </nav>
    </div>
    <p className="inference-explorer-note">证据不足时，记录候选解释和下一步采集项；只有实际对照结果支持时，才把优化候选升级为结论。论文与工程证据见“专题剖析”。</p>
  </section>;
}
