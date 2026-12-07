import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import PipelineStageExperiment from "./PipelineStageExperiment";
import PipelineForwardOverview from "./PipelineForwardOverview";
import { PipelineGlossary, PipelineTutorials, PipelineRelatedMaterials } from "./PipelineReorderingReading";
import {
  PIPELINE_CATEGORIES, PIPELINE_SCOPE, PIPELINE_REFERENCES, PIPELINE_PROBLEMS, PIPELINE_PATH, pipelineStats,
  buildOperatorPipelineSchedule, pipelineCategoryHref, pipelineCardHref, pipelineScenarios,
  type PipelineScenario, type PipelineCategory, type OperatorPipelineTask,
} from "./pipeline-reordering";

function ChapterHeading({ id, eyebrow, title, description }: { id: string; eyebrow: string; title: string; description?: string }) {
  return <header className="pipeline-guide-card-header">
    <p className="pipeline-eyebrow">{eyebrow}</p>
    <h2 id={id}>{title}</h2>
    {description && <p className="pipeline-chapter-intro">{description}</p>}
  </header>;
}


function OperatorTimeline({ overlap, compute, communication, penalty, scale }: { overlap: boolean; compute: number; communication: number; penalty: number; scale: number }) {
  const schedule = buildOperatorPipelineSchedule(compute, communication, overlap, penalty);
  return <figure className="pipeline-timeline">
    <figcaption><div><span>{overlap ? "交错两个就绪微批" : "每批完成后再执行下一批"}</span><h4>{overlap ? "算子间重叠" : "逐微批串行"}</h4></div><strong>{schedule.total}<small> 时间单位</small></strong></figcaption>
    <div className="pipeline-chart-scroll" role="region" tabIndex={0} aria-label={(overlap ? "算子间重叠" : "算子间串行") + "时间线，可横向滚动"}>
      <div className="pipeline-chart pipeline-operator-chart">
        <div className="pipeline-chart-axis"><span>同一刻度</span><div>{[0, 1, 2, 3, 4].map(i => <span key={i} style={{ left: i * 25 + "%" }}>{Number((scale * i / 4).toFixed(1))}</span>)}</div></div>
        {(["compute", "communication"] as const).map(lane => <div className="pipeline-chart-row" key={lane}>
          <span className="pipeline-lane-label">{lane === "compute" ? "计算流" : "组内 K"}</span><div className="pipeline-track">
            {schedule.tasks.filter(task => task.lane === lane).map((task: OperatorPipelineTask) => <span key={task.id}
              className={"pipeline-task pipeline-task-" + lane + " pipeline-batch-" + task.batch.toLowerCase()}
              style={{ left: task.start / scale * 100 + "%", width: (task.end - task.start) / scale * 100 + "%" }}
              title={task.operation + "(" + task.batch + ")：" + task.start + "–" + task.end}
            >{task.operation}{task.batch}</span>)}
          </div>
        </div>)}
      </div>
    </div>
    <p className="pipeline-chart-caption">{overlap ? "计算流依次执行 C1(A)、C1(B)、C2(A)、C2(B)；通信流保持 K(A)、K(B)。C2 仍等本批 K 完成。" : "同一微批按 C1 → K → C2 执行，全部完成后才开始另一批。"}</p>
  </figure>;
}

export function PipelineOverlapExperiment({ heading }: { heading?: ReactNode } = {}) {
  const [scenario, setScenario] = useState<PipelineScenario>("balanced");
  const [communication, setCommunication] = useState<number>(pipelineScenarios.balanced.communication);
  const config = pipelineScenarios[scenario];
  const serial = buildOperatorPipelineSchedule(config.compute, communication, false);
  const overlap = buildOperatorPipelineSchedule(config.compute, communication, true, config.penalty);
  const saved = serial.total - overlap.total;
  const scale = Math.max(serial.total, overlap.total);
  function selectScenario(next: PipelineScenario) { setScenario(next); setCommunication(pipelineScenarios[next].communication); }
  return <section className="pipeline-experiment" aria-label={heading ? "算子间流水局部对照" : undefined} aria-labelledby={heading ? undefined : "pipeline-operator-experiment-title"}>
    {heading ?? <><header className="pipeline-section-heading"><div><p className="pipeline-eyebrow">局部对照 · 放大 S1 内部的已有操作</p><h3 id="pipeline-operator-experiment-title">通信 A 时，B 的独立计算能先执行吗？</h3></div></header>
      <p className="pipeline-card-lead">只放大 S1 中一个参与设备的既有操作。这里的 K 是阶段内集合通信，与前面阶段间的 P2P 交接不同。</p></>}
    <dl className="pipeline-card-notes">
      <div><dt>本批的数据依赖</dt><dd>C1 产生待通信数据，K 完成后，C2 才能消费结果：C1 → K → C2。</dd></div>
      <div><dt>两批能怎样交错</dt><dd>B 的输入已就绪，C1(B) 不依赖 K(A)，可先执行；C2 仍等本批 K，通信次序保持 A → B。</dd></div>
    </dl>
    <div className="pipeline-scenario-tabs" role="group" aria-label="选择算子间流水场景">{(Object.keys(pipelineScenarios) as PipelineScenario[]).map(key => <button key={key} type="button" aria-pressed={scenario === key} onClick={() => selectScenario(key)}>{pipelineScenarios[key].label}</button>)}</div>
    <div className="pipeline-experiment-control"><label htmlFor="pipeline-communication">每个微批的组内通信耗时</label><input id="pipeline-communication" type="range" min={1} max={8} value={communication} onChange={event => setCommunication(Number(event.target.value))} /><output htmlFor="pipeline-communication">{communication} 时间单位</output></div>
    <p className="pipeline-model-note">本预设每批 C1 = {config.compute}，K = {communication}，C2 = 1。{config.penalty > 0 ? "仅在实际重叠的 C1(B) 上增加 " + config.penalty + " 个教学时间单位，以表示争用；其余操作耗时不变。" : "前后各操作的服务时间不变，只调整它们开始的时机。"}</p>
    <div className="pipeline-timeline-grid"><OperatorTimeline overlap={false} compute={config.compute} communication={communication} penalty={0} scale={scale} /><OperatorTimeline overlap compute={config.compute} communication={communication} penalty={config.penalty} scale={scale} /></div>
    <div className={"pipeline-result" + (saved < 0 ? " pipeline-result-regression" : "")} aria-live="polite" aria-atomic="true">
      <strong>{saved > 0 ? "局部示意节省 " + saved : saved < 0 ? "局部示意回退 " + -saved : "本次局部重叠没有净收益"}{saved !== 0 && " 个时间单位"}</strong>
      <p>完工取两批最后一个 C2 完成的时刻。{saved < 0 ? "提前开始带来的收益被并发降速抵消。" : "只缩短本局部的等待，不代表整条推理链按同样比例加速。"}</p>
    </div>
    <p className="pipeline-model-note">教学模型，非硬件实测；阶段对照与算子对照分别计时，不能拼成整链加速比。</p>
    <details className="pipeline-card-details"><summary>模型假设与适用范围</summary>
      <p>其余参与方执行对应的集合通信，所有参与方保持 K(A)、K(B) 的匹配顺序；同一计算流不并发执行 C1(B) 与 C2(A)。</p>
      <p>固定两个微批、两条资源流和既有算子；不模拟核内调度、融合、拆批开销或真实并发性能。阶段图另以给定服务时间观察 S1 整体，两处局部参数不能拼成整链加速比。</p>
    </details>
    <footer className="pipeline-card-evidence"><span>材料对照</span><Link to={pipelineCardHref("microbatch", "paper-zhu2025nanoflow")}>NanoFlow · 微批重叠</Link><Link to={pipelineCardHref("resource-order", "paper-chen2025opara")}>Opara · 发射顺序</Link><Link to={pipelineCardHref("resource-order", "paper-zuo2025cloudmatrix384")}>CloudMatrix384 · 双流与信号</Link><p className="pipeline-card-source-note">分别对应微批交错、操作顺序与完成信号；CloudMatrix384 的系统性能不能归因于单项流水机制。</p></footer>
  </section>;
}

function HostDeviceFigure({ heading }: { heading: ReactNode }) {
  return <figure className="pipeline-host-collaboration" aria-label="同一前向中主机准备 B 与设备执行 A 的交叠示意">
    <figcaption className="pipeline-card-heading">{heading}</figcaption>
    <div className="pipeline-host-moments">
      <div><strong>主机准备</strong><span>准备并提交 A</span><span>A 执行时准备 B</span><span>独立缓冲中提交 B</span><span>确认两批结果可读</span></div>
      <div><strong>设备与传输</strong><span>等 H2D(A) 完成</span><span>推进 A 的计算</span><span>等 H2D(B) 完成后消费 B</span><span>本例 D2H 完成后主机读取</span></div>
    </div>
    <dl className="pipeline-card-notes">
      <div><dt>数据什么时候可用</dt><dd>H2D（主机到设备）完成后才能消费输入；D2H（设备到主机）完成后，主机才能读取结果。</dd></div>
      <div><dt>缓冲什么时候能复用</dt><dd>A 的源缓冲保留至 H2D(A) 完成；准备 B 使用独立缓冲，不能提前覆盖 A。</dd></div>
    </dl>
    <p className="pipeline-model-note">本图表示事件顺序与可交叠的工作，格宽不表示耗时。</p>
    <details className="pipeline-card-details"><summary>异步搬运的实现条件</summary>
      <p>非阻塞提交只表示主机可以继续推进；实际搬运重叠还取决于页锁定内存、独立流、拷贝资源和运行时能力。</p>
      <p>索引源在主机才有对应 H2D；阶段间激活仍从 S1 直接交给 S2。若只回收完成事件，则等对应事件确认；读取主机端结果仍须等 D2H 完成。这里不改变请求选批或优先级，也不提前消费下一词元尚未生成的采样结果。</p>
    </details>
    <footer className="pipeline-card-evidence"><span>工程对照</span><Link to={pipelineCardHref("host-device", "pr-vllm-64145")}>#64145 · 在途深度</Link><Link to={pipelineCardHref("host-buffer", "pr-vllm-66052")}>#66052 · 缓冲寿命</Link><p className="pipeline-card-source-note">前者展示增加在途深度以供给工作；后者修复相邻步的缓冲竞态，本图只引用其寿命约束，不作为 A/B 实测。</p></footer>
  </figure>;
}

function ChapterReading({ category, next }: { category: PipelineCategory; next?: { to: string; label: string } }) {
  return <div className="pipeline-chapter-reading"><div className="pipeline-reading-links"><Link to={pipelineCategoryHref(category.id, "analysis")}>查看专题剖析</Link>{next && <Link to={next.to}>{next.label} →</Link>}</div><div className="pipeline-reading-resources"><PipelineGlossary category={category} /><PipelineTutorials category={category} /></div></div>;
}

export default function PipelineReorderingGuide() {
  const [cross, host, operator] = PIPELINE_CATEGORIES;
  return <div className="pipeline-guide pipeline-continuous-guide" aria-label="流水线优化完整导引">
    <section id="pipeline-overview" className="pipeline-guide-chapter pipeline-guide-chapter-overview" aria-labelledby="pipeline-overview-title">
      <PipelineForwardOverview />
    </section>

    <section id="pipeline-cross-device" className="pipeline-guide-chapter" aria-labelledby="pipeline-cross-device-title">
      <PipelineStageExperiment heading={<ChapterHeading id="pipeline-cross-device-title" eyebrow="展开总览：S1 → P2P → S2" title="跨设备阶段流水：S2 什么时候能接手 A？" description="先把总览里的每个阶段视为整体，单独比较串行交接与阶段交叠。S1、S2 使用不同设备组，S2 仍需等本批 P2P 完成；阶段内的算子交错在后文展开。" />}>
        <span>工程对照</span><Link to={pipelineCardHref("distributed", "pr-vllm-66465")}>#66465 · 真实行与接收约定</Link><p className="pipeline-card-source-note">将真实传输行与接收端图容量分开，处理“交什么、接到哪里”；这是正确性案例，不证明图中性能收益。</p>
      </PipelineStageExperiment>
      <ChapterReading category={cross} next={{ to: pipelineCategoryHref(host.id, "guide"), label: "接着看主机如何供给" }} />
    </section>

    <section id="pipeline-host-device" className="pipeline-guide-chapter" aria-labelledby="pipeline-host-device-title">
      <HostDeviceFigure heading={<ChapterHeading id="pipeline-host-device-title" eyebrow="展开总览：主机入口与结果回收" title="主机与设备协同流水：A 执行时，B 能先准备什么？" description="沿总览回到主机入口。阶段能够交叠，设备仍可能等输入；A 执行时，主机可准备 B 的索引和命令。两批输入已知且独立。" />} />
      <ChapterReading category={host} next={{ to: pipelineCategoryHref(operator.id, "guide"), label: "继续展开 S1 内部操作" }} />
    </section>

    <section id="pipeline-operator" className="pipeline-guide-chapter" aria-labelledby="pipeline-operator-title">
      <PipelineOverlapExperiment heading={<ChapterHeading id="pipeline-operator-title" eyebrow="展开总览：S1 的计算流与组内 K" title="设备内算子间流水：通信期间，哪些工作可以推进？" description="总览的虚线框展开同一个 S1。下面只看一个参与设备的既有计算与通信；K 是阶段内集合通信，P2P 则负责阶段间激活交接。" />} />
      <ChapterReading category={operator} next={{ to: "?section=combination", label: "回到整体看组合" }} />
    </section>

    <section id="pipeline-combination" className="pipeline-guide-chapter" aria-labelledby="pipeline-combination-title">
      <div className="pipeline-guide-card pipeline-combination-card">
        <ChapterHeading id="pipeline-combination-title" eyebrow="回到同一条执行链" title="局部提前，最后一个结果就能更早可读吗？" description="回看总览中的剩余等待：B 的激活虽然已经交到 S2，S2 仍可能在计算 A。提前完成上游工作，不一定让下游立即开始。" />
        <dl className="pipeline-card-notes">
          <div><dt>比较同一个终点</dt><dd>从开始准备输入，到 A/B 两批结果均可读；同时看各处等待、输出正确性、尾延迟与缓冲峰值。</dd></div>
          <div><dt>固定同一组条件</dt><dd>保持请求、两批形状、并行方案、精度和算子实现相同；并发争用、同步和额外缓冲也计入代价。</dd></div>
        </dl>
        <p className="pipeline-model-note">总览是无刻度的交叠示意；上面两处局部对照分别计时，不能把它们的节省值拼成整链加速比。</p>
        <footer className="pipeline-card-evidence"><Link to="?section=overview">回看完整总览图 →</Link></footer>
      </div>
    </section>

    <section id="pipeline-materials" className="pipeline-guide-chapter" aria-labelledby="pipeline-materials-title">
      <div className="pipeline-guide-card pipeline-material-card">
        <ChapterHeading id="pipeline-materials-title" eyebrow="沿问题阅读材料" title="从完整执行链进入具体问题" description="同一处等待可能同时涉及输入供给、阶段交接和算子执行；专题剖析按具体问题展开。" />
        <div className="pipeline-analysis-entries">{PIPELINE_PROBLEMS.map(problem => <Link key={problem.id} to={PIPELINE_PATH + "?view=analysis&problem=" + problem.id}>{problem.shortTitle}</Link>)}</div>
        <p className="pipeline-material-count">{pipelineStats.problems} 个问题 · {pipelineStats.papers} 篇论文 · {pipelineStats.prs} 条 PR</p>
        <details className="pipeline-card-details"><summary>材料口径与专题边界</summary><p>导引沿同一执行链展开，剖析按具体问题查看。主机协同工程案例和 {PIPELINE_REFERENCES.length} 份边界参考单列，不计入本轮剖析统计；材料按相关性补充，不设固定数量。</p><p>{PIPELINE_SCOPE.boundary}</p><p>原卡片的设计与实验完整保留，本页只引用当前问题所需部分。</p><Link to="/topics/aclgraph">阅读 ACL Graph 专题</Link></details>
        <PipelineRelatedMaterials category={cross} />
      </div>
    </section>
  </div>;
}
