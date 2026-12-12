import { ArrowRight, ChevronRight } from "lucide-react";
import { useState } from "react";
import { formatPrStateBadge, type AclGraphCard } from "./aclgraph-analysis";

type FlowStep = { title: string; detail: string };
type FigureWork<Stage extends string> = {
  cardId: string;
  label: string;
  stages: readonly Stage[];
};

export type ReplayStage = "value" | "binding" | "range" | "ready";

export const replayWorks: readonly FigureWork<ReplayStage>[] = [
  {
    "cardId": "pr-vllm-ascend-22156",
    "label": "Ascend #22156",
    "stages": [
      "range"
    ]
  },
  {
    "cardId": "paper-yang2026polygraph",
    "label": "PolyGraph",
    "stages": [
      "range"
    ]
  },
  {
    "cardId": "paper-ghosh2026grace",
    "label": "GraCE",
    "stages": [
      "value"
    ]
  },
  {
    "cardId": "pr-vllm-ascend-21191",
    "label": "Ascend #21191",
    "stages": [
      "value"
    ]
  },
  {
    "cardId": "pr-vllm-52440",
    "label": "vLLM #52440",
    "stages": [
      "binding"
    ]
  },
  {
    "cardId": "paper-zhang2026moonbright",
    "label": "MoonBright",
    "stages": [
      "binding"
    ]
  },
  {
    "cardId": "pr-vllm-67181",
    "label": "vLLM #67181",
    "stages": [
      "ready"
    ]
  },
  {
    "cardId": "paper-jin2026eventtensor",
    "label": "Event Tensor",
    "stages": [
      "ready"
    ]
  }
];

export function AclGraphFigureEvidence<Stage extends string>({ stage, works, cards, openCard }: {
  stage: Stage;
  works: readonly FigureWork<Stage>[];
  cards: readonly AclGraphCard[];
  openCard: (card: AclGraphCard) => void;
}) {
  const matching = works.filter(work => work.stages.includes(stage) && cards.some(card => card.id === work.cardId));
  const [selectedId, setSelectedId] = useState("");
  const selected = matching.find(work => work.cardId === selectedId) ?? matching[0];
  if (!selected) return null;
  const card = cards.find(item => item.id === selected.cardId)!;
  const flow: FlowStep[] = [
    { title: "场景", detail: card.kind === "paper" ? "question" in card.problem ? card.problem.question : card.problem.scenario : card.problem },
    { title: "机制", detail: card.kind === "paper" ? card.method.keyIdea : card.optimization },
    { title: "作者报告", detail: card.kind === "paper" ? card.effectsAndLimits.performanceSummary : card.effectsAndLimits.resultSummary },
  ];

  return <div className="acl-figure-evidence">
    <div className="acl-figure-evidence-bar">
      <strong>这一步的论文与 PR</strong>
      <div className="acl-figure-source-switch" role="group" aria-label="切换图中的论文或 PR">
        {matching.map(work => <button key={work.cardId} type="button" aria-pressed={selected === work} onClick={() => setSelectedId(work.cardId)}>
          {work.label}
        </button>)}
      </div>
      {card && <button className="acl-figure-source-detail" type="button" aria-haspopup="dialog" aria-label={`打开 ${selected.label} 证据详情`} onClick={() => openCard(card)}>
        {card.kind === "pr" && <span>{formatPrStateBadge(card.state).label}</span>}
        证据详情 <ChevronRight size={14} aria-hidden="true" />
      </button>}
    </div>
    <div aria-live="polite"><p>机制示意（非同条件实验快照）；{card.effectsAndLimits.experimentalConditions}</p>
      <ol className="acl-figure-evidence-flow" aria-label={`${selected.label} 的机制`}>
        {flow.map(({ title, detail }, index) => <li key={title}>
          <small>{["原场景", "做法", "结果"][index]}</small>
          <strong>{title}</strong>
          <p>{detail}</p>
          {index < flow.length - 1 && <ArrowRight className="acl-figure-evidence-arrow" size={16} aria-hidden="true" />}
        </li>)}
      </ol>
      <p className="acl-figure-boundary"><strong>证据边界</strong><span>{card.effectsAndLimits.limitations}</span></p>
    </div>
  </div>;
}
