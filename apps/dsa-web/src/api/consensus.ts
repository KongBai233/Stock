import apiClient from './index';
import { toCamelCase } from './utils';
import type {
  ConsensusRunDetail,
  ConsensusRunListQuery,
  ConsensusRunListResponse,
} from '../types/consensus';

function listParams(query: ConsensusRunListQuery): Record<string, string | number> {
  const params: Record<string, string | number> = {};
  if (query.subjectMarket) params.subject_market = query.subjectMarket;
  if (query.subjectSymbol) params.subject_symbol = query.subjectSymbol;
  if (query.status) params.status = query.status;
  if (query.page !== undefined) params.page = query.page;
  if (query.pageSize !== undefined) params.page_size = query.pageSize;
  return params;
}

export const consensusApi = {
  async listRuns(query: ConsensusRunListQuery = {}): Promise<ConsensusRunListResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/consensus/runs', {
      params: listParams(query),
    });
    return toCamelCase<ConsensusRunListResponse>(response.data);
  },

  async getRun(runId: number, revealAudit = false): Promise<ConsensusRunDetail> {
    const response = await apiClient.get<Record<string, unknown>>(`/api/v1/consensus/runs/${runId}`, {
      params: { reveal_audit: revealAudit },
    });
    return toCamelCase<ConsensusRunDetail>(response.data);
  },
};
