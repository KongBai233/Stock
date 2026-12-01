import { expect, it, vi } from 'vitest';
import { stocksApi } from '../stocks';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('../index', () => ({ default: { get } }));

it('maps all history metadata and preserves null and zero', async () => {
  get.mockResolvedValueOnce({ data: {
    stock_code: '600519', stock_name: null, period: 'daily',
    data: [{ date: '2026-11-13', open: 0, high: 0, low: 0, close: 0, volume: 0, amount: null, change_percent: 0 }],
    metadata: { source: 's', upstream_source: 'u', provider_version: 'v', data_as_of: 'd', fetched_at: 't+08:00', adjustment: 'a', volume_unit: 'vol', amount_unit: 'amt', quality: 'available', freshness: 'current', unavailable_reason: null, fallback_reason: 'fallback' },
  } });
  expect(await stocksApi.dailyHistory('600519')).toEqual({
    stockCode: '600519', stockName: null, period: 'daily',
    data: [{ date: '2026-11-13', open: 0, high: 0, low: 0, close: 0, volume: 0, amount: null, changePercent: 0 }],
    metadata: { source: 's', upstreamSource: 'u', providerVersion: 'v', dataAsOf: 'd', fetchedAt: 't+08:00', adjustment: 'a', volumeUnit: 'vol', amountUnit: 'amt', quality: 'available', freshness: 'current', unavailableReason: null, fallbackReason: 'fallback' },
  });
});
