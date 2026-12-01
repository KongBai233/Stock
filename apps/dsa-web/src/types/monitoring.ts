import type { MarketPhaseSummary } from './analysis';

export interface MonitoringRunItem {
  id: number;
  lane: string;
  market: string;
  target: string;
  scheduledSlot: string;
  status: string;
  startedAt: string;
  finishedAt?: string | null;
  evidencePackId?: number | null;
  consensusRunId?: number | null;
  diagnostics: Record<string, unknown>;
}

export interface MonitoringCursorItem {
  jobKey: string;
  lastScheduledSlot?: string | null;
  lastStartedAt?: string | null;
  lastSuccessAt?: string | null;
  lastError?: string | null;
  updatedAt: string;
}

export interface MonitoringStatusResponse {
  marketSessions?: MarketPhaseSummary[];
  enabled: boolean;
  cursors: MonitoringCursorItem[];
  runCounts: Record<string, number>;
  alertStates: { total: number; active: number; normal: number };
  outbox: Record<'total' | 'pending' | 'processing' | 'retry' | 'sent' | 'deadLetter', number>;
}

export interface MonitoringRunListResponse {
  items: MonitoringRunItem[];
  total: number;
}

export interface MonitoringRunDueResponse {
  runs: Array<Record<string, unknown>>;
}
