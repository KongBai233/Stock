import apiClient from './index';
import { toCamelCase } from './utils';

const BASE = '/api/v1/screening/sequoia/candidates';

export type CandidateStatus = 'active' | 'ignored';
export type SequoiaCandidate = {
  id: number;
  runDate: string;
  code: string;
  name: string;
  strategy: string;
  score: number | null;
  reason: string;
  source: string;
  ignored: boolean;
};
export type SequoiaCandidatePage = { items: SequoiaCandidate[]; hasMore: boolean };
export type SequoiaReview = {
  anchorDate: string | null;
  outcomes: { days: number; targetDate: string | null; returnPct: number | null; pendingReason: string | null }[];
};
export type ImportResult = { imported: number; duplicates: number };

export const sequoiaCandidatesApi = {
  async list(status: CandidateStatus, offset: number, signal?: AbortSignal): Promise<SequoiaCandidatePage> {
    const { data } = await apiClient.get<Record<string, unknown>>(BASE, { params: { status, offset }, signal });
    return toCamelCase<SequoiaCandidatePage>(data);
  },
  async upload(file: File): Promise<ImportResult> {
    const body = new FormData();
    body.append('file', file);
    const { data } = await apiClient.post<ImportResult>(`${BASE}/import`, body, {
      headers: { 'Content-Type': undefined },
    });
    return data;
  },
  async setIgnored(id: number, ignored: boolean): Promise<void> {
    await apiClient.patch(`${BASE}/${id}`, { ignored });
  },
  async review(id: number): Promise<SequoiaReview> {
    const { data } = await apiClient.get<Record<string, unknown>>(`${BASE}/${id}/review`);
    return toCamelCase<SequoiaReview>(data);
  },
};
