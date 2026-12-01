import apiClient from './index';
import { getParsedApiError } from './error';
import { toCamelCase } from './utils';
import type {
  PaperAccount, PaperFeeProfile, PaperFill, PaperOrder, PaperProposal, PaperProposalInput,
  PaperReport, PaperRiskPreview, PaperSafety,
} from '../types/paperTrading';

const base = '/api/v1/paper';

async function get<T>(path: string, accountId?: number): Promise<T> {
  const response = await apiClient.get(base + path, { params: { account_id: accountId } });
  return toCamelCase<T>(response.data);
}

async function maybeGet<T>(path: string, accountId?: number): Promise<T | null> {
  try {
    return await get<T>(path, accountId);
  } catch (error) {
    if (getParsedApiError(error).status === 404) return null;
    throw error;
  }
}

async function post<T>(path: string, data: object): Promise<T> {
  const response = await apiClient.post(base + path, data);
  return toCamelCase<T>(response.data);
}

export const paperTradingApi = {
  accounts: async () => (await get<{ accounts: PaperAccount[] }>('/accounts')).accounts,
  createAccount: (sourceId: number, asOf: string) => post<{ accountId: number }>('/accounts', {
    source_account_id: sourceId, as_of: asOf,
  }),
  proposals: async (id: number) => (await get<{ proposals: PaperProposal[] }>('/proposals', id)).proposals,
  createProposal: (data: PaperProposalInput) => post<{ proposalId: string }>('/proposals', data),
  preview: (id: string) => get<PaperRiskPreview>(`/proposals/${encodeURIComponent(id)}/preview`),
  submit: (id: string) => post<{ status: 'submitted' | 'rejected'; reasonCodes?: string[] }>(
    `/proposals/${encodeURIComponent(id)}/submit`, { confirm_paper: true },
  ),
  orders: async (id: number) => (await get<{ orders: PaperOrder[] }>('/orders', id)).orders,
  fills: async (id: number) => (await get<{ fills: PaperFill[] }>('/fills', id)).fills,
  match: async (id: number) => (await post<{ orders: { orderId: string; status: string }[] }>(
    '/run-match', { account_id: id },
  )).orders,
  cancel: (id: number, orderId: string) => post(`/orders/${encodeURIComponent(orderId)}/cancel`, { account_id: id }),
  feeProfile: (id: number) => maybeGet<PaperFeeProfile>(`/accounts/${id}/fee-profile`),
  safety: async (id?: number) => (await get<{ state: PaperSafety | null }>('/safety', id)).state,
  changeSafety: (id: number | undefined, action: 'halt' | 'reset' | 'initialize' | 'enable_validation' | 'engage_kill_switch' | 'release_kill_switch', reason: string) => {
    if (action === 'halt' || action === 'reset') return post(`/safety/${action}`, { account_id: id, reason });
    return post('/safety', { account_id: id, action, reason });
  },
  report: (id: number) => maybeGet<PaperReport>('/acceptance-reports', id),
  generateReport: (id: number) => post<PaperReport>('/acceptance-reports', { account_id: id }),
};
