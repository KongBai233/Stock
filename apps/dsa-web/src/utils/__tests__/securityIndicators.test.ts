import { expect, it } from 'vitest';
import { buildSecurityChartData } from '../securityIndicators';

it('sorts bars and derives moving averages and momentum from their closing prices', () => {
  const history = Array.from({ length: 60 }, (_, index) => {
    const date = new Date(Date.UTC(2026, 0, index + 1)).toISOString().slice(0, 10);
    const open = index + 1;
    return { date, open, high: open + 3, low: open, close: open + 1 };
  }).reverse();
  const rows = buildSecurityChartData([{ ...history[0], date: '2026-04-01', close: 0 }, ...history]);
  expect(rows).toHaveLength(60);
  expect(rows[0].date).toBe('2026-01-01');
  expect(rows[3].ma5).toBeNull();
  expect(rows[13].rsi).toBeNull();
  expect(rows[32].macd).toBeNull();
  expect(rows[58].ma60).toBeNull();
  expect(rows[59]).toMatchObject({ close: 61, ma5: 59, ma10: 56.5, ma20: 51.5, ma60: 31.5, rsi: 100 });
  expect(rows[59].macd).toBeCloseTo(2 * ((rows[59].dif ?? 0) - (rows[59].dea ?? 0)));
});
