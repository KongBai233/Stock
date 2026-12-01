export type ConsensusStatus =
  | 'created'
  | 'collecting'
  | 'judging'
  | 'complete'
  | 'incomplete'
  | 'judge_failed'
  | 'blocked';

export interface ConsensusResultItem {
  runId: number;
  status: 'complete' | 'incomplete' | 'judge_failed' | 'blocked';
  direction?: 'bullish' | 'neutral' | 'bearish' | 'avoid' | null;
  confidence?: number | null;
  agreement: string[];
  dissent: string[];
  strongestDissent?: string | null;
  invalidationConditions: string[];
  nextChecks: string[];
  evidencePackHash: string;
}

export interface EvidenceQualityItem {
  evidencePackHash: string;
  asOf: string;
  qualityStatus: string;
  overallScore?: number | null;
  level?: string | null;
  limitations: string[];
  warnings: string[];
  staleFields: string[];
  fallbackFields: string[];
  conflicts: string[];
}

export interface ModelOpinionItem {
  anonymousLabel?: 'A' | 'B' | 'C' | null;
  status: string;
  stance?: 'bullish' | 'neutral' | 'bearish' | 'avoid' | null;
  confidence?: number | null;
  horizon?: string | null;
  thesis: string[];
  evidenceRefs: string[];
  risks: string[];
  invalidationConditions: string[];
  nextChecks: string[];
  providerId?: string | null;
  modelName?: string | null;
  backendName?: string | null;
  usage: Record<string, number>;
  estimatedCostCny: string;
  actualCostCny?: string | null;
  latencyMs?: number | null;
  errorCode?: string | null;
}

export interface ConsensusDecisionAuditItem {
  guardrailState: string;
  guardrailReasons: string[];
  judgeStatus: string;
  judgeProviderId?: string | null;
  judgeModel?: string | null;
  judgeBackend?: string | null;
  usage: Record<string, number>;
  estimatedCostCny: string;
  actualCostCny?: string | null;
  latencyMs?: number | null;
  errorCode?: string | null;
}

export interface ConsensusRunSummary {
  id: number;
  evidencePackHash: string;
  subjectMarket: 'cn' | 'hk';
  subjectSymbol: string;
  analysisMode: 'light' | 'close_deep' | 'event';
  status: ConsensusStatus;
  requiredCount: number;
  opinionCount: number;
  estimatedCostCny: string;
  actualCostCny?: string | null;
  errorSummary?: string | null;
  startedAt: string;
  finishedAt?: string | null;
}

export interface ConsensusRunDetail extends ConsensusRunSummary {
  evidence: EvidenceQualityItem;
  opinions: ModelOpinionItem[];
  result?: ConsensusResultItem | null;
  decisionAudit?: ConsensusDecisionAuditItem | null;
}

export interface ConsensusRunListResponse {
  items: ConsensusRunSummary[];
  total: number;
  page: number;
  pageSize: number;
}

export interface ConsensusRunListQuery {
  subjectMarket?: 'cn' | 'hk';
  subjectSymbol?: string;
  status?: ConsensusStatus;
  page?: number;
  pageSize?: number;
}
