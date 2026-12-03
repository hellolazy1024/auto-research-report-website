import { useState, type ReactNode } from "react";
import { buildStageTransferComparison, type StageTask } from "./pipeline-reordering";

function StageTimeline({ tasks, total, scale, overlap }: { tasks: StageTask[]; total: number; scale: number; overlap: boolean }) {
  return <figure className="pipeline-timeline">
    <figcaption><div><span>{overlap ? "结果就绪后按资源推进" : "A 完成整链后才开始 B"}</span><h4>{overlap ? "阶段交叠" : "逐微批串行"}</h4></div><strong>{total}<small> 时间单位</small></strong></figcaption>
    <div className="pipeline-chart-scroll" role="region" tabIndex={0} aria-label={(overlap ? "阶段交叠" : "逐微批串行") + "时间线，可横向滚动"}>
      <div className="pipeline-stage-chart">
        <div className="pipeline-chart-axis"><span>同一刻度</span><div>{[0, 1, 2, 3, 4].map(i => <span key={i} style={{ left: i * 25 + "%" }}>{scale * i / 4}</span>)}</div></div>
        {["S1 计算", "P2P 交接", "S2 计算"].map((label, resource) => <div className="pipeline-chart-row" key={label}>
          <span className="pipeline-lane-label">{label}</span><div className="pipeline-track">
            {tasks.filter(task => task.stage === resource).map(task => <span key={task.batch}
              className={"pipeline-task pipeline-stage-task pipeline-stage-batch-" + task.batch}
              style={{ left: task.start / scale * 100 + "%", width: (task.end - task.start) / scale * 100 + "%" }}
              title={label + " · 微批 " + (task.batch === 0 ? "A" : "B") + "：" + task.start + "–" + task.end}
            >{task.batch === 0 ? "A" : "B"}<small>{task.end - task.start}</small></span>)}
          </div>
        </div>)}
      </div>
    </div>
    <p className="pipeline-chart-caption">{overlap ? "S1(A) 完成后，S1(B) 可与 P2P(A) 同时推进；S2(A) 必须等 P2P(A) 完成。每项资源仍一次只处理一个微批。" : "同一批 A 依次完成 S1、P2P、S2，然后才开始批 B。"}</p>
  </figure>;
}

export default function PipelineStageExperiment({ heading, children }: { heading?: ReactNode; children?: ReactNode }) {
  const [secondStage, setSecondStage] = useState(3);
  const { serial, pipeline } = buildStageTransferComparison(secondStage);
  const scale = Math.max(serial.total, pipeline.total);
  return <section className="pipeline-experiment" aria-label={heading ? "阶段流水局部对照" : undefined} aria-labelledby={heading ? undefined : "pipeline-stage-experiment-title"}>
    {heading ?? <><header className="pipeline-section-heading"><div><p className="pipeline-eyebrow">局部对照 · 固定 A/B 两批、S1/S2 两阶段</p><h3 id="pipeline-stage-experiment-title">阶段交接提前后，哪些等待仍然存在？</h3></div></header>
      <p className="pipeline-card-lead">S1、S2 使用不同的设备组。每批先在 S1 计算，再通过点对点通信（P2P）交接中间激活，最后进入 S2。</p></>}
    <div className="pipeline-scenario-tabs" role="group" aria-label="阶段耗时预设">
      <button type="button" aria-pressed={secondStage === 3} onClick={() => setSecondStage(3)}>均衡阶段</button>
      <button type="button" aria-pressed={secondStage === 6} onClick={() => setSecondStage(6)}>S2 较慢</button>
    </div>
    <p className="pipeline-model-note">本预设：S1 = 3，P2P 交接 = 1，S2 = {secondStage} 个时间单位。两个图共用同一刻度；空白表示本资源未执行任务，包含启动与排空。</p>
    <div className="pipeline-timeline-grid">
      <StageTimeline tasks={serial.tasks} total={serial.total} scale={scale} overlap={false} />
      <StageTimeline tasks={pipeline.tasks} total={pipeline.total} scale={scale} overlap />
    </div>
    <div className="pipeline-stage-results" aria-live="polite" aria-atomic="true">
      <div><span>逐微批串行完成</span><strong>{serial.total} <small>时间单位</small></strong></div>
      <div><span>阶段流水完成</span><strong>{pipeline.total} <small>时间单位</small></strong></div>
    </div>
    <p className="pipeline-model-note">教学模型，非硬件实测；本局部不计主机准备和结果回收。</p>
    <details className="pipeline-card-details"><summary>模型假设与对照条件</summary><p>S1 计算、P2P 链路、S2 计算是三项独立资源；同一资源一次只处理一个微批。固定 A/B 两批，前后工作量、每批形状和任务次序相同；假设激活缓冲足够，消息匹配并按序完成。</p><p>S1 在本图中是给定耗时的整体；算子图另有局部参数，两图数值不能拼成整链加速比。</p></details>
    {children && <footer className="pipeline-card-evidence">{children}</footer>}
  </section>;
}
