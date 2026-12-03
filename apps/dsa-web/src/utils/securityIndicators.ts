import type { DailyHistory } from '../api/stocks';

export const movingAveragePeriods = [5, 10, 20, 60] as const;

export function buildSecurityChartData(history: DailyHistory['data']) {
  const validBars = history.filter((bar) => /^\d{4}-\d{2}-\d{2}$/.test(bar.date)
    && [bar.open, bar.high, bar.low, bar.close].every((price) => Number.isFinite(price) && price > 0)
    && bar.low <= Math.min(bar.open, bar.close) && bar.high >= Math.max(bar.open, bar.close));
  const bars = [...new Map(validBars.map((bar) => [bar.date, bar])).values()]
    .sort((a, b) => a.date.localeCompare(b.date));
  const closes: number[] = [];
  let fast = bars[0]?.close ?? 0;
  let slow = fast;
  let signal = 0;
  let gain = 0;
  let loss = 0;
  return bars.map((bar, index) => {
    const change = index === 0 ? 0 : bar.close - closes[index - 1];
    closes.push(bar.close);
    gain += (Math.max(0, change) - gain) / 14;
    loss += (Math.max(0, -change) - loss) / 14;
    fast += (bar.close - fast) * (2 / 13);
    slow += (bar.close - slow) * (2 / 27);
    const dif = fast - slow;
    signal += (dif - signal) * (2 / 10);
    const [ma5, ma10, ma20, ma60] = movingAveragePeriods.map((period) =>
      closes.length < period ? null : closes.slice(-period).reduce((sum, close) => sum + close, 0) / period);
    const rsi = index < 14 ? null : loss + gain === 0 ? 50 : 100 * gain / (gain + loss);
    const hasMacd = index >= 33;
    return {
      ...bar, body: [bar.open, bar.close] as [number, number],
      volume: bar.volume != null && Number.isFinite(bar.volume) && bar.volume >= 0 ? bar.volume : null,
      ma5, ma10, ma20, ma60, rsi,
      dif: hasMacd ? dif : null, dea: hasMacd ? signal : null, macd: hasMacd ? (dif - signal) * 2 : null,
    };
  });
}
