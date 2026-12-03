import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Play } from 'lucide-react';
import type { ScreeningHotspotDetail, ScreeningHotspotStock } from '../../api/screening';
import { systemConfigApi } from '../../api/systemConfig';
import { getSecurityWorkspacePath, normalizeStockCode } from '../../utils/stockCode';
import { formatHotspotObservationTime } from '../../utils/hotspotObservation';

const VOLUME_RATIO_THRESHOLD = 2;
const ROLE_LABELS: Record<string, string> = {
  core_leader: '核心龙头', follower: '助攻', laggard: '掉队', leader: '核心龙头', secondary: '补涨',
};
type StockFilter = 'all' | 'watchlist' | 'volume';

function stockIdentity(stock: ScreeningHotspotStock) {
  return normalizeStockCode(stock.code ?? '').toUpperCase();
}

export default function HotspotStocks({ detail, onAnalyze }: {
  detail: ScreeningHotspotDetail;
  onAnalyze: (stock: ScreeningHotspotStock) => void;
}) {
  const [filter, setFilter] = useState<StockFilter>('all');
  const [watchlist, setWatchlist] = useState<Set<string> | 'error'>();
  const readWatchlist = filter === 'watchlist' && watchlist === undefined;
  useEffect(() => {
    if (!readWatchlist) return;
    let active = true;
    void systemConfigApi.getWatchlist().then((codes) => {
      if (active) setWatchlist(new Set(codes.map((code) => normalizeStockCode(code).toUpperCase())));
    }).catch(() => {
      if (active) setWatchlist('error');
    });
    return () => { active = false; };
  }, [readWatchlist]);

  const byCode = new Map<string, ScreeningHotspotStock>();
  for (const stock of detail.stocks ?? []) {
    const code = stockIdentity(stock);
    const key = code || stock.name;
    if (key && !byCode.has(key)) byCode.set(key, stock);
  }
  const stocks = [...byCode.values()];
  const hasVolume = (stock: ScreeningHotspotStock): stock is ScreeningHotspotStock & { volumeRatio: number } =>
    stock.volumeRatio != null && Number.isFinite(stock.volumeRatio) && stock.volumeRatio > 0;
  const volumeSamples = stocks.filter(hasVolume);
  const volume = volumeSamples.filter((stock) => stock.volumeRatio >= VOLUME_RATIO_THRESHOLD)
    .sort((left, right) => right.volumeRatio - left.volumeRatio);
  const hits = watchlist instanceof Set ? stocks.filter((stock) => watchlist.has(stockIdentity(stock))) : [];
  const visible = filter === 'watchlist' ? hits : filter === 'volume' ? volume : stocks.slice(0, 10);
  const choices: [StockFilter, string][] = [['all', '概念股'], ['watchlist', '自选命中'], ['volume', '放量异动']];
  const detailTime = detail.cachedAt ? new Date(detail.cachedAt) : undefined;
  const cacheTime = detailTime && Number.isFinite(detailTime.valueOf()) ? formatHotspotObservationTime(detailTime, 'zh-CN') : null;
  const retained = detail.stale || detail.cacheUsed || detail.fallbackUsed;

  const emptyText = filter === 'watchlist'
    ? watchlist === 'error' ? '自选列表读取失败。' : watchlist === undefined ? '正在读取自选…' : '当前概念股样本未命中自选。'
    : filter === 'volume'
      ? volumeSamples.length === 0 ? '当前概念股样本未提供量比。' : '当前样本暂无量比达到 2 倍的标的。'
      : '暂无可用概念股样本。';

  return (
    <div className="min-w-0">
      <div aria-label="概念股筛选" role="group" className="mb-2 flex flex-wrap gap-2">
        {choices.map(([value, label]) => <button key={value} type="button" aria-pressed={filter === value}
          onClick={() => setFilter(value)}
          className={`rounded-lg border px-2.5 py-1 text-xs font-semibold ${filter === value
            ? 'border-cyan/40 bg-cyan/10 text-foreground' : 'border-border bg-card text-secondary-text'}`}>
          {label}
        </button>)}
      </div>
      <p className="mb-2 text-[11px] text-secondary-text">
        {filter === 'volume' ? '量比 ≥ 2 倍，按量比从高到低' : `当前题材覆盖 ${stocks.length} 只概念股样本`}
        {retained ? ` · 缓存或降级样本${cacheTime ? `（缓存于 ${cacheTime}）` : ''}` : ''}
      </p>
      {visible.length === 0 ? <p role={watchlist === 'error' && filter === 'watchlist' ? 'alert' : 'status'}
        className="text-xs text-secondary-text">
        {emptyText}{filter === 'watchlist' && watchlist === 'error' && <button type="button"
          onClick={() => setWatchlist(undefined)} className="ml-2 text-primary hover:underline">重试</button>}
      </p> : <div className="grid gap-2 sm:grid-cols-2">
        {visible.map((stock) => {
          const code = stockIdentity(stock);
          const path = getSecurityWorkspacePath(code);
          const label = stock.name || stock.code || '—';
          const role = stock.role?.trim();
          const matches = watchlist instanceof Set && watchlist.has(code);
          return <div key={code || label} className="min-w-0 rounded-lg border border-border/70 bg-card/80 p-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0 break-words">
                {path ? <Link to={path} aria-label={`查看 ${label}`} className="text-xs font-semibold text-primary hover:underline">{label}</Link>
                  : <p className="text-xs font-semibold text-foreground">{label}</p>}
                <p className="mt-1 text-[11px] text-secondary-text">{stock.code || '—'}</p>
              </div>
              <div className="flex flex-wrap items-center gap-1">
                <span className="rounded-full bg-cyan/10 px-2 py-1 text-[11px] font-semibold text-cyan">
                  {role ? ROLE_LABELS[role.toLowerCase()] || role : '概念股'}
                </span>
                {matches && <span className="rounded-full bg-orange-500/10 px-2 py-1 text-[11px] font-semibold text-orange-500">自选</span>}
                {stock.code && <button type="button" aria-label={`分析 ${label}`}
                  className="inline-flex h-7 items-center gap-1 rounded-full border border-cyan/30 bg-cyan/10 px-2 text-[11px] font-semibold text-cyan hover:bg-cyan/15"
                  onClick={() => onAnalyze(stock)}>
                  <Play className="h-3 w-3" />分析
                </button>}
              </div>
            </div>
            <p className="mt-2 text-[11px] text-secondary-text">
              涨跌幅 {stock.changePct != null && Number.isFinite(stock.changePct) ? `${stock.changePct.toFixed(2)}%` : '暂无行情'}
              {' · '}热度 {stock.hotStockScore != null && Number.isFinite(stock.hotStockScore) ? stock.hotStockScore.toFixed(0) : '—'}
              {hasVolume(stock) && ` · 量比 ${stock.volumeRatio.toFixed(2)} 倍`}
            </p>
          </div>;
        })}
      </div>}
    </div>
  );
}
