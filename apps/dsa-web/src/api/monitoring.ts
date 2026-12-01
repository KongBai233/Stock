import apiClient from './index';
import { toCamelCase } from './utils';
import type {
  MonitoringRunDueResponse,
  MonitoringRunListResponse,
  MonitoringStatusResponse,
} from '../types/monitoring';

export const monitoringApi = {
  async getStatus(): Promise<MonitoringStatusResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/monitoring/status');
    return toCamelCase<MonitoringStatusResponse>(response.data);
  },

  async listRuns(limit = 100): Promise<MonitoringRunListResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/monitoring/runs', {
      params: { limit },
    });
    return toCamelCase<MonitoringRunListResponse>(response.data);
  },

  async runDue(): Promise<MonitoringRunDueResponse> {
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/monitoring/run-due');
    return toCamelCase<MonitoringRunDueResponse>(response.data);
  },
};
