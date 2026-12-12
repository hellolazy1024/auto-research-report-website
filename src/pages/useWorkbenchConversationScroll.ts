import { useLayoutEffect, useRef, type UIEvent } from "react";
import type { AgentWorkspaceState } from "./workbench-agent-state";

function entryById(history: HTMLElement, attribute: string, id: string) {
  return Array.from(history.querySelectorAll<HTMLElement>(`[${attribute}]`)).find(element => element.getAttribute(attribute) === id) ?? null;
}

export function useWorkbenchConversationScroll(state: AgentWorkspaceState, hidden?: boolean) {
  const historyRef = useRef<HTMLDivElement>(null);
  const previousState = useRef(state);
  const followedElement = useRef<HTMLElement | null>(null);
  const followUpdates = useRef(true);
  const followedTurnId = useRef<string | null>(null);
  useLayoutEffect(() => {
    const previous = previousState.current;
    previousState.current = state;
    const history = historyRef.current;
    if (!history || hidden) return;
    if (state.activeSessionId !== previous.activeSessionId) {
      followedElement.current = null;
      followedTurnId.current = null;
      followUpdates.current = true;
      return;
    }

    let target: HTMLElement | null = null;
    const turn = state.activeTurn;
    const draftOpened = state.localDraftResearchCard && state.localDraftResearchCard !== previous.localDraftResearchCard;
    const newTurn = turn && turn.turnId !== previous.activeTurn?.turnId;
    const message = state.sessionDetail?.messages.at(-1);
    const submitted = newTurn && previous.sessionDetail && message?.role === "user" && message.turnId === turn.turnId
      && message.messageId !== previous.sessionDetail.messages.at(-1)?.messageId;
    if (submitted) followedTurnId.current = turn.turnId;
    const failure = state.pendingFailures !== previous.pendingFailures
      && Object.values(state.pendingFailures).find(item => item !== previous.pendingFailures[item.key]);
    if (failure) {
      target = entryById(history, "data-failure-key", failure.key);
    } else if (draftOpened) {
      target = history.querySelector(".wb-agent-research-confirmation:last-child");
    } else if (turn && turn !== previous.activeTurn && followedTurnId.current === turn.turnId) {
      // A saved status is rendered alongside the user message even when the live block is empty.
      const live = history.querySelector<HTMLElement>(".wb-agent-live-turn");
      target = live?.lastElementChild as HTMLElement | null;
      target ??= entryById(history, "data-turn-id", turn.turnId);
      target ??= history.querySelector<HTMLElement>(".wb-agent-messages")?.lastElementChild as HTMLElement | null;
    }
    if (!target && state.researchCards !== previous.researchCards) {
      const priorCards = new Map(previous.researchCards.map(card => [card.callId, card]));
      const changed = state.researchCards.filter(card => {
        const prior = priorCards.get(card.callId);
        if (!prior) return card.status === "pending_confirmation" || !!previous.localDraftResearchCard || !!turn;
        return followedElement.current?.dataset.callId === card.callId
          && (prior.status !== card.status || prior.progressPhase !== card.progressPhase
            || prior.stage !== card.stage || prior.jobStatus !== card.jobStatus);
      }).at(-1);
      if (changed) target = entryById(history, "data-call-id", changed.callId);
    }
    if (!target) return;
    followedElement.current = target;
    if (submitted || draftOpened || failure) followUpdates.current = true;
    if (!followUpdates.current) return;
    const viewport = history.getBoundingClientRect(), item = target.getBoundingClientRect();
    // Align the bottom of tall forms so the confirmation action stays within this pane.
    if (item.bottom > viewport.bottom || item.height > viewport.height) history.scrollTop += item.bottom - viewport.bottom;
    else if (item.top < viewport.top) history.scrollTop += item.top - viewport.top;
  }, [state, hidden]);

  function onHistoryScroll(event: UIEvent<HTMLDivElement>) {
    const history = event.currentTarget, target = followedElement.current;
    if (!target || !history.contains(target)) return;
    const viewport = history.getBoundingClientRect(), bottom = target.getBoundingClientRect().bottom;
    followUpdates.current = bottom >= viewport.top && bottom <= viewport.bottom + 32;
  }
  return { historyRef, onHistoryScroll };
}
