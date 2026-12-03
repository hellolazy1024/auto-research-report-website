export const agentStyles: string;
export interface LiveFixture {
  origin: string; version: number; tableCount?: number; sqliteVersion?: string;
  studyId: string; reports: string[]; reportVersions: Record<string, string>;
  sessionId: string; memoryId: string; users: Record<string, string>;
  viewerStudyId: string; viewerSession: string; viewerMemories: string[];
}
export interface LiveServers {
  v3: LiveFixture; v4: LiveFixture;
  close(): Promise<void>;
  verifyMemoryErased(owner: string, memoryId: string, sentinel: string): Promise<void>;
}
export function resolvePythonExecutable(): string;
export function startPhase2cLiveServer(nativeFetch: typeof fetch, options?: {
  pythonExecutable?: string; version?: 3 | 4; tempRoot?: string; startupTimeoutMs?: number;
}): Promise<{ fixture: LiveFixture; root: string; close(): Promise<void> }>;
export function startLiveServers(nativeFetch: typeof fetch): Promise<LiveServers>;
