import type { DecisionSignalItem } from './decisionSignals';

export type PortfolioCostMethod = 'fifo' | 'avg';
export type PortfolioSide = 'buy' | 'sell';
export type PortfolioCashDirection = 'in' | 'out';
export type PortfolioCorporateActionType = 'cash_dividend' | 'split_adjustment';
export type PortfolioLedgerMarket = 'cn' | 'hk';
export type PortfolioInstrumentType = 'stock' | 'etf' | 'exchange_fund' | 'convertible_bond' | 'cash';
export type PortfolioLedgerEventType = 'trade' | 'cash' | 'corporate_action' | 'opening_position' | 'opening_cash';
export type PortfolioImportBatchStatus = 'staged' | 'needs_review' | 'needs_adapter' | 'committed' | 'failed';
export type PortfolioImportRowStatus = 'accepted' | 'needs_review' | 'duplicate' | 'committed' | 'failed';
export type PortfolioReconciliationStatus = 'matched' | 'warning' | 'blocking';
export type PortfolioRiskLevel = 'low' | 'medium' | 'high';
export type PortfolioHkChannel = 'unknown' | 'hk_connect' | 'direct_hk';

export interface PortfolioAccountItem {
  id: number;
  ownerId?: string | null;
  name: string;
  broker?: string | null;
  market: 'cn' | 'hk' | 'us' | 'jp' | 'kr' | 'tw';
  baseCurrency: string;
  isActive: boolean;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface PortfolioAccountListResponse {
  accounts: PortfolioAccountItem[];
}

export interface PortfolioAccountCreateRequest {
  name: string;
  broker?: string;
  market: 'cn' | 'hk' | 'us' | 'jp' | 'kr' | 'tw';
  baseCurrency: string;
  ownerId?: string;
}

export interface PortfolioPositionItem {
  symbol: string;
  market: string;
  currency: string;
  quantity: number;
  avgCost: number;
  totalCost: number;
  lastPrice: number;
  marketValueBase: number;
  unrealizedPnlBase: number;
  unrealizedPnlPct?: number | null;
  valuationCurrency: string;
  priceSource?: 'realtime_quote' | 'history_close' | 'missing' | string;
  priceProvider?: string | null;
  priceDate?: string | null;
  priceStale?: boolean;
  priceAvailable?: boolean;
  dataQuality?: 'ok' | 'partial' | string;
  limitations?: string[];
}

export interface PortfolioPositionAnalysisRequest {
  accountId?: number;
  analysisPhase?: 'auto' | 'premarket' | 'intraday' | 'postmarket';
  force?: boolean;
}

export interface PortfolioAccountSnapshot {
  accountId: number;
  accountName: string;
  ownerId?: string | null;
  broker?: string | null;
  market: string;
  baseCurrency: string;
  asOf: string;
  costMethod: PortfolioCostMethod;
  totalCash: number;
  totalMarketValue: number;
  totalEquity: number;
  realizedPnl: number;
  unrealizedPnl: number;
  feeTotal: number;
  taxTotal: number;
  fxStale: boolean;
  dataQuality?: 'ok' | 'partial' | string;
  limitations?: string[];
  positions: PortfolioPositionItem[];
}

export interface PortfolioSnapshotResponse {
  asOf: string;
  costMethod: PortfolioCostMethod;
  currency: string;
  accountCount: number;
  totalCash: number;
  totalMarketValue: number;
  totalEquity: number;
  realizedPnl: number;
  unrealizedPnl: number;
  feeTotal: number;
  taxTotal: number;
  fxStale: boolean;
  dataQuality?: 'ok' | 'partial' | string;
  limitations?: string[];
  accounts: PortfolioAccountSnapshot[];
}

export interface PortfolioConcentrationItem {
  symbol: string;
  marketValueBase: number;
  weightPct: number;
  isAlert: boolean;
}

export interface PortfolioSectorConcentrationItem {
  sector: string;
  marketValueBase: number;
  weightPct: number;
  symbolCount: number;
  isAlert: boolean;
}

export interface PortfolioDrawdownBlock {
  seriesPoints: number;
  maxDrawdownPct: number;
  currentDrawdownPct: number;
  alert: boolean;
  fxStale: boolean;
}

export interface PortfolioStopLossItem {
  accountId: number;
  symbol: string;
  avgCost: number;
  lastPrice: number;
  lossPct: number;
  nearThresholdPct: number;
  isTriggered: boolean;
}

export interface PortfolioDecisionSignalRiskItem {
  accountId?: number | null;
  symbol: string;
  market: string;
  signal: Partial<DecisionSignalItem>;
}

export interface PortfolioDecisionSignalRiskBlock {
  available: boolean;
  total: number;
  actions: {
    sell?: number;
    reduce?: number;
    alert?: number;
    [key: string]: number | undefined;
  };
  items: PortfolioDecisionSignalRiskItem[];
}

export interface PortfolioRiskResponse {
  asOf: string;
  accountId?: number | null;
  costMethod: PortfolioCostMethod;
  currency: string;
  thresholds: Record<string, number>;
  concentration: {
    totalMarketValue: number;
    topWeightPct: number;
    alert: boolean;
    topPositions: PortfolioConcentrationItem[];
  };
  sectorConcentration: {
    totalMarketValue: number;
    topWeightPct: number;
    alert: boolean;
    topSectors: PortfolioSectorConcentrationItem[];
    coverage: Record<string, number>;
    errors: string[];
  };
  drawdown: PortfolioDrawdownBlock;
  stopLoss: {
    nearAlert: boolean;
    triggeredCount: number;
    nearCount: number;
    items: PortfolioStopLossItem[];
  };
  decisionSignalRisk?: PortfolioDecisionSignalRiskBlock;
}

export interface PortfolioTradeCreateRequest {
  accountId: number;
  symbol: string;
  tradeDate: string;
  side: PortfolioSide;
  quantity: number;
  price: number;
  fee?: number;
  tax?: number;
  market?: 'cn' | 'hk' | 'us' | 'jp' | 'kr' | 'tw';
  currency?: string;
  tradeUid?: string;
  note?: string;
}

export interface PortfolioCashLedgerCreateRequest {
  accountId: number;
  eventDate: string;
  direction: PortfolioCashDirection;
  amount: number;
  currency?: string;
  note?: string;
}

export interface PortfolioCorporateActionCreateRequest {
  accountId: number;
  symbol: string;
  effectiveDate: string;
  actionType: PortfolioCorporateActionType;
  market?: 'cn' | 'hk' | 'us' | 'jp' | 'kr' | 'tw';
  currency?: string;
  cashDividendPerShare?: number;
  splitRatio?: number;
  note?: string;
}

export interface PortfolioEventCreatedResponse {
  id: number;
}

export interface PortfolioDeleteResponse {
  deleted: number;
}

export interface PortfolioReversalRequest {
  reason: string;
}

export interface PortfolioReversalResponse {
  id: number;
  accountId: number;
  eventType: PortfolioLedgerEventType;
  eventId: number;
  reason: string;
  physicallyDeleted: false;
  createdAt?: string | null;
}

export interface PortfolioInstrumentUpsertRequest {
  assetType: PortfolioInstrumentType;
  currency: string;
  lotSize?: number;
  name?: string;
  metadata?: Record<string, unknown>;
}

export interface PortfolioInstrumentItem {
  id: number;
  market: PortfolioLedgerMarket;
  symbol: string;
  assetType: PortfolioInstrumentType;
  currency: string;
  lotSize?: number | null;
  name?: string | null;
  metadata: Record<string, unknown>;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface PortfolioOpeningPositionCreateRequest {
  market: PortfolioLedgerMarket;
  symbol: string;
  effectiveDate: string;
  quantity: number;
  unitCost: number;
  brokerUnitCost?: number;
}

export interface PortfolioOpeningPositionItem {
  id: number;
  accountId: number;
  market: PortfolioLedgerMarket;
  symbol: string;
  effectiveDate: string;
  quantity: number;
  unitCost: number;
  brokerUnitCost?: number | null;
  createdAt?: string | null;
}

export interface PortfolioOpeningPositionListResponse {
  items: PortfolioOpeningPositionItem[];
}

export interface PortfolioOpeningCashCreateRequest {
  currency: string;
  effectiveDate: string;
  amount: number;
}

export interface PortfolioOpeningCashItem {
  id: number;
  accountId: number;
  currency: string;
  effectiveDate: string;
  amount: number;
  createdAt?: string | null;
}

export interface PortfolioOpeningCashListResponse {
  items: PortfolioOpeningCashItem[];
}

export interface PortfolioStrategyProfileUpsertRequest {
  objective: string;
  horizon: string;
  riskLevel: PortfolioRiskLevel;
  maxPositionWeight: number;
  notes?: string | null;
}

export interface PortfolioStrategyProfileItem extends PortfolioStrategyProfileUpsertRequest {
  id: number;
  accountId: number;
  notes?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface PortfolioBrokerProfileUpsertRequest {
  broker: string;
  hkChannel: PortfolioHkChannel;
  evidence: Record<string, unknown>;
}

export interface PortfolioBrokerProfileItem extends PortfolioBrokerProfileUpsertRequest {
  id: number;
  accountId: number;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface PortfolioTradeListItem {
  id: number;
  accountId: number;
  tradeUid?: string | null;
  symbol: string;
  market: string;
  currency: string;
  tradeDate: string;
  side: PortfolioSide;
  quantity: number;
  price: number;
  fee: number;
  tax: number;
  note?: string | null;
  createdAt?: string | null;
}

export interface PortfolioTradeListResponse {
  items: PortfolioTradeListItem[];
  total: number;
  page: number;
  pageSize: number;
}

export interface PortfolioCashLedgerListItem {
  id: number;
  accountId: number;
  eventDate: string;
  direction: PortfolioCashDirection;
  amount: number;
  currency: string;
  note?: string | null;
  createdAt?: string | null;
}

export interface PortfolioCashLedgerListResponse {
  items: PortfolioCashLedgerListItem[];
  total: number;
  page: number;
  pageSize: number;
}

export interface PortfolioCorporateActionListItem {
  id: number;
  accountId: number;
  symbol: string;
  market: string;
  currency: string;
  effectiveDate: string;
  actionType: PortfolioCorporateActionType;
  cashDividendPerShare?: number | null;
  splitRatio?: number | null;
  note?: string | null;
  createdAt?: string | null;
}

export interface PortfolioCorporateActionListResponse {
  items: PortfolioCorporateActionListItem[];
  total: number;
  page: number;
  pageSize: number;
}

export interface PortfolioImportTradeItem {
  tradeDate: string;
  symbol: string;
  side: PortfolioSide;
  quantity: number;
  price: number;
  fee: number;
  tax: number;
  tradeUid?: string | null;
  dedupHash: string;
  currency?: string | null;
}

export interface PortfolioImportParseResponse {
  broker: string;
  recordCount: number;
  skippedCount: number;
  errorCount: number;
  records: PortfolioImportTradeItem[];
  errors: string[];
}

export interface PortfolioImportCommitResponse {
  accountId: number;
  recordCount: number;
  insertedCount: number;
  duplicateCount: number;
  failedCount: number;
  dryRun: boolean;
  errors: string[];
}

export interface PortfolioImportBrokerItem {
  broker: string;
  aliases: string[];
  displayName?: string;
}

export interface PortfolioImportBrokerListResponse {
  brokers: PortfolioImportBrokerItem[];
}

export interface PortfolioImportStagingRowItem {
  id: number;
  sourceLineNumber: number;
  eventType?: 'trade' | 'cash' | 'corporate_action' | null;
  normalized: Record<string, unknown>;
  dedupKey?: string | null;
  validationStatus: PortfolioImportRowStatus;
  validationError?: string | null;
}

export interface PortfolioImportBatchItem {
  id: number;
  accountId: number;
  broker: string;
  originalFilename: string;
  fileSha256: string;
  status: PortfolioImportBatchStatus;
  recordCount: number;
  acceptedCount: number;
  duplicateCount: number;
  failedCount: number;
  needsReviewCount: number;
  createdAt?: string | null;
  updatedAt?: string | null;
  committedAt?: string | null;
}

export interface PortfolioImportBatchDetail extends PortfolioImportBatchItem {
  rows: PortfolioImportStagingRowItem[];
}

export interface PortfolioImportBatchCommitResponse extends PortfolioImportBatchDetail {
  insertedCount: number;
}

export interface PortfolioImportBatchListResponse {
  items: PortfolioImportBatchItem[];
  total: number;
  page: number;
  pageSize: number;
}

export interface PortfolioReconciliationPositionInput {
  market: PortfolioLedgerMarket;
  symbol: string;
  quantity: number;
  unitCost: number;
  marketValue: number;
  currency: string;
}

export interface PortfolioReconciliationCreateRequest {
  asOf: string;
  batchId?: number;
  cashByCurrency: Record<string, number>;
  positions: PortfolioReconciliationPositionInput[];
}

export interface PortfolioReconciliationDifference {
  kind: string;
  severity: 'warning' | 'blocking';
  market?: string;
  symbol?: string;
  currency?: string;
  brokerValue?: number;
  ledgerValue?: number;
  delta?: number;
  tolerance?: number;
  reason?: string;
  fxSource?: string;
}

export interface PortfolioReconciliationItem {
  id: number;
  accountId: number;
  batchId?: number | null;
  asOf: string;
  status: PortfolioReconciliationStatus;
  baseCurrency: string;
  fxStale: boolean;
  unavailableReasons: string[];
  tolerances: Record<string, number>;
  brokerSnapshot: Record<string, unknown>;
  calculatedSnapshot: Record<string, unknown>;
  differences: PortfolioReconciliationDifference[];
  createdAt?: string | null;
}

export interface PortfolioReconciliationListResponse {
  items: PortfolioReconciliationItem[];
  total: number;
  page: number;
  pageSize: number;
}

export interface PortfolioTwrPeriodItem {
  fromDate: string;
  toDate: string;
  beginningEquity: number;
  endingEquity: number;
  externalFlow: number;
  returnRate: number;
}

export interface PortfolioPerformanceResponse {
  accountId: number;
  fromDate: string;
  toDate: string;
  effectiveFromDate?: string | null;
  baseCurrency: string;
  costMethod: PortfolioCostMethod;
  fxStale: boolean;
  dataAvailable: boolean;
  twr: {
    method: 'time_weighted_return';
    returnRate?: number | null;
    unavailableReason?: string | null;
    periodReturns: PortfolioTwrPeriodItem[];
  };
  xirr: {
    method: 'xirr_bisection';
    annualRate?: number | null;
    unavailableReason?: string | null;
    iterations: number;
  };
  inputs: {
    valuations: Array<{
      date: string;
      totalEquity: number;
      totalCash: number;
      totalMarketValue: number;
      externalFlow: number;
      valuationAvailable: boolean;
      fxStale: boolean;
    }>;
    externalFlows: Array<{
      date: string;
      source: 'opening_cash' | 'cash_ledger';
      eventId: number;
      direction: 'deposit' | 'withdrawal';
      currency: string;
      localAmount: number;
      portfolioAmount: number;
      baseCurrency: string;
      fxSource: string;
      fxStale: boolean;
    }>;
    xirrCashFlows: Array<{ date: string; amount: number; source: string }>;
  };
}

export interface PortfolioFxRefreshResponse {
  asOf: string;
  accountCount: number;
  refreshEnabled?: boolean;
  disabledReason?: string | null;
  pairCount: number;
  updatedCount: number;
  staleCount: number;
  errorCount: number;
}
