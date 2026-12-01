export interface PaperAccount {
  id: number;
  name: string;
  market: string;
  baseCurrency: string;
  sourceAccountId: number | null;
  snapshotDate: string;
}

export interface PaperProposal {
  proposalId: string;
  symbol: string;
  side: 'buy' | 'sell';
  quantity: number;
  limitPrice: number;
  expiresAt: string;
  status: string;
  reasonCodes?: string[];
}

export interface PaperProposalInput {
  account_id: number;
  proposal_id: string;
  market: string;
  symbol: string;
  side: string;
  quantity: number;
  limit_price: number;
  consensus_run_id: number;
  evidence_pack_hash: string;
  expires_at: string;
}

export interface PaperRiskPreview {
  allowed: boolean;
  reasons: { code: string; message: string }[];
  worstCaseCny: string | null;
}

export interface PaperOrder {
  orderId: string;
  proposalId: string;
  status: string;
  submittedAt: string;
  expiresAt: string;
}

export interface PaperFill {
  fillId: string;
  orderId: string;
  price: number;
  quantity: number;
  fees: number;
  taxes: number;
}

export interface PaperSafety {
  mode: string | null;
  killSwitch: boolean | null;
}

export interface PaperFeeProfile {
  effectiveDate: string;
  versionHash: string;
}

export interface PaperReport {
  id: number;
  asOf: string;
  passed: boolean;
  qualifyingCounts: Record<string, number>;
  ruleResults: Record<string, { passed: boolean; status: string; reason: string }>;
}
