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

type RawHistory = {
  stock_code: string; stock_name?: string | null; period: string;
  data: Array<{ date: string; open: number; high: number; low: number; close: number; volume?: number | null; amount?: number | null; change_percent?: number | null }>;
  metadata?: { source?: string | null; upstream_source?: string | null; provider_version?: string | null; data_as_of?: string | null; fetched_at?: string | null; adjustment?: string | null; volume_unit?: string | null; amount_unit?: string | null; quality?: string | null; freshness?: string | null; unavailable_reason?: string | null; fallback_reason?: string | null };
};

export const stocksApi = {
  async dailyHistory(code: string): Promise<DailyHistory> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(code)}/history`, { params: { period: 'daily', days: 30 } });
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
