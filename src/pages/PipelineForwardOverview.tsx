import { Link } from "react-router-dom";
import overviewImage from "../assets/pipeline-forward/overview.svg";
import portraitImage from "../assets/pipeline-forward/flow-portrait.svg";
import landscapeImage from "../assets/pipeline-forward/flow-landscape.svg";
import { pipelineCategoryHref } from "./pipeline-reordering";

type ExecutionLane = {
  label: string;
  focus?: boolean;
  blocks: { label: string; batch: "a" | "b"; left: number; width: number }[];
  events?: { label: string; left: number }[];
};

// Drawing positions from the design's shared execution strip, not time parameters.
const executionLanes: ExecutionLane[] = [
  { label: "主机准备 / 提交", blocks: [
    { label: "A 输入", batch: "a", left: 0, width: 9.23077 },
    { label: "B 输入", batch: "b", left: 14.35897, width: 8.20513 },
  ] },
  { label: "H2D 输入搬运", blocks: [
    { label: "A", batch: "a", left: 9.23077, width: 5.12821 },
    { label: "B", batch: "b", left: 22.56410, width: 3.07692 },
  ] },
  { label: "S1 · 计算流", focus: true, blocks: [
    { label: "C1 A", batch: "a", left: 14.35897, width: 12.30769 },
    { label: "C1 B", batch: "b", left: 26.66667, width: 13.33333 },
    { label: "C2 A", batch: "a", left: 40, width: 6.15385 },
    { label: "C2 B", batch: "b", left: 50.76923, width: 6.15385 },
  ] },
  { label: "S1 · 组内 K", focus: true, blocks: [
    { label: "K A", batch: "a", left: 26.66667, width: 10.76923 },
    { label: "K B", batch: "b", left: 40, width: 10.76923 },
  ] },
  { label: "P2P 激活交接", blocks: [
    { label: "A", batch: "a", left: 46.15385, width: 6.15385 },
    { label: "B", batch: "b", left: 56.92308, width: 6.15385 },
  ] },
  { label: "S2 · 计算流", blocks: [
    { label: "S2 A", batch: "a", left: 52.30769, width: 16.92308 },
    { label: "S2 B", batch: "b", left: 69.23077, width: 16.92308 },
  ] },
  { label: "D2H 与主机读取", blocks: [
    { label: "A", batch: "a", left: 69.23077, width: 5.64103 },
    { label: "B", batch: "b", left: 86.15385, width: 5.64103 },
  ], events: [{ label: "A 可读", left: 75.48718 }, { label: "B 可读", left: 92.41026 }] },
];

export default function PipelineForwardOverview() {
  return <figure className="pipeline-forward-overview" aria-labelledby="pipeline-overview-title">
    <figcaption className="pipeline-forward-heading">
      <p className="pipeline-eyebrow">同一条执行链 · 减少衔接等待</p>
      <h2 id="pipeline-overview-title">一次前向中的流水协同</h2>
      <p>A/B 是两个已选、独立的微批。先看每批数据交给谁，再看它们怎样交叠推进。</p>
    </figcaption>
    <img className="pipeline-forward-complete" src={landscapeImage} width={1200} height={520}
      alt="一次前向的数据流：主机与设备协同覆盖输入和回收，跨设备阶段流水连接 S1、P2P、S2，设备内算子间流水展开 S1 的 C1、K、C2。" />
    <div className="pipeline-forward-compact">
      <img className="pipeline-forward-portrait" src={portraitImage} width={320} height={1048}
        alt="同一数据链上的三处流水：主机准备，经 H2D 到 S1 的 C1、K、C2，再经 P2P 到 S2，D2H 完成后由主机读取。嵌套框表示观察范围。" />

    </div>
    <details className="pipeline-forward-execution">
      <summary id="pipeline-forward-execution-title">同一执行怎样交叠推进</summary>
      <div className="pipeline-forward-execution-content">
        <p>共用一条无刻度执行带，只表达先后与交叠，条宽不表示时长。可横向查看，左侧轨道名称固定。</p>
        <div className="pipeline-forward-scroll" role="region" tabIndex={0} aria-label="同一次前向的七条执行轨道，可横向滚动">
          <div className="pipeline-forward-strip">
            <div className="pipeline-forward-direction">共用推进方向 → 无时间刻度；虚线标记同一 S1 的展开</div>
            {executionLanes.map(lane => <div className={"pipeline-forward-row" + (lane.focus ? " pipeline-forward-focus" : "")} key={lane.label}>
              <div className="pipeline-forward-lane-label">{lane.label}</div>
              <div className="pipeline-forward-lane">
                {lane.blocks.map(block => <span key={block.label} className={"pipeline-forward-bar pipeline-forward-batch-" + block.batch}
                  style={{ left: block.left + "%", width: block.width + "%" }}>{block.label}</span>)}
                {lane.events?.map(event => <span className="pipeline-forward-event" key={event.label} style={{ left: event.left + "%" }}><span aria-hidden="true">◆ </span>{event.label}</span>)}
              </div>
            </div>)}
          </div>
        </div>
        <div className="pipeline-forward-legend"><span><i className="pipeline-batch-chip-a">A</i> 微批 A</span><span><i className="pipeline-batch-chip-b">B</i> 微批 B（条纹）</span><span>实线箭头：数据依赖</span><span>虚线框：展开同一 S1</span></div>
        <ul className="pipeline-forward-points">
          <li>A 执行时，主机准备并提交 B；设备仍要等本批输入真正就绪。</li>
          <li>K(A) 与已就绪的 C1(B) 可交叠；C2 仍须等本批 K 完成和计算流空闲。</li>
          <li>本批 P2P 完成后，S2 才能接手；S2(A) 可与 S1(B) 的后段交叠。</li>
        </ul>
        <p className="pipeline-forward-remaining">仍会等待：B 的激活已到时，S2 若仍在算 A，B 仍需等。</p>
        <p>终点是 A/B 两批结果均可读。重叠需依赖、缓冲和资源允许，局部收益不能直接相加。</p>
        <p className="pipeline-forward-teaching">教学示意，非硬件实测；不提供整链加速数字。</p>
      </div>
    </details>
    <div className="pipeline-forward-reading">
      <details className="pipeline-forward-details"><summary>文字阅读与图示条件</summary>
        <p>A/B 分别处理本轮已知、互相独立的输入，模型阶段、设备分组和算子实现已经确定。S1、S2 使用不同设备组；本例输入或索引源在主机，结果需要回到主机。</p>
        <p>每批均沿主机准备与提交 → H2D → S1 → P2P → S2 → D2H → 主机读取推进。H2D 是主机到设备，D2H 是设备到主机；P2P 直接把阶段激活从 S1 交给 S2。</p>
        <p>S1 中，C1 产生待通信数据，组内集合通信 K 完成后，C2 才能消费结果。图只展开一个参与设备的既有操作；其余参与方保持 K(A)、K(B) 的匹配顺序。K 与阶段间 P2P 不同。</p>
        <p>A 的源缓冲保留至 H2D(A) 完成，B 使用独立源缓冲。实际搬运和计算是否能重叠，还取决于页锁定内存、流、拷贝资源及运行时能力；阶段激活缓冲也须允许交叠。</p>
        <p>图在本轮两批结果均可读时结束，不表示完整回复已经生成；B 不使用 A 尚未生成的下一词元结果。请求选批、优先级、部署与并行方案选择、算子内部优化和融合不在本图范围。</p>
      </details>
      <nav className="pipeline-forward-nav" aria-label="完整导引阅读位置">
        <span>沿同一条链继续展开</span>
        <Link to={pipelineCategoryHref("cross-device", "guide")}>跨设备阶段流水</Link>
        <Link to={pipelineCategoryHref("host-device", "guide")}>主机与设备协同流水</Link>
        <Link to={pipelineCategoryHref("operator", "guide")}>设备内算子间流水</Link>
        <Link to="?section=combination">回到整体</Link>
      </nav>
      <a className="pipeline-forward-full-link" href={overviewImage} target="_blank" rel="noreferrer">查看完整总览图 ↗</a>
    </div>
  </figure>;
}
