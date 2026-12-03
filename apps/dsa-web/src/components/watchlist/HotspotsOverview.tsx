import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { screeningApi, type ScreeningHotspotsResponse } from '../../api/screening';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { hotspotLink } from '../../utils/hotspotObservation';
import { Card } from '../common';
import HotspotObservation from './HotspotObservation';

export default function HotspotsOverview({ refresh }: { refresh: number }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [result, setResult] = useState<ScreeningHotspotsResponse | 'disabled' | 'error'>();

  useEffect(() => {
    const controller = new AbortController();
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

  const topics = typeof result === 'object' ? result.hotspots.slice(0, 5) : [];
  const number = new Intl.NumberFormat(language, { maximumFractionDigits: 1 });
  return (
    <Card title={tr('A 股热点', 'A-share hotspots')} className="min-w-0">
      {result === undefined && <p role="status" className="text-sm text-secondary-text">{tr('正在读取热点快照…', 'Reading the hotspot snapshot…')}</p>}
      {result === 'disabled' && <p className="text-sm text-secondary-text">{tr('选股未启用或暂不可用。', 'Screening is disabled or unavailable.')}</p>}
      {result === 'error' && <p role="alert" className="text-sm text-secondary-text">{tr('热点快照读取失败，请刷新重试。', 'Could not read the hotspot snapshot. Refresh to retry.')}</p>}
      {typeof result === 'object' && (topics.length ? (
        <ul className="divide-y divide-border">
          {topics.map((row) => <li key={row.topic} className="py-2 first:pt-0">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3">
              <Link to={hotspotLink(row.topic)} className="break-words text-sm font-medium text-primary hover:underline">
                {row.name || row.topic}
              </Link>
              {row.heatScore != null && Number.isFinite(row.heatScore)
                && <span className="text-sm tabular-nums">{tr('热度', 'Heat')} {number.format(row.heatScore)}</span>}
            </div>
            <HotspotObservation row={row} snapshot={result} />
          </li>)}
        </ul>
      ) : <p className="text-sm text-secondary-text">{tr('暂无热点快照，可在选股页刷新。', 'No hotspot snapshot yet. Refresh it on the screening page.')}</p>)}
      <Link to={hotspotLink()} className="mt-2 inline-block text-sm text-primary hover:underline">
        {tr('打开热点选股', 'Open hotspot screening')}
      </Link>
    </Card>
  );
}
