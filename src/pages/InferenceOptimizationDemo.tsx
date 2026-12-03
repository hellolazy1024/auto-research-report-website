import { useState } from "react";
import { Link } from "react-router-dom";
import { INFERENCE_DIAGNOSIS_PATH as path } from "./inference-diagnosis";

export default function InferenceOptimizationDemo() {
  const [share, setShare] = useState(20);
  const [factor, setFactor] = useState(2);
  const remaining = 100 - share;
  const optimized = share / factor;
  const total = remaining + optimized;
  return <section className="inference-demo" aria-labelledby="diagnosis-demo">
    <h2 id="diagnosis-demo" tabIndex={-1}>某个阶段快了，整个任务能快多少？</h2>
    <p>先确定优化阶段占了多少时间，再讨论它能加速多少。拖动下方滑块，对比同一任务优化前后的总耗时。</p>
    <div className="inference-demo-controls">
      <label htmlFor="diagnosis-share">待优化阶段占比：<strong>{share}%</strong>
        <input id="diagnosis-share" type="range" min="5" max="95" step="5" value={share} aria-label="待优化阶段占比" aria-valuetext={`${share}%`} onChange={event => setShare(Number(event.target.value))} />
      </label>
      <label htmlFor="diagnosis-factor">该阶段加速倍数：<strong>{factor.toFixed(1)} 倍</strong>
        <input id="diagnosis-factor" type="range" min="1" max="5" step="0.5" value={factor} aria-label="该阶段加速倍数" aria-valuetext={`${factor.toFixed(1)} 倍`} onChange={event => setFactor(Number(event.target.value))} />
      </label>
    </div>
    <figure aria-label="同一时间尺度的优化前后耗时对比">
      <figcaption>教学假设：原任务 100 ms，两段串行执行。两条时间轴均为 0–100 ms。</figcaption>
      {[{label: "优化前", duration: share, total: 100}, {label: "优化后", duration: optimized, total}].map(row => <div className="inference-demo-row" key={row.label}>
        <span>{row.label}</span>
        <div className="inference-demo-track" aria-label={`${row.label}：其他阶段 ${remaining} ms，待优化阶段 ${row.duration.toFixed(1)} ms，总耗时 ${row.total.toFixed(1)} ms`}>
          <span className="inference-demo-rest" style={{width: `${remaining}%`}} />
          <span className="inference-demo-target" style={{width: `${row.duration}%`}} />
        </div>
        <strong>{row.total.toFixed(1)} ms</strong>
      </div>)}
      <p className="inference-demo-legend"><span className="inference-demo-rest" />其他阶段（不变）<span className="inference-demo-target" />待优化阶段</p>
    </figure>
    <div className="inference-demo-result" role="status" aria-live="polite" aria-atomic="true">
      <strong>整体加速 { (100 / total).toFixed(2) } 倍，耗时减少 { (100 - total).toFixed(1) }%</strong>
      <p>{factor === 1 ? "该阶段耗时没有变化，整个任务也不会加速。" : share <= 30 ? "大部分时间还在其他阶段：局部加速明显，也不一定值得付出较大的改造成本。" : "目标阶段占比较高，优化更可能影响总耗时；加速后应重新测量，检查限制是否转移到其他阶段。"}</p>
    </div>
    <details>
      <summary>计算方法与适用边界</summary>
      <p>优化后耗时 = 其他阶段耗时 + 待优化阶段耗时 ÷ 加速倍数；整体加速比 = 100 ms ÷ 优化后耗时。数值为教学假设，并非论文测量或真实负载预测。</p>
      <p>这里只考虑固定工作量、互不重叠的串行阶段，其他阶段不变，且优化不增加额外开销。真实系统中的排队、并行重叠、通信和资源竞争需要分析关键路径，不能把所有事件时长直接相加；质量与成本约束也需单独验证。</p>
    </details>
    <p><Link to={`${path}?view=analysis&problem=q3`}>进一步看阶段与资源定位</Link> · <Link to={`${path}?view=analysis&problem=q6`}>进一步看收益验证与边界</Link></p>
  </section>;
}
