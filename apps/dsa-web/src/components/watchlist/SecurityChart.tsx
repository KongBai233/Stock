import { useMemo, useState } from 'react';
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
type RangeOption = 30 | 60 | 120 | 'all';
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

function VolumeBar({ x, y, width, height, payload }: BarShapeProps) {
  const bar = payload as ChartBar | undefined;
  if (!bar || x == null || y == null || width == null || height == null) return null;
  const rectY = height >= 0 ? y : y + height;
  const rectH = Math.max(Math.abs(height), 1);
  const color = bar.close >= bar.open ? RISE_COLOR : FALL_COLOR;
  return <rect x={x} y={rectY} width={Math.max(width, 1)} height={rectH} fill={color} fillOpacity={0.82} rx={1} />;
}

function MacdBar({ x, y, width, height, payload }: BarShapeProps) {
  const bar = payload as ChartBar | undefined;
  if (!bar || bar.macd == null || x == null || y == null || width == null || height == null) return null;
  const rectY = height >= 0 ? y : y + height;
  const rectH = Math.max(Math.abs(height), 1);
  const color = bar.macd >= 0 ? RISE_COLOR : FALL_COLOR;
  return <rect x={x} y={rectY} width={Math.max(width, 1)} height={rectH} fill={color} fillOpacity={0.85} rx={1} />;
}

export default function SecurityChart({ history }: { history?: DailyHistory }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [indicator, setIndicator] = useState<Indicator>('volume');
  const [range, setRange] = useState<RangeOption>(60);

  const allBars = useMemo(() => buildSecurityChartData(history?.data ?? []), [history?.data]);
  const bars = useMemo(
    () => (range === 'all' ? allBars : allBars.slice(-range)),
    [allBars, range],
  );

  const last = bars.at(-1);
  const prev = allBars.length >= 2 ? allBars[allBars.length - 2] : undefined;
  const title = tr('日 K 线与技术指标', 'Daily candles and indicators');
  const volumeFormat = new Intl.NumberFormat(language, { notation: 'compact', maximumFractionDigits: 1 });

  if (!last) {
    return <Card title={title}><p className="text-sm text-secondary-text">{tr('暂无可绘制的日线。', 'No daily bars to chart.')}</p></Card>;
  }

  const low = Math.min(...bars.map((bar) => Math.min(bar.low, bar.ma60 ?? bar.low, bar.ma20 ?? bar.low, bar.ma10 ?? bar.low, bar.ma5 ?? bar.low)));
  const high = Math.max(...bars.map((bar) => Math.max(bar.high, bar.ma60 ?? bar.high, bar.ma20 ?? bar.high, bar.ma10 ?? bar.high, bar.ma5 ?? bar.high)));
  const pad = Math.max((high - low) * 0.06, high * 0.001);
  const decimals = high < 10 ? 3 : 2;
  const pricePrecision = new Intl.NumberFormat(language, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });

  const changePct = prev && prev.close > 0 ? ((last.close - prev.close) / prev.close) * 100 : null;
  const changeTone = changePct == null
    ? ''
    : changePct > 0
      ? 'bg-rose-500/10 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300'
      : changePct < 0
        ? 'bg-emerald-500/10 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
        : 'bg-muted text-secondary-text';
  const changeFormatted = changePct != null
    ? `${changePct > 0 ? '+' : ''}${new Intl.NumberFormat(language, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(changePct)}%`
    : null;

  const ranges: { value: RangeOption; label: string }[] = [
    { value: 30, label: tr('近 30 日', '30D') },
    { value: 60, label: tr('近 60 日', '60D') },
    { value: 120, label: tr('近 120 日', '120D') },
    { value: 'all', label: tr('全部', 'All') },
  ];

  const indicators: { value: Indicator; label: string }[] = [
    { value: 'volume', label: tr('成交量', 'Volume') },
    { value: 'rsi', label: 'RSI 14' },
    { value: 'macd', label: 'MACD (12, 26, 9)' },
  ];
  const hasIndicator = indicator === 'volume' ? bars.some((bar) => bar.volume != null)
    : indicator === 'rsi' ? last.rsi != null : last.macd != null;
  const adjustment = history?.metadata?.adjustment;
  const adjustmentLabel = adjustment === 'qfq' ? tr('前复权', 'Forward-adjusted')
    : adjustment === 'hfq' ? tr('后复权', 'Backward-adjusted')
    : adjustment === 'none' || adjustment === 'raw' ? tr('不复权', 'Unadjusted')
    : tr('复权口径未知', 'Price adjustment unknown');

  return (
    <Card className="min-w-0">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-lg font-semibold tracking-tight text-foreground">{title}</h3>
        <div className="inline-flex items-center gap-0.5 rounded-full border border-border/50 bg-elevated/60 p-0.5" role="group" aria-label={tr('时间区间', 'Time range')}>
          {ranges.map(({ value, label }) => (
            <button
              key={String(value)}
              type="button"
              aria-pressed={range === value}
              onClick={() => setRange(value)}
              className={`rounded-full px-3 py-1 text-xs font-medium tabular-nums transition-all ${
                range === value
                  ? 'bg-card text-primary shadow-sm ring-1 ring-border/60'
                  : 'text-secondary-text hover:text-foreground'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-border/50 bg-elevated/40 px-3.5 py-2.5 text-xs">
        <span className="rounded-md border border-border/50 bg-card px-2 py-0.5 font-mono font-medium text-foreground">{last.date}</span>
        <span className="tabular-nums text-secondary-text">
          {tr('开', 'Open')} <strong className="font-medium text-foreground">{pricePrecision.format(last.open)}</strong>
        </span>
        <span className="tabular-nums text-secondary-text">
          {tr('高', 'High')} <strong className="font-medium text-foreground">{pricePrecision.format(last.high)}</strong>
        </span>
        <span className="tabular-nums text-secondary-text">
          {tr('低', 'Low')} <strong className="font-medium text-foreground">{pricePrecision.format(last.low)}</strong>
        </span>
        <span className="tabular-nums text-secondary-text">
          {tr('收', 'Close')} <strong className="text-base font-semibold text-foreground">{pricePrecision.format(last.close)}</strong>
        </span>
        {changeFormatted ? (
          <span className={`rounded-full px-2 py-0.5 font-mono font-semibold tabular-nums ${changeTone}`}>
            {changeFormatted}
          </span>
        ) : null}
        <span className="ml-auto rounded-full border border-border/70 bg-card px-2 py-0.5 text-[11px] text-secondary-text">
          {adjustmentLabel}
        </span>
      </div>

      <div className="h-72 min-w-0 sm:h-80">
        <ResponsiveContainer width="100%" height="100%" minWidth={0} initialDimension={{ width: 640, height: 288 }}>
          <ComposedChart data={bars} barCategoryGap="20%" margin={{ right: 12, top: 8 }}>
            <CartesianGrid stroke="currentColor" strokeOpacity={0.1} vertical={false} />
            <XAxis dataKey="date" minTickGap={36} tickFormatter={(date: string) => date.slice(5)} tick={{ fontSize: 11 }} />
            <YAxis
              domain={[Math.max(0, low - pad), high + pad]}
              allowDataOverflow
              tickFormatter={(value: number) => pricePrecision.format(value)}
              tick={{ fontSize: 11, fill: 'currentColor' }}
            />
            <Tooltip content={({ active, label }) => {
              const row = active ? bars.find((bar) => bar.date === label) : undefined;
              return row ? <div className="terminal-card rounded-lg p-2.5 text-xs shadow-md">
                <p className="mb-1 font-mono font-semibold text-foreground">{row.date}</p>
                <p className="tabular-nums text-secondary-text">{tr('开', 'Open')} {pricePrecision.format(row.open)} · {tr('收', 'Close')} {pricePrecision.format(row.close)}</p>
                <p className="tabular-nums text-secondary-text">{tr('最高', 'High')} {pricePrecision.format(row.high)} · {tr('最低', 'Low')} {pricePrecision.format(row.low)}</p>
              </div> : null;
            }} />
            <Bar dataKey="body" name={tr('日 K 线', 'Daily candles')} legendType="none" shape={Candle} isAnimationActive={false} />
            {movingAveragePeriods.map((period, index) =>
              <Line key={period} name={`MA${period}`} type="linear" dataKey={`ma${period}`} stroke={MA_COLORS[index]}
                dot={false} isAnimationActive={false} />)}
            <Legend
              wrapperStyle={{ fontSize: 12 }}
              itemSorter={(item) => movingAveragePeriods.indexOf(Number(String(item.value).replace('MA', '')) as 5 | 10 | 20 | 60)}
            />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="mt-3 inline-flex flex-wrap items-center gap-0.5 rounded-full border border-border/50 bg-elevated/60 p-0.5">
        {indicators.map(({ value, label }) =>
          <button key={value} type="button" aria-pressed={indicator === value}
            className={`rounded-full px-3 py-1 text-xs font-medium transition-all ${indicator === value ? 'bg-card text-primary shadow-sm ring-1 ring-border/60' : 'text-secondary-text hover:text-foreground'}`}
            onClick={() => setIndicator(value)}>{label}</button>)}
      </div>
      {hasIndicator ? <div className="mt-3 h-40 min-w-0">
        <ResponsiveContainer width="100%" height="100%" minWidth={0} initialDimension={{ width: 640, height: 160 }}>
          <ComposedChart key={`${indicator}-${range}`} data={bars} margin={{ right: 12, top: 8 }}>
            <CartesianGrid stroke="currentColor" strokeOpacity={0.1} vertical={false} />
            <XAxis dataKey="date" minTickGap={36} tickFormatter={(date: string) => date.slice(5)} tick={{ fontSize: 11 }} />
            <YAxis domain={indicator === 'rsi' ? [0, 100] : ['auto', 'auto']}
              tickFormatter={(value: number) => indicator === 'volume' ? volumeFormat.format(value) : pricePrecision.format(value)}
              tick={{ fontSize: 11, fill: 'currentColor' }} />
            <Tooltip formatter={(value) => typeof value === 'number' ? (indicator === 'volume' ? volumeFormat.format(value) : pricePrecision.format(value)) : '—'} />
            {indicator === 'volume' && <Bar dataKey="volume" name={tr('成交量', 'Volume')} shape={VolumeBar} isAnimationActive={false} />}
            {indicator === 'rsi' && <>
              <ReferenceLine y={30} stroke="currentColor" strokeDasharray="4 4" />
              <ReferenceLine y={70} stroke="currentColor" strokeDasharray="4 4" />
              <Line dataKey="rsi" name="RSI 14" stroke="#c78a27" dot={false} isAnimationActive={false} />
            </>}
            {indicator === 'macd' && <>
              <ReferenceLine y={0} stroke="currentColor" />
              <Bar dataKey="macd" name="MACD" shape={MacdBar} isAnimationActive={false} />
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
