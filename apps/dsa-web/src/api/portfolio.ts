import apiClient from './index';
import { toCamelCase } from './utils';
import type { TaskAccepted } from '../types/analysis';
import type {
  PortfolioAccountItem,
  PortfolioAccountCreateRequest,
  PortfolioAccountListResponse,
  PortfolioCashLedgerCreateRequest,
  PortfolioCashLedgerListResponse,
  PortfolioBrokerProfileItem,
  PortfolioBrokerProfileUpsertRequest,
  PortfolioCorporateActionCreateRequest,
  PortfolioCorporateActionListResponse,
  PortfolioCostMethod,
  PortfolioDeleteResponse,
  PortfolioEventCreatedResponse,
  PortfolioFxRefreshResponse,
  PortfolioImportBrokerListResponse,
  PortfolioImportBatchCommitResponse,
  PortfolioImportBatchDetail,
  PortfolioImportBatchListResponse,
  PortfolioImportBatchStatus,
  PortfolioImportCommitResponse,
  PortfolioImportParseResponse,
  PortfolioInstrumentItem,
  PortfolioInstrumentUpsertRequest,
  PortfolioLedgerEventType,
  PortfolioLedgerMarket,
  PortfolioOpeningCashCreateRequest,
  PortfolioOpeningCashItem,
  PortfolioOpeningCashListResponse,
  PortfolioOpeningPositionCreateRequest,
  PortfolioOpeningPositionItem,
  PortfolioOpeningPositionListResponse,
  PortfolioPerformanceResponse,
  PortfolioPositionAnalysisRequest,
  PortfolioReconciliationCreateRequest,
  PortfolioReconciliationItem,
  PortfolioReconciliationListResponse,
  PortfolioReversalResponse,
  PortfolioRiskResponse,
  PortfolioSnapshotResponse,
  PortfolioStrategyProfileItem,
  PortfolioStrategyProfileUpsertRequest,
  PortfolioTradeCreateRequest,
  PortfolioTradeListResponse,
} from '../types/portfolio';

type SnapshotQuery = {
  accountId?: number;
  asOf?: string;
  costMethod?: PortfolioCostMethod;
  includeRealtime?: boolean;
  includePaper?: boolean;
};

type FxRefreshQuery = {
  accountId?: number;
  asOf?: string;
};

type EventQuery = {
  accountId?: number;
  dateFrom?: string;
  dateTo?: string;
  page?: number;
  pageSize?: number;
};

type TradeListQuery = EventQuery & {
  symbol?: string;
  side?: 'buy' | 'sell';
};

type CashListQuery = EventQuery & {
  direction?: 'in' | 'out';
};

type CorporateListQuery = EventQuery & {
  symbol?: string;
  actionType?: 'cash_dividend' | 'split_adjustment';
};

type ImportBatchListQuery = {
  accountId?: number;
  status?: PortfolioImportBatchStatus;
  page?: number;
  pageSize?: number;
};

type ReconciliationListQuery = {
  page?: number;
  pageSize?: number;
};

type PerformanceQuery = {
  fromDate: string;
  toDate: string;
  costMethod?: PortfolioCostMethod;
};

function buildSnapshotParams(query: SnapshotQuery): Record<string, string | number> {
  const params: Record<string, string | number> = {};
  if (query.accountId != null) {
    params.account_id = query.accountId;
  }
  if (query.asOf) {
    params.as_of = query.asOf;
  }
  if (query.costMethod) {
    params.cost_method = query.costMethod;
  }
  if (query.includeRealtime !== undefined) {
    params.include_realtime = query.includeRealtime ? 'true' : 'false';
  }
  if (query.includePaper !== undefined) {
    params.include_paper = query.includePaper ? 'true' : 'false';
  }
  return params;
}

function buildFxRefreshParams(query: FxRefreshQuery): Record<string, string | number> {
  const params: Record<string, string | number> = {};
  if (query.accountId != null) {
    params.account_id = query.accountId;
  }
  if (query.asOf) {
    params.as_of = query.asOf;
  }
  return params;
}

function buildEventParams(query: EventQuery): Record<string, string | number> {
  const params: Record<string, string | number> = {};
  if (query.accountId != null) {
    params.account_id = query.accountId;
  }
  if (query.dateFrom) {
    params.date_from = query.dateFrom;
  }
  if (query.dateTo) {
    params.date_to = query.dateTo;
  }
  if (query.page != null) {
    params.page = query.page;
  }
  if (query.pageSize != null) {
    params.page_size = query.pageSize;
  }
  return params;
}

export const portfolioApi = {
  async getAccounts(includeInactive = false): Promise<PortfolioAccountListResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/accounts', {
      params: { include_inactive: includeInactive },
    });
    return toCamelCase<PortfolioAccountListResponse>(response.data);
  },

  async createAccount(payload: PortfolioAccountCreateRequest): Promise<PortfolioAccountItem> {
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/accounts', {
      name: payload.name,
      broker: payload.broker,
      market: payload.market,
      base_currency: payload.baseCurrency,
      owner_id: payload.ownerId,
    });
    return toCamelCase<PortfolioAccountItem>(response.data);
  },

  async deleteAccount(accountId: number): Promise<PortfolioDeleteResponse> {
    const response = await apiClient.delete<Record<string, unknown>>(`/api/v1/portfolio/accounts/${accountId}`);
    return toCamelCase<PortfolioDeleteResponse>(response.data);
  },

  async reverseEvent(
    accountId: number,
    eventType: PortfolioLedgerEventType,
    eventId: number,
    reason: string,
  ): Promise<PortfolioReversalResponse> {
    const response = await apiClient.post<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/events/${eventType}/${eventId}/reversals`,
      { reason },
    );
    return toCamelCase<PortfolioReversalResponse>(response.data);
  },

  async upsertInstrument(
    market: PortfolioLedgerMarket,
    symbol: string,
    payload: PortfolioInstrumentUpsertRequest,
  ): Promise<PortfolioInstrumentItem> {
    const response = await apiClient.put<Record<string, unknown>>(
      `/api/v1/portfolio/instruments/${market}/${encodeURIComponent(symbol)}`,
      {
        asset_type: payload.assetType,
        currency: payload.currency,
        lot_size: payload.lotSize,
        name: payload.name,
        metadata: payload.metadata ?? {},
      },
    );
    return toCamelCase<PortfolioInstrumentItem>(response.data);
  },

  async getInstrument(market: PortfolioLedgerMarket, symbol: string): Promise<PortfolioInstrumentItem> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/instruments/${market}/${encodeURIComponent(symbol)}`,
    );
    return toCamelCase<PortfolioInstrumentItem>(response.data);
  },

  async createOpeningPosition(
    accountId: number,
    payload: PortfolioOpeningPositionCreateRequest,
  ): Promise<PortfolioOpeningPositionItem> {
    const response = await apiClient.post<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/opening-positions`,
      {
        market: payload.market,
        symbol: payload.symbol,
        effective_date: payload.effectiveDate,
        quantity: payload.quantity,
        unit_cost: payload.unitCost,
        broker_unit_cost: payload.brokerUnitCost,
      },
    );
    return toCamelCase<PortfolioOpeningPositionItem>(response.data);
  },

  async listOpeningPositions(accountId: number): Promise<PortfolioOpeningPositionListResponse> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/opening-positions`,
    );
    return toCamelCase<PortfolioOpeningPositionListResponse>(response.data);
  },

  async createOpeningCash(
    accountId: number,
    payload: PortfolioOpeningCashCreateRequest,
  ): Promise<PortfolioOpeningCashItem> {
    const response = await apiClient.post<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/opening-cash`,
      {
        currency: payload.currency,
        effective_date: payload.effectiveDate,
        amount: payload.amount,
      },
    );
    return toCamelCase<PortfolioOpeningCashItem>(response.data);
  },

  async listOpeningCash(accountId: number): Promise<PortfolioOpeningCashListResponse> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/opening-cash`,
    );
    return toCamelCase<PortfolioOpeningCashListResponse>(response.data);
  },

  async upsertStrategyProfile(
    accountId: number,
    payload: PortfolioStrategyProfileUpsertRequest,
  ): Promise<PortfolioStrategyProfileItem> {
    const response = await apiClient.put<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/strategy-profile`,
      {
        objective: payload.objective,
        horizon: payload.horizon,
        risk_level: payload.riskLevel,
        max_position_weight: payload.maxPositionWeight,
        notes: payload.notes,
      },
    );
    return toCamelCase<PortfolioStrategyProfileItem>(response.data);
  },

  async getStrategyProfile(accountId: number): Promise<PortfolioStrategyProfileItem> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/strategy-profile`,
    );
    return toCamelCase<PortfolioStrategyProfileItem>(response.data);
  },

  async upsertBrokerProfile(
    accountId: number,
    payload: PortfolioBrokerProfileUpsertRequest,
  ): Promise<PortfolioBrokerProfileItem> {
    const response = await apiClient.put<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/broker-profile`,
      {
        broker: payload.broker,
        hk_channel: payload.hkChannel,
        evidence: payload.evidence,
      },
    );
    return toCamelCase<PortfolioBrokerProfileItem>(response.data);
  },

  async getBrokerProfile(accountId: number): Promise<PortfolioBrokerProfileItem> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/broker-profile`,
    );
    return toCamelCase<PortfolioBrokerProfileItem>(response.data);
  },

  async getSnapshot(query: SnapshotQuery = {}): Promise<PortfolioSnapshotResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/snapshot', {
      params: buildSnapshotParams(query),
    });
    return toCamelCase<PortfolioSnapshotResponse>(response.data);
  },

  async analyzePosition(symbol: string, payload: PortfolioPositionAnalysisRequest = {}): Promise<TaskAccepted> {
    const response = await apiClient.post<Record<string, unknown>>(
      `/api/v1/portfolio/positions/${encodeURIComponent(symbol)}/analysis`,
      {
        account_id: payload.accountId,
        analysis_phase: payload.analysisPhase ?? 'auto',
        force: payload.force ?? false,
      },
    );
    return toCamelCase<TaskAccepted>(response.data);
  },

  async getRisk(query: SnapshotQuery = {}): Promise<PortfolioRiskResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/risk', {
      params: buildSnapshotParams(query),
    });
    return toCamelCase<PortfolioRiskResponse>(response.data);
  },

  async refreshFx(query: FxRefreshQuery = {}): Promise<PortfolioFxRefreshResponse> {
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/fx/refresh', undefined, {
      params: buildFxRefreshParams(query),
    });
    return toCamelCase<PortfolioFxRefreshResponse>(response.data);
  },

  async createTrade(payload: PortfolioTradeCreateRequest): Promise<PortfolioEventCreatedResponse> {
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/trades', {
      account_id: payload.accountId,
      symbol: payload.symbol,
      trade_date: payload.tradeDate,
      side: payload.side,
      quantity: payload.quantity,
      price: payload.price,
      fee: payload.fee ?? 0,
      tax: payload.tax ?? 0,
      market: payload.market,
      currency: payload.currency,
      trade_uid: payload.tradeUid,
      note: payload.note,
    });
    return toCamelCase<PortfolioEventCreatedResponse>(response.data);
  },

  async deleteTrade(tradeId: number): Promise<PortfolioDeleteResponse> {
    const response = await apiClient.delete<Record<string, unknown>>(`/api/v1/portfolio/trades/${tradeId}`);
    return toCamelCase<PortfolioDeleteResponse>(response.data);
  },

  async createCashLedger(payload: PortfolioCashLedgerCreateRequest): Promise<PortfolioEventCreatedResponse> {
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/cash-ledger', {
      account_id: payload.accountId,
      event_date: payload.eventDate,
      direction: payload.direction,
      amount: payload.amount,
      currency: payload.currency,
      note: payload.note,
    });
    return toCamelCase<PortfolioEventCreatedResponse>(response.data);
  },

  async deleteCashLedger(entryId: number): Promise<PortfolioDeleteResponse> {
    const response = await apiClient.delete<Record<string, unknown>>(`/api/v1/portfolio/cash-ledger/${entryId}`);
    return toCamelCase<PortfolioDeleteResponse>(response.data);
  },

  async createCorporateAction(payload: PortfolioCorporateActionCreateRequest): Promise<PortfolioEventCreatedResponse> {
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/corporate-actions', {
      account_id: payload.accountId,
      symbol: payload.symbol,
      effective_date: payload.effectiveDate,
      action_type: payload.actionType,
      market: payload.market,
      currency: payload.currency,
      cash_dividend_per_share: payload.cashDividendPerShare,
      split_ratio: payload.splitRatio,
      note: payload.note,
    });
    return toCamelCase<PortfolioEventCreatedResponse>(response.data);
  },

  async deleteCorporateAction(actionId: number): Promise<PortfolioDeleteResponse> {
    const response = await apiClient.delete<Record<string, unknown>>(`/api/v1/portfolio/corporate-actions/${actionId}`);
    return toCamelCase<PortfolioDeleteResponse>(response.data);
  },

  async listTrades(query: TradeListQuery = {}): Promise<PortfolioTradeListResponse> {
    const params = buildEventParams(query);
    if (query.symbol) {
      params.symbol = query.symbol;
    }
    if (query.side) {
      params.side = query.side;
    }
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/trades', { params });
    return toCamelCase<PortfolioTradeListResponse>(response.data);
  },

  async listCashLedger(query: CashListQuery = {}): Promise<PortfolioCashLedgerListResponse> {
    const params = buildEventParams(query);
    if (query.direction) {
      params.direction = query.direction;
    }
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/cash-ledger', { params });
    return toCamelCase<PortfolioCashLedgerListResponse>(response.data);
  },

  async listCorporateActions(query: CorporateListQuery = {}): Promise<PortfolioCorporateActionListResponse> {
    const params = buildEventParams(query);
    if (query.symbol) {
      params.symbol = query.symbol;
    }
    if (query.actionType) {
      params.action_type = query.actionType;
    }
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/corporate-actions', { params });
    return toCamelCase<PortfolioCorporateActionListResponse>(response.data);
  },

  async listImportBrokers(): Promise<PortfolioImportBrokerListResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/imports/csv/brokers');
    return toCamelCase<PortfolioImportBrokerListResponse>(response.data);
  },

  async createImportBatch(input: {
    accountId: number;
    broker: string;
    file: File;
  }): Promise<PortfolioImportBatchDetail> {
    const formData = new FormData();
    formData.append('account_id', String(input.accountId));
    formData.append('broker', input.broker);
    formData.append('file', input.file);
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/import-batches', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return toCamelCase<PortfolioImportBatchDetail>(response.data);
  },

  async listImportBatches(query: ImportBatchListQuery = {}): Promise<PortfolioImportBatchListResponse> {
    const params: Record<string, string | number> = {};
    if (query.accountId != null) params.account_id = query.accountId;
    if (query.status) params.status = query.status;
    if (query.page != null) params.page = query.page;
    if (query.pageSize != null) params.page_size = query.pageSize;
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/portfolio/import-batches', { params });
    return toCamelCase<PortfolioImportBatchListResponse>(response.data);
  },

  async getImportBatch(batchId: number): Promise<PortfolioImportBatchDetail> {
    const response = await apiClient.get<Record<string, unknown>>(`/api/v1/portfolio/import-batches/${batchId}`);
    return toCamelCase<PortfolioImportBatchDetail>(response.data);
  },

  async commitImportBatch(batchId: number): Promise<PortfolioImportBatchCommitResponse> {
    const response = await apiClient.post<Record<string, unknown>>(`/api/v1/portfolio/import-batches/${batchId}/commit`);
    return toCamelCase<PortfolioImportBatchCommitResponse>(response.data);
  },

  async createReconciliation(
    accountId: number,
    payload: PortfolioReconciliationCreateRequest,
  ): Promise<PortfolioReconciliationItem> {
    const response = await apiClient.post<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/reconciliations`,
      {
        as_of: payload.asOf,
        batch_id: payload.batchId,
        cash_by_currency: payload.cashByCurrency,
        positions: payload.positions.map((item) => ({
          market: item.market,
          symbol: item.symbol,
          quantity: item.quantity,
          unit_cost: item.unitCost,
          market_value: item.marketValue,
          currency: item.currency,
        })),
      },
    );
    return toCamelCase<PortfolioReconciliationItem>(response.data);
  },

  async listReconciliations(
    accountId: number,
    query: ReconciliationListQuery = {},
  ): Promise<PortfolioReconciliationListResponse> {
    const params: Record<string, number> = {};
    if (query.page != null) params.page = query.page;
    if (query.pageSize != null) params.page_size = query.pageSize;
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/reconciliations`,
      { params },
    );
    return toCamelCase<PortfolioReconciliationListResponse>(response.data);
  },

  async getPerformance(accountId: number, query: PerformanceQuery): Promise<PortfolioPerformanceResponse> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/portfolio/accounts/${accountId}/performance`,
      {
        params: {
          from_date: query.fromDate,
          to_date: query.toDate,
          cost_method: query.costMethod ?? 'avg',
        },
      },
    );
    return toCamelCase<PortfolioPerformanceResponse>(response.data);
  },

  async parseCsvImport(broker: string, file: File): Promise<PortfolioImportParseResponse> {
    const formData = new FormData();
    formData.append('broker', broker);
    formData.append('file', file);
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/imports/csv/parse', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return toCamelCase<PortfolioImportParseResponse>(response.data);
  },

  async commitCsvImport(
    accountId: number,
    broker: string,
    file: File,
    dryRun = false,
  ): Promise<PortfolioImportCommitResponse> {
    const formData = new FormData();
    formData.append('account_id', String(accountId));
    formData.append('broker', broker);
    formData.append('dry_run', dryRun ? 'true' : 'false');
    formData.append('file', file);
    const response = await apiClient.post<Record<string, unknown>>('/api/v1/portfolio/imports/csv/commit', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return toCamelCase<PortfolioImportCommitResponse>(response.data);
  },
};
