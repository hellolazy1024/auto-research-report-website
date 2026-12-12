import { ArrowUpRight } from "lucide-react";
import { AclGraphBadge, isAclGraphVenueRedundant } from "./AclGraphCardModal";
import { ASCEND_APPLICABILITY_BADGES, READ_DEPTH_BADGES, VLLM_STATUS_BADGES, formatRepositoryLabel, formatPrStateBadge, getVenueBadge, type AclGraphCard } from "./aclgraph-analysis";

export default function SummaryCard({ card, summary = card.summaryLine, compact = false, generalTopic = false, onOpen }: { card: AclGraphCard; summary?: string; compact?: boolean; generalTopic?: boolean; onOpen: () => void }) {
  const venueBadge = card.kind === "paper" ? getVenueBadge(card.venueTier, card.venueName) : null;
  return <button type="button" className={`acl-summary-card acl-summary-${card.kind}`} data-card-id={card.id} onClick={event => { event.currentTarget.focus({ preventScroll: true }); onOpen(); }} aria-haspopup="dialog">
    <span className="acl-summary-meta">
      <span className={`acl-badge acl-tone-${card.kind === "paper" ? "blue" : "teal"}`}>{card.kind === "paper" ? "论文" : "PR"}</span>
      {card.kind === "paper" ? <>
        <AclGraphBadge badge={venueBadge} />
        {!isAclGraphVenueRedundant(card.venueOrYear, venueBadge?.label) && <span className="acl-badge acl-tone-gray">{card.venueOrYear}</span>}
        <AclGraphBadge badge={READ_DEPTH_BADGES[card.readDepth]} />
      </> : <>
        <span className="acl-summary-repository">{formatRepositoryLabel(card.repository)} #{card.number}</span>
        {generalTopic ? <><AclGraphBadge badge={formatPrStateBadge(card.state, card.mergedAt)} /><span className="acl-badge acl-tone-gray">{card.hardwareDependency}</span></> : <>
          <AclGraphBadge badge={card.state === "closed" ? formatPrStateBadge(card.state) : VLLM_STATUS_BADGES[card.vllmStatus]} />
          <AclGraphBadge badge={ASCEND_APPLICABILITY_BADGES[card.ascendApplicability]} />
        </>}
      </>}
    </span>
    <span className="acl-summary-title">{card.kind === "paper" ? card.title : card.displayTitle}</span>
    {!compact && (card.kind === "paper" ? <span className="acl-summary-authors">{card.authors.slice(0, 3).join("、")}{card.authors.length > 3 ? " 等" : ""}</span>
      : card.title.trim() !== card.displayTitle.trim() && <span className="acl-summary-orig" lang="en">{card.title}</span>)}
    <p className="acl-summary-hook">{summary}</p>
    <span className="acl-summary-open"><span>点击打开完整分析</span><ArrowUpRight size={14} aria-hidden="true" /></span>
  </button>;
}
