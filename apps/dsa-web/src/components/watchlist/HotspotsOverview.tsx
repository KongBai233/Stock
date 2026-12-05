import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Link } from 'react-router-dom';
import { screeningApi, type ScreeningHotspotsResponse } from '../../api/screening';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { hotspotLink } from '../../utils/hotspotObservation';
import { Card } from '../common';
import HotspotObservation from './HotspotObservation';

export const HOTSPOT_AUTO_SAMPLE_STORAGE_KEY = 'dsa.today.hotspotAutoSample';
const HOTSPOT_SAMPLE_INTERVAL_MS = 5 * 60 * 1000;

function readAutoSamplePreference(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    return window.localStorage.getItem(HOTSPOT_AUTO_SAMPLE_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export default function HotspotsOverview({
  refresh,
  isCnTrading = false,
}: {
  refresh: number;
  isCnTrading?: boolean;
}) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [result, setResult] = useState<ScreeningHotspotsResponse | 'disabled' | 'error'>();
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState(false);
  const [autoSample, setAutoSample] = useState<boolean>(readAutoSamplePreference);
  const [isVisible, setIsVisible] = useState<boolean>(
    () => typeof document === 'undefined' || document.visibilityState === 'visible',
  );

  useEffect(() => {
    if (typeof document === 'undefined') return undefined;
    const handleVisibility = () => setIsVisible(document.visibilityState === 'visible');
    document.addEventListener('visibilitychange', handleVisibility);
    return () => document.removeEventListener('visibilitychange', handleVisibility);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setRefreshError(false);
    async function load() {
      try {
        const status = await screeningApi.getStatus();
        if (controller.signal.aborted) return;
        const response = status.enabled && status.available
          ? await screeningApi.getHotspots({ top: 5 }, controller.signal)
          : 'disabled';
        if (!controller.signal.aborted) setResult(response);
      } catch {
        if (!controller.signal.aborted) setResult('error');
      }
    }
    void load();
    return () => controller.abort();
  }, [refresh]);

  const canRefresh = result !== undefined && result !== 'disabled';

  useEffect(() => {
    if (!autoSample || !isCnTrading || !isVisible || !canRefresh) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      void screeningApi.getHotspots({ top: 5, refresh: true })
        .then((response) => {
          setResult(response);
          setRefreshError(false);
        })
        .catch(() => {
          setRefreshError(true);
        });
    }, HOTSPOT_SAMPLE_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [autoSample, canRefresh, isCnTrading, isVisible]);

  function toggleAutoSample(checked: boolean) {
    setAutoSample(checked);
    try {
      window.localStorage.setItem(HOTSPOT_AUTO_SAMPLE_STORAGE_KEY, checked ? 'true' : 'false');
    } catch {
      // ignore storage errors
    }
  }

  async function handleManualRefresh() {
    if (refreshing || result === 'disabled') return;
    setRefreshing(true);
    setRefreshError(false);
    try {
      const response = await screeningApi.getHotspots({ top: 5, refresh: true });
      setResult(response);
    } catch {
      setRefreshError(true);
    } finally {
      setRefreshing(false);
    }
  }

  const topics = typeof result === 'object' ? result.hotspots.slice(0, 5) : [];
  const number = new Intl.NumberFormat(language, { maximumFractionDigits: 1 });
  const maxHeat = Math.max(1, ...topics.map((row) => (row.heatScore != null && Number.isFinite(row.heatScore) ? row.heatScore : 0)));

  return (
    <Card className="min-w-0">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-lg font-semibold tracking-tight text-foreground">{tr('A 股热点', 'A-share hotspots')}</h3>
        {canRefresh ? (
          <button
            type="button"
            className="btn-secondary inline-flex items-center gap-1.5 px-2.5 py-1 text-xs"
            disabled={refreshing}
            onClick={() => void handleManualRefresh()}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>{refreshing ? tr('刷新中…', 'Refreshing...') : tr('刷新热点', 'Refresh hotspots')}</span>
          </button>
        ) : null}
      </div>

      {canRefresh ? (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/50 bg-elevated/40 px-3 py-1.5 text-xs">
          <label className="inline-flex cursor-pointer items-center gap-1.5 text-secondary-text">
            <input
              type="checkbox"
              checked={autoSample}
              onChange={(event) => toggleAutoSample(event.target.checked)}
              className="h-3.5 w-3.5 accent-primary"
            />
            <span>{tr('盘中自动采样', 'Auto-sample')}</span>
          </label>
          {autoSample ? (
            <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
              isCnTrading
                ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                : 'bg-muted text-secondary-text'
            }`}>
              {isCnTrading
                ? tr('每 5 分钟采样', 'Every 5m')
                : tr('盘后暂停采样', 'Sampling paused after hours')}
            </span>
          ) : null}
        </div>
      ) : null}

      {refreshError ? (
        <p role="alert" className="mb-2 text-xs text-rose-700 dark:text-rose-300">
          {tr('热点刷新失败，请稍后重试。', 'Failed to refresh hotspots. Please try again later.')}
        </p>
      ) : null}

      {result === undefined && <p role="status" className="text-sm text-secondary-text">{tr('正在读取热点快照…', 'Reading the hotspot snapshot…')}</p>}
      {result === 'disabled' && <p className="text-sm text-secondary-text">{tr('选股未启用或暂不可用。', 'Screening is disabled or unavailable.')}</p>}
      {result === 'error' && <p role="alert" className="text-sm text-secondary-text">{tr('热点快照读取失败，请刷新重试。', 'Could not read the hotspot snapshot. Refresh to retry.')}</p>}
      {typeof result === 'object' && (topics.length ? (
        <ul className="divide-y divide-border/40">
          {topics.map((row, index) => <li key={row.topic} className="py-2.5 first:pt-0 last:pb-0">
            <div className="flex items-center justify-between gap-3">
              <span className="flex min-w-0 items-center gap-2">
                <span aria-hidden="true" className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md border border-border/50 bg-elevated/60 text-[10px] font-semibold tabular-nums text-secondary-text">{index + 1}</span>
                <Link to={hotspotLink(row.topic)} className="break-words text-sm font-medium text-foreground transition-colors hover:text-primary">
                  {row.name || row.topic}
                </Link>
              </span>
              {row.heatScore != null && Number.isFinite(row.heatScore)
                && <span className="shrink-0 rounded-full border border-cyan/25 bg-cyan/10 px-2 py-0.5 text-[11px] font-semibold tabular-nums text-cyan">{tr('热度', 'Heat')} {number.format(row.heatScore)}</span>}
            </div>
            {row.heatScore != null && Number.isFinite(row.heatScore)
              && <div aria-hidden="true" className="mt-1.5 h-1 overflow-hidden rounded-full bg-border/40"><div className="h-full rounded-full bg-gradient-to-r from-cyan/50 to-cyan/90" style={{ width: `${Math.max(4, Math.min(100, (row.heatScore / maxHeat) * 100))}%` }} /></div>}
            <div className="mt-1.5"><HotspotObservation row={row} snapshot={result} /></div>
          </li>)}
        </ul>
      ) : <p className="text-sm text-secondary-text">{tr('暂无热点快照，可在选股页刷新。', 'No hotspot snapshot yet. Refresh it on the screening page.')}</p>)}
      <Link to={hotspotLink()} className="mt-3 inline-block text-sm font-medium text-primary hover:underline">
        {tr('打开热点选股', 'Open hotspot screening')}
      </Link>
    </Card>
  );
}
