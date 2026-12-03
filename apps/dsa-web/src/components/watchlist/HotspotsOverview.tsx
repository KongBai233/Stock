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

  return (
    <Card className="min-w-0">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-lg font-semibold text-foreground">{tr('A 股热点', 'A-share hotspots')}</h3>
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
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/60 bg-muted/25 px-2.5 py-1.5 text-xs">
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
                ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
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
        <p role="alert" className="mb-2 text-xs text-rose-500">
          {tr('热点刷新失败，请稍后重试。', 'Failed to refresh hotspots. Please try again later.')}
        </p>
      ) : null}

      {result === undefined && <p role="status" className="text-sm text-secondary-text">{tr('正在读取热点快照…', 'Reading the hotspot snapshot…')}</p>}
      {result === 'disabled' && <p className="text-sm text-secondary-text">{tr('选股未启用或暂不可用。', 'Screening is disabled or unavailable.')}</p>}
      {result === 'error' && <p role="alert" className="text-sm text-secondary-text">{tr('热点快照读取失败，请刷新重试。', 'Could not read the hotspot snapshot. Refresh to retry.')}</p>}
      {typeof result === 'object' && (topics.length ? (
        <ul className="divide-y divide-border/70">
          {topics.map((row) => <li key={row.topic} className="py-2 first:pt-0">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3">
              <Link to={hotspotLink(row.topic)} className="break-words text-sm font-medium text-primary hover:underline">
                {row.name || row.topic}
              </Link>
              {row.heatScore != null && Number.isFinite(row.heatScore)
                && <span className="text-xs font-medium tabular-nums text-secondary-text">{tr('热度', 'Heat')} {number.format(row.heatScore)}</span>}
            </div>
            <HotspotObservation row={row} snapshot={result} />
          </li>)}
        </ul>
      ) : <p className="text-sm text-secondary-text">{tr('暂无热点快照，可在选股页刷新。', 'No hotspot snapshot yet. Refresh it on the screening page.')}</p>)}
      <Link to={hotspotLink()} className="mt-2.5 inline-block text-sm text-primary hover:underline">
        {tr('打开热点选股', 'Open hotspot screening')}
      </Link>
    </Card>
  );
}
