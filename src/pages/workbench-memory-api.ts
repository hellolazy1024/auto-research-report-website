import { AgentHttpClient, agentPathId, agentQuery } from "./workbench-agent-api";
import {
  AgentApiError, type MemoryClientLike, type MemoryListParams, type AgentMemoryListPage,
  type AgentMemoryItem, type AgentMemoryPatchInput, type MemoryMode, type SessionMemoryModeResult,
} from "./workbench-agent-contracts";

export class WorkbenchMemoryApi extends AgentHttpClient implements MemoryClientLike {
  getMemory(memoryId: string, signal?: AbortSignal): Promise<AgentMemoryItem> {
    return this.request(`/api/agent/memories/${agentPathId(memoryId)}`, { signal });
  }
  listMemories(params: MemoryListParams = {}, signal?: AbortSignal): Promise<AgentMemoryListPage> {
    if (params.studyId !== undefined && params.projectId !== undefined) {
      throw new AgentApiError("Supply studyId or projectId, not both.", "validation_failed", 422, { dispatched: false });
    }
    const { status, studyId, projectId, limit, offset, q, kind } = params;
    return this.request(`/api/agent/memories${agentQuery({ status, study_id: studyId, project_id: projectId, limit, offset, q, kind })}`, { signal });
  }
  confirmMemory(memoryId: string, signal?: AbortSignal): Promise<AgentMemoryItem> {
    return this.request(`/api/agent/memories/${agentPathId(memoryId)}/confirm`, { method: "POST", signal });
  }
  editMemory(memoryId: string, input: AgentMemoryPatchInput, signal?: AbortSignal): Promise<AgentMemoryItem> {
    const { body, version, confirm, memoryType } = input;
    return this.request(`/api/agent/memories/${agentPathId(memoryId)}`, { method: "PATCH", signal, body: {
      body, version, ...(confirm !== undefined ? { confirm } : {}), ...(memoryType !== undefined ? { memoryType } : {}),
    } });
  }
  rejectMemory(memoryId: string, signal?: AbortSignal): Promise<AgentMemoryItem> {
    return this.request(`/api/agent/memories/${agentPathId(memoryId)}/reject`, { method: "POST", signal });
  }
  undoMemory(memoryId: string, signal?: AbortSignal): Promise<AgentMemoryItem> {
    return this.request(`/api/agent/memories/${agentPathId(memoryId)}/undo`, { method: "POST", signal });
  }
  deleteMemory(memoryId: string, signal?: AbortSignal): Promise<AgentMemoryItem> {
    return this.request(`/api/agent/memories/${agentPathId(memoryId)}`, { method: "DELETE", signal });
  }
  setSessionMemoryMode(sessionId: string, input: { memoryMode: MemoryMode; consentVersion?: string | null }, signal?: AbortSignal): Promise<SessionMemoryModeResult> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/memory-mode`, { method: "PATCH", body: input, signal });
  }
}
