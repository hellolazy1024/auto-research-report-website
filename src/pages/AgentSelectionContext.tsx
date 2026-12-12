import { createContext, useContext, type ReactNode } from "react";
import type { StructuredReferenceChip } from "./workbench-agent-contracts";

export interface AgentSelectionDraft { id: string; reference: StructuredReferenceChip; quote: string; }
export interface AgentSelectionBridge {
  openSelection: (reference: StructuredReferenceChip, quote: string) => void;
}
const Context = createContext<AgentSelectionBridge | null>(null);
export const useAgentSelection = () => useContext(Context);
export function AgentSelectionProvider({ value, children }: { value: AgentSelectionBridge | null; children: ReactNode }) {
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
