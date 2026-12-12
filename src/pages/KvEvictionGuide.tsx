import { useEffect, useState } from "react";
import { ArrowDown, ArrowLeft, ArrowRight, Pause, Play, RotateCcw } from "lucide-react";
import { Link } from "react-router-dom";
import { KV_EVICTION_SOURCES as source } from "./kv-eviction-data";

type Engine = "vllm" | "sglang";
type Scenario = "prefill" | "decode";
type Block = "active" | "prefix" | "empty" | "new";
type Slot = { owner: string; kind: Block };

const engineLabels = { vllm: "vLLM", sglang: "SGLang" };
const blockLabels = { active: "运行中引用", prefix: "可驱逐前缀", empty: "空闲", new: "本轮新分配" };
const scenarioLabels = { prefill: "新请求准备 Prefill", decode: "运行中请求准备下一轮 Decode" };
const stepLabels = ["进入调度", "检查容量", "分配决策", "执行结果"];
const lastStep = stepLabels.length - 1;

function simulate(engine: Engine, scenario: Scenario, free: number, prefix: number) {
  const prefill = scenario === "prefill";
  const sglang = engine === "sglang";
  const needed = prefill ? 3 : 2;
  const available = free + prefix;
  const waiting = prefill && available < needed;
  const displaced = !prefill && available < needed;
  const runnable = waiting ? 0 : displaced ? 1 : needed;
  const evicted = waiting ? 0 : sglang
    ? Math.min(prefix, Math.max(0, needed - free))
    : Math.max(0, runnable - free);

  const original: Slot[] = [
    { owner: "A", kind: "active" }, { owner: "A", kind: "active" },
    { owner: "B", kind: "active" }, { owner: "B", kind: "active" },
    ...Array.from({ length: prefix }, () => ({ owner: "P", kind: "prefix" } as const)),
    ...Array.from({ length: free }, () => ({ owner: "·", kind: "empty" } as const)),
    ...Array.from({ length: 8 - free - prefix }, () => ({ owner: "其他", kind: "active" } as const)),
  ];
  const prefixSlots = original.flatMap((slot, index) => slot.kind === "prefix" ? [index] : []).slice(0, evicted);
  const emptySlots = original.flatMap((slot, index) => slot.kind === "empty" ? [index] : []);
  const releasedSlots = displaced ? [2, 3] : [];
  // For this example vLLM first schedules A and considers B last. The slots
  // discarded for SGLang's batch-wide check can exceed the final batch demand.
  const assigned = [...emptySlots, ...prefixSlots, ...releasedSlots].slice(0, runnable);
  const reclaimed = original.map((slot, index): Slot => prefixSlots.includes(index) || releasedSlots.includes(index)
    ? { owner: "·", kind: "empty" } : slot);
  const allocated = reclaimed.map((slot, index): Slot => {
    const assignment = assigned.indexOf(index);
    if (assignment < 0) return slot;
    return { owner: prefill ? "C" : assignment === 0 ? "A" : "B", kind: "new" };
  });

  const action = displaced ? (sglang ? "回撤 B" : "抢占 B") : waiting ? "C 留在等待队列" : evicted ? "驱逐闲置前缀" : "使用空闲空间";
  const prefixAction = sglang ? `先从前缀树驱逐 ${evicted} 格，再分配空出的槽位。` : `分配时从空闲块队列取块，移除 ${evicted} 格旧前缀的哈希映射。`;
  const decision = waiting ? `本例的准入预算未通过，C 继续排队。运行中的 A、B 保留已有 KV。`
    : displaced ? (sglang
      ? `${evicted ? `容量检查先驱逐 ${evicted} 格前缀，` : "没有可驱逐前缀，"}整批仍放不下。回撤 B 后，重查只剩 A 的批次。`
      : `${available ? "A 先拿到槽位，随后 B 分配失败。" : "A 的下一步分配失败。"}调度器抢占队尾的 B 并释放其 KV 引用。`)
      : evicted ? prefixAction : "已有足够空闲空间，旧前缀继续保留供后续命中。";

  return [
    { label: prefill ? "请求进入等待队列" : "运行批次继续推进", detail: prefill
      ? "C 到达后先入队。开始计算前，调度器要为它做前缀匹配与准入判断。"
      : "A、B 都在生成。两者的下一轮都跨过页边界，各自需要一个新槽位。", slots: original },
    { label: "估算下一步 KV", detail: prefill
      ? `C 的 Prefill 需要 ${needed} 格。当前有 ${free} 格空闲和 ${prefix} 格可驱逐前缀，共 ${available} 格可用。`
      : `A、B 共需 ${needed} 格，当前有 ${available} 格可用。${sglang ? "SGLang 按批次检查容量。" : "vLLM 逐个为运行请求分配。"}`, slots: original },
    { label: action, detail: decision, slots: sglang ? reclaimed : allocated },
    { label: waiting ? "等待后续调度" : "提交模型计算", detail: waiting
      ? "这一轮没有 C 的 prefill。等容量释放后，再发起准入与分配。"
      : displaced ? "A 继续 Decode，B 重新排队。B 恢复时可以重用仍可命中的前缀，缺失部分需要重算。"
      : prefill ? "C 取得本轮所需 KV 槽位，开始 Prefill。若未来请求还需要已经驱逐的前缀，就要重新计算。"
      : "A、B 拿到新槽位并一起进入下一轮 Decode。", slots: allocated },
  ];
}

function EvictionFlow() {
  const [engine, setEngine] = useState<Engine>("vllm");
  const [scenario, setScenario] = useState<Scenario>("prefill");
  const [free, setFree] = useState(1);
  const [prefix, setPrefix] = useState(2);
  const [step, setStep] = useState(0);
  const [playing, setPlaying] = useState(false);
  const frames = simulate(engine, scenario, free, prefix);
  const frame = frames[step];
  const previousSlots = frames[step - 1]?.slots;
  const changes = frame.slots.map((slot, index) => {
    const previous = previousSlots?.[index];
    return previous && (previous.kind !== slot.kind || previous.owner !== slot.owner) ? previous : undefined;
  });
  const evictedCount = changes.filter(slot => slot?.kind === "prefix").length;
  const releasedCount = changes.filter(slot => slot?.kind === "active").length;
  const assignedCount = frame.slots.filter((slot, index) => changes[index] && slot.kind === "new").length;

  function seek(index: number) {
    setPlaying(false);
    setStep(index);
  }

  function selectScenario(next: Scenario) {
    if (next === scenario) return;
    setScenario(next);
    setFree(next === "prefill" ? 1 : 0);
    setPrefix(next === "prefill" ? 2 : 1);
    seek(0);
  }

  useEffect(() => {
    if (!playing || step >= lastStep) return;
    const timer = window.setTimeout(() => {
      setStep(step + 1);
      if (step + 1 === lastStep) setPlaying(false);
    }, 4200);
    return () => window.clearTimeout(timer);
  }, [playing, step]);

  return <section className="kv-replay" aria-labelledby="kv-replay-heading">
    <header className="kv-replay-heading">
      <h2 id="kv-replay-heading">KV 槽位怎么腾出来？</h2>
      <p>选择场景和引擎，再点「下一步」查看槽位变化。</p>
    </header>
    <div className="kv-lab">
      <div className="kv-controls">
        <fieldset><legend>触发场景</legend>
          {(Object.keys(scenarioLabels) as Scenario[]).map(value => <button type="button" key={value} aria-pressed={scenario === value} onClick={() => selectScenario(value)}>{scenarioLabels[value]}</button>)}
        </fieldset>
        <fieldset><legend>调度实现</legend><div className="kv-engine-options">
          {(Object.keys(engineLabels) as Engine[]).map(value => <button type="button" key={value} aria-pressed={engine === value} onClick={() => { setEngine(value); seek(0); }}>{engineLabels[value]}</button>)}
        </div></fieldset>
        <fieldset>
          <legend>初始容量</legend>
          <label className="kv-slider"><span>空闲 <strong>{free} 格</strong></span><input type="range" min={0} max={4} value={free} onChange={event => { setFree(event.currentTarget.valueAsNumber); seek(0); }} /></label>
          <label className="kv-slider"><span>可驱逐前缀 <strong>{prefix} 格</strong></span><input type="range" min={0} max={4} value={prefix} onChange={event => { setPrefix(event.currentTarget.valueAsNumber); seek(0); }} /></label>
        </fieldset>
      </div>
      <div className="kv-stage">
        <ol className="kv-steps" aria-label="调度步骤">
          {stepLabels.map((label, index) => <li key={label}>
            <button type="button" aria-current={index === step ? "step" : undefined} onClick={() => seek(index)}>
              <span className="kv-step-number">{index + 1}</span>{label}
            </button>
          </li>)}
        </ol>
        <div className="kv-transport" role="group" aria-label="播放控制">
          <button type="button" onClick={() => seek(0)} aria-label="回到开头" title="回到开头"><RotateCcw size={16} aria-hidden="true" /></button>
          <button type="button" disabled={step === 0} onClick={() => seek(step - 1)}><ArrowLeft size={16} aria-hidden="true" /> 上一步</button>
          <button type="button" className="kv-play" onClick={() => { if (step === lastStep) setStep(0); setPlaying(!playing); }}>
            {playing ? <Pause size={16} aria-hidden="true" /> : <Play size={16} aria-hidden="true" />}{playing ? "暂停" : step === lastStep ? "重播" : "播放"}
          </button>
          <button type="button" disabled={step === lastStep} onClick={() => seek(step + 1)}>下一步 <ArrowRight size={16} aria-hidden="true" /></button>
        </div>
        <div className="kv-step-detail" role="status" aria-atomic="true">
          <h3>{frame.label}</h3><p>{frame.detail}</p>
        </div>
        <figure className="kv-pool">
          <figcaption>GPU KV 缓存池</figcaption>
          <ol className="kv-slots" aria-label="当前 KV 槽位">
            {frame.slots.map((slot, index) => <li key={index} data-kind={slot.kind} data-changed={changes[index] ? "true" : undefined}
              aria-label={`槽位 ${index + 1}，${blockLabels[slot.kind]}${slot.kind === "empty" ? "" : `，${slot.owner}`}${changes[index] ? "，本步变化" : ""}`}>
              <span aria-hidden="true">{slot.owner}</span>
            </li>)}
          </ol>
          <ul className="kv-legend" aria-label="槽位图例">
            {(Object.keys(blockLabels) as Block[]).map(kind => <li key={kind}><i data-kind={kind} aria-hidden="true" />{blockLabels[kind]}</li>)}
          </ul>
          <div className="kv-slot-changes" aria-live="polite" aria-atomic="true">
            {evictedCount + assignedCount + releasedCount > 0 ? <>
              <strong>本步变化</strong>
              {evictedCount > 0 && <span>驱逐 {evictedCount} 格前缀</span>}
              {releasedCount > 0 && <span>回收 B 的 {releasedCount} 格</span>}
              {assignedCount > 0 && <span>分配 {assignedCount} 格</span>}
            </> : <span>{step === 0 ? `初始状态 · ${free} 格空闲 · ${prefix} 格可驱逐` : "本步槽位不变"}</span>}
          </div>
        </figure>
      </div>
    </div>
    <p className="kv-demo-note">粗边框标出本步变化。图中 B 独占两格，暂停后两格都能用于本轮分配。如果其中一格仍被 A 引用，暂停 B 只能腾出一格。共享格要等最后一个引用解除后才可回收，在被重新分配前仍可能命中。</p>
  </section>;
}

export default function KvEvictionGuide() {
  return <div className="kv-guide">
    <section className="kv-answer" aria-labelledby="kv-when">
      <h2 id="kv-when">KV 驱逐发生在什么时候？</h2>
      <p>模型每处理一个 token，都会算出注意力所需的键（K）和值（V）。KV 缓存保存这些中间结果，让后续生成能读取已处理的历史，省去重算。Prefill 先处理输入并建立缓存。Decode 逐轮生成，每处理一个新 token 就追加相应的 KV。</p>
      <p>例如，两个请求都附上同一份报告，只在末尾提出不同问题。开头相同的内容叫共享前缀，命中缓存后，两个请求可以共用这段 KV。只要还有运行请求在使用，缓存块就需要保留。图中每一格代表一份可分配的 KV 容量，实际引擎按块或页管理这些空间。</p>
      <p className="kv-answer-lead">准备 Prefill 或下一轮 Decode 时，都可能驱逐闲置前缀。</p>
      <p>新请求到达后先入队。调度器选中它执行 Prefill 时，才会尝试分配 KV 空间。正在生成的请求用完当前页的空间时，也可能为下一轮 Decode 申请新页。</p>
      <div className="kv-answer-grid">
        <div><h3>驱逐前缀缓存</h3><p>回收当前没有运行请求在用的缓存。后续请求再次用到这段前缀时，如果找不到可复用的副本，就需要重算缺失的 KV。</p></div>
        <div><h3>抢占或回撤请求</h3><p>空间仍不足时，调度器可能暂停运行请求并释放它的 KV 引用。普通请求恢复时重新匹配可用前缀，并补算缺失的历史。</p></div>
      </div>
    </section>
    <EvictionFlow />
    <section className="topic-card kv-engine-notes" aria-labelledby="kv-engine-heading">
      <h2 id="kv-engine-heading">两个引擎在哪一步做决定？</h2>
      <div className="kv-engine-grid">
        <article><h3>vLLM</h3>
          <ol><li><strong>准入新请求。</strong> 调度等待队列时匹配前缀，检查输入和本轮容量。常规等待分支分配失败会停止该轮的等待队列准入。</li>
          <li><strong>分配 GPU 块。</strong> 无引用且带前缀哈希的块也在空闲队列。分配取到这样的块时才移除旧哈希。被命中的空闲前缀会增加引用并移出队列。</li>
          <li><strong>推进运行请求。</strong> 运行分支若分配失败，可以抢占运行请求并释放其块引用；被抢占者重新排队。</li></ol>
          <div className="topic-section-links"><a href={source.vllmArrival}>请求入队 ↗</a><a href={source.vllmWaiting}>等待分支 ↗</a><a href={source.vllmPool}>块池分配 ↗</a><a href={source.vllmTouch}>前缀引用 ↗</a><a href={source.vllmPreempt}>抢占与归队 ↗</a></div>
        </article>
        <article><h3>SGLang</h3>
          <ol><li><strong>准入新请求。</strong> Prefill 先过预算判定；通过后，扩展分配路径在需要时从前缀缓存腾空间，再向分配器取槽位。</li>
          <li><strong>检查下一轮 Decode。</strong> 常规路径估算下一步新增容量，容量检查会按需要驱逐前缀。页内余量足够时，新增 token 未必需要分配新页。</li>
          <li><strong>回撤运行请求。</strong> 容量检查仍失败时可触发 <code>retract_decode()</code>，释放选中请求的 KV，缩小批次后复查，再为剩余请求准备 Decode。</li></ol>
          <div className="topic-section-links"><a href={source.sglangArrival}>请求入队 ↗</a><a href={source.sglangAdmission}>Prefill 准入 ↗</a><a href={source.sglangExtend}>扩展分配 ↗</a><a href={source.sglangCapacity}>Decode 容量检查 ↗</a><a href={source.sglangRetract}>回撤逻辑 ↗</a></div>
        </article>
      </div>
      <p className="kv-scope">源码核对于 2026 年 12 月 6 日，覆盖单实例、启用前缀缓存的常规 GPU 路径。优先级抢占、滑窗回收、分层卸载和 P/D 分离有各自的条件。开启异步调度时，为下一轮准备空间可以和前一轮 GPU 计算重叠。</p>
      <div className="topic-section-links"><a href={source.vllmCommit}>vLLM e634a0d ↗</a><a href={source.sglangCommit}>SGLang 5bd6a3d ↗</a></div>
    </section>
    <div className="kv-guide-links"><Link to="?view=analysis">进入专题剖析 <ArrowDown size={16} aria-hidden="true" /></Link></div>
  </div>;
}
