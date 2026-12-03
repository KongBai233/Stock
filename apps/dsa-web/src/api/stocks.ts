import apiClient from './index';

export type ExtractItem = {
  code?: string | null;
  name?: string | null;
  confidence: string;
};

export type ExtractFromImageResponse = {
  codes: string[];
  items?: ExtractItem[];
  rawText?: string;
};

export type DailyHistory = {
  stockCode: string;
  stockName?: string | null;
  period: string;
  data: Array<{ date: string; open: number; high: number; low: number; close: number; volume?: number | null; amount?: number | null; changePercent?: number | null }>;
  metadata?: { source?: string | null; upstreamSource?: string | null; providerVersion?: string | null; dataAsOf?: string | null; fetchedAt?: string | null; adjustment?: string | null; volumeUnit?: string | null; amountUnit?: string | null; quality?: string | null; freshness?: string | null; unavailableReason?: string | null; fallbackReason?: string | null };
};

export type WatchlistDetailsItem = {
  stockCode: string;
  groupName: string | null;
  note: string;
};

type RawWatchlistDetailsItem = { stock_code: string; group_name: string | null; note: string };
const toWatchlistItem = (row: RawWatchlistDetailsItem): WatchlistDetailsItem => ({
  stockCode: row.stock_code, groupName: row.group_name, note: row.note,
});

type RawQuote = {
  stock_name?: string | null;
  current_price: number;
  change_percent?: number | null;
  provider_timestamp?: string | null;
  is_stale?: boolean | null;
  source?: string | null;
};

export type StockQuote = {
  stockName?: string | null;
  price: number;
  changePercent?: number | null;
  providerTimestamp?: string | null;
  isStale?: boolean | null;
  source?: string | null;
};

const toStockQuote = (data: RawQuote): StockQuote => ({
  stockName: data.stock_name,
  price: data.current_price,
  changePercent: data.change_percent,
  providerTimestamp: data.provider_timestamp,
  isStale: data.is_stale,
  source: data.source,
});

type RawHistory = {
  stock_code: string; stock_name?: string | null; period: string;
  data: Array<{ date: string; open: number; high: number; low: number; close: number; volume?: number | null; amount?: number | null; change_percent?: number | null }>;
  metadata?: { source?: string | null; upstream_source?: string | null; provider_version?: string | null; data_as_of?: string | null; fetched_at?: string | null; adjustment?: string | null; volume_unit?: string | null; amount_unit?: string | null; quality?: string | null; freshness?: string | null; unavailable_reason?: string | null; fallback_reason?: string | null };
};

export const stocksApi = {
  async watchlistDetails(signal?: AbortSignal): Promise<WatchlistDetailsItem[]> {
    const { data } = await apiClient.get<RawWatchlistDetailsItem[]>('/api/v1/stocks/watchlist/details', { signal });
    return data.map(toWatchlistItem);
  },
  async saveWatchlistDetails(row: WatchlistDetailsItem): Promise<WatchlistDetailsItem> {
    const { data } = await apiClient.put<RawWatchlistDetailsItem>(
      `/api/v1/stocks/watchlist/details/${encodeURIComponent(row.stockCode)}`,
      { group_name: row.groupName, note: row.note },
    );
    return toWatchlistItem(data);
  },
  async quote(code: string, signal?: AbortSignal): Promise<StockQuote> {
    const { data } = await apiClient.get<RawQuote>(`/api/v1/stocks/${encodeURIComponent(code)}/quote`, { signal });
    return toStockQuote(data);
  },
  async quotesBatch(
    codes: string[],
    options?: { forceRefresh?: boolean; signal?: AbortSignal },
  ): Promise<{ quotes: Record<string, StockQuote>; errors: Record<string, string> }> {
    const { data } = await apiClient.post<{
      quotes?: Record<string, RawQuote>;
      errors?: Record<string, string>;
    }>(
      '/api/v1/stocks/quotes/batch',
      {
        stock_codes: codes,
        force_refresh: Boolean(options?.forceRefresh),
      },
      { signal: options?.signal },
    );
    const quotes: Record<string, StockQuote> = {};
    for (const [code, raw] of Object.entries(data?.quotes ?? {})) {
      if (raw) {
        quotes[code] = toStockQuote(raw);
      }
    }
    return {
      quotes,
      errors: data?.errors ?? {},
    };
  },
  async dailyHistory(code: string, days = 30): Promise<DailyHistory> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(code)}/history`, { params: { period: 'daily', days } });
    const raw = response.data as RawHistory;
    const m = raw.metadata;
    return {
      stockCode: raw.stock_code, stockName: raw.stock_name, period: raw.period,
      data: (raw.data ?? []).map((row) => ({ date: row.date, open: row.open, high: row.high, low: row.low, close: row.close, volume: row.volume, amount: row.amount, changePercent: row.change_percent })),
      metadata: m && { source: m.source, upstreamSource: m.upstream_source, providerVersion: m.provider_version, dataAsOf: m.data_as_of, fetchedAt: m.fetched_at, adjustment: m.adjustment, volumeUnit: m.volume_unit, amountUnit: m.amount_unit, quality: m.quality, freshness: m.freshness, unavailableReason: m.unavailable_reason, fallbackReason: m.fallback_reason },
    };
  },
  async extractFromImage(file: File): Promise<ExtractFromImageResponse> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: { [key: string]: string | undefined } = { 'Content-Type': undefined };
    const response = await apiClient.post(
      '/api/v1/stocks/extract-from-image',
      formData,
      {
        headers,
        timeout: 60000, // Vision API can be slow; 60s
      },
    );

    const data = response.data as { codes?: string[]; items?: ExtractItem[]; raw_text?: string };
    return {
      codes: data.codes ?? [],
      items: data.items,
      rawText: data.raw_text,
    };
  },

  async parseImport(file?: File, text?: string): Promise<ExtractFromImageResponse> {
    if (file) {
      const formData = new FormData();
      formData.append('file', file);
      const headers: { [key: string]: string | undefined } = { 'Content-Type': undefined };
      const response = await apiClient.post('/api/v1/stocks/parse-import', formData, { headers });
      const data = response.data as { codes?: string[]; items?: ExtractItem[] };
      return { codes: data.codes ?? [], items: data.items };
    }
    if (text) {
      const response = await apiClient.post('/api/v1/stocks/parse-import', { text });
      const data = response.data as { codes?: string[]; items?: ExtractItem[] };
      return { codes: data.codes ?? [], items: data.items };
    }
    throw new Error('请提供文件或粘贴文本');
  },
};
