import { useState } from 'react';
import {
  Bar, CartesianGrid, ComposedChart, Legend, Line, ReferenceLine, ResponsiveContainer,
  Tooltip, XAxis, YAxis, useYAxisScale, type BarShapeProps,
} from 'recharts';
import type { DailyHistory } from '../../api/stocks';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { buildSecurityChartData, movingAveragePeriods } from '../../utils/securityIndicators';
import { Card } from '../common';

const RISE_COLOR = '#dc4758';
const FALL_COLOR = '#149367';
const MA_COLORS = ['#c78a27', '#299bc7', '#a879df', '#ba688d'];
type Indicator = 'volume' | 'rsi' | 'macd';
type ChartBar = ReturnType<typeof buildSecurityChartData>[number];

function Candle({ x, width, payload }: BarShapeProps) {
  const scale = useYAxisScale();
  const bar = payload as ChartBar | undefined;
  if (!scale || !bar) return null;
  const open = scale(bar.open);
  const close = scale(bar.close);
  if (open == null || close == null) return null;
  const center = x + width / 2;
  const color = bar.close >= bar.open ? RISE_COLOR : FALL_COLOR;
  return <g data-candle={bar.date}>
    <line x1={center} x2={center} y1={scale(bar.high)} y2={scale(bar.low)} stroke={color} />
    <rect x={x} y={Math.min(open, close)} width={Math.max(width, 1)} height={Math.max(1, Math.abs(close - open))} fill={color} />
  </g>;
}

export default function SecurityChart({ history }: { history?: DailyHistory }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [indicator, setIndicator] = useState<Indicator>('volume');
  const bars = buildSecurityChartData(history?.data ?? []).slice(-90);
  const last = bars.at(-1);
  const title = tr('日 K 线与技术指标', 'Daily candles and indicators');
  const pricePrecision = new Intl.NumberFormat(language, { maximumFractionDigits: 3 });
  const volumeFormat = new Intl.NumberFormat(language, { notation: 'compact', maximumFractionDigits: 1 });
  if (!last) return <Card title={title}><p className="text-sm text-secondary-text">{tr('暂无可绘制的日线。', 'No daily bars to chart.')}</p></Card>;

  const low = Math.min(...bars.map((bar) => Math.min(bar.low, bar.ma60 ?? bar.low, bar.ma20 ?? bar.low, bar.ma10 ?? bar.low, bar.ma5 ?? bar.low)));
  const high = Math.max(...bars.map((bar) => Math.max(bar.high, bar.ma60 ?? bar.high, bar.ma20 ?? bar.high, bar.ma10 ?? bar.high, bar.ma5 ?? bar.high)));
  const pad = Math.max((high - low) * 0.06, high * 0.001);
  const indicators: { value: Indicator; label: string }[] = [
    { value: 'volume', label: tr('成交量', 'Volume') }, { value: 'rsi', label: 'RSI 14' }, { value: 'macd', label: 'MACD (12, 26, 9)' },
  ];
  const hasIndicator = indicator === 'volume' ? bars.some((bar) => bar.volume != null)
    : indicator === 'rsi' ? last.rsi != null : last.macd != null;
  const adjustment = history?.metadata?.adjustment;
  const adjustmentLabel = adjustment === 'qfq' ? tr('前复权', 'Forward-adjusted')
    : adjustment === 'hfq' ? tr('后复权', 'Backward-adjusted')
    : adjustment === 'none' || adjustment === 'raw' ? tr('不复权', 'Unadjusted')
    : tr('复权口径未知', 'Price adjustment unknown');
  return (
    <Card title={title} className="min-w-0">
      <p className="mb-2 text-sm text-secondary-text">
        {last.date} · {tr('开', 'Open')} {pricePrecision.format(last.open)} · {tr('高', 'High')} {pricePrecision.format(last.high)}
        {' · '}{tr('低', 'Low')} {pricePrecision.format(last.low)} · {tr('收', 'Close')} {pricePrecision.format(last.close)} · {adjustmentLabel}
      </p>
      <div className="h-72 min-w-0 sm:h-80">
        <ResponsiveContainer width="100%" height="100%" minWidth={0} initialDimension={{ width: 640, height: 288 }}>
          <ComposedChart data={bars} barCategoryGap="20%" margin={{ right: 12, top: 8 }}>
            <CartesianGrid stroke="currentColor" strokeOpacity={0.1} vertical={false} />
            <XAxis dataKey="date" minTickGap={36} tickFormatter={(date: string) => date.slice(5)} tick={{ fontSize: 11 }} />
            <YAxis domain={[Math.max(0, low - pad), high + pad]} allowDataOverflow tick={{ fontSize: 11, fill: 'currentColor' }} />
            <Tooltip content={({ active, label }) => {
              const row = active ? bars.find((bar) => bar.date === label) : undefined;
              return row ? <div className="terminal-card rounded-lg p-2 text-sm">
                <p>{row.date}</p>
                <p>{tr('开', 'Open')} {pricePrecision.format(row.open)} · {tr('收', 'Close')} {pricePrecision.format(row.close)}</p>
                <p>{tr('最高', 'High')} {pricePrecision.format(row.high)} · {tr('最低', 'Low')} {pricePrecision.format(row.low)}</p>
              </div> : null;
            }} />
            <Bar dataKey="body" name={tr('日 K 线', 'Daily candles')} legendType="none" shape={Candle} isAnimationActive={false} />
            {movingAveragePeriods.map((period, index) =>
              <Line key={period} name={`MA${period}`} type="linear" dataKey={`ma${period}`} stroke={MA_COLORS[index]}
                dot={false} isAnimationActive={false} />)}
            <Legend wrapperStyle={{ fontSize: 12 }} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="my-3 flex flex-wrap gap-2">
        {indicators.map(({ value, label }) =>
          <button key={value} type="button" aria-pressed={indicator === value}
            className={indicator === value ? 'btn-primary' : 'btn-secondary'}
            onClick={() => setIndicator(value)}>{label}</button>)}
      </div>
      {hasIndicator ? <div className="h-40 min-w-0">
        <ResponsiveContainer width="100%" height="100%" minWidth={0} initialDimension={{ width: 640, height: 160 }}>
          <ComposedChart key={indicator} data={bars} margin={{ right: 12, top: 8 }}>
            <CartesianGrid stroke="currentColor" strokeOpacity={0.1} vertical={false} />
            <XAxis dataKey="date" minTickGap={36} tickFormatter={(date: string) => date.slice(5)} tick={{ fontSize: 11 }} />
            <YAxis domain={indicator === 'rsi' ? [0, 100] : ['auto', 'auto']}
              tickFormatter={(value: number) => indicator === 'volume' ? volumeFormat.format(value) : pricePrecision.format(value)}
              tick={{ fontSize: 11, fill: 'currentColor' }} />
            <Tooltip formatter={(value) => typeof value === 'number' ? pricePrecision.format(value) : '—'} />
            {indicator === 'volume' && <Bar dataKey="volume" name={tr('成交量', 'Volume')} fill="#448fc3" isAnimationActive={false} />}
            {indicator === 'rsi' && <>
              <ReferenceLine y={30} stroke="currentColor" strokeDasharray="4 4" />
              <ReferenceLine y={70} stroke="currentColor" strokeDasharray="4 4" />
              <Line dataKey="rsi" name="RSI 14" stroke="#c78a27" dot={false} isAnimationActive={false} />
            </>}
            {indicator === 'macd' && <>
              <ReferenceLine y={0} stroke="currentColor" />
              <Bar dataKey="macd" name="MACD" fill="#448fc3" isAnimationActive={false} />
              <Line dataKey="dif" name="DIF" stroke="#c78a27" dot={false} isAnimationActive={false} />
              <Line dataKey="dea" name="DEA" stroke="#a879df" dot={false} isAnimationActive={false} />
              <Legend wrapperStyle={{ fontSize: 12 }} />
            </>}
          </ComposedChart>
        </ResponsiveContainer>
      </div> : <p className="text-sm text-secondary-text">{tr('数据不足，暂无法绘制该指标。', 'There is not enough data to plot this indicator.')}</p>}
    </Card>
  );
}
