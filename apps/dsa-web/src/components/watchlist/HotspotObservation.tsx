import type { ScreeningHotspot, ScreeningHotspotsResponse } from '../../api/screening';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { formatHotspotObservationTime, hotspotObservation } from '../../utils/hotspotObservation';

export default function HotspotObservation({ row, snapshot }: { row: ScreeningHotspot; snapshot?: ScreeningHotspotsResponse }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const { observationTime, isOld, isLimited, heatChange } = hotspotObservation(row, snapshot);
  const previous = heatChange ? new Date(heatChange.previousObservedAt) : undefined;
  const previousTime = previous && Number.isFinite(previous.valueOf()) ? previous : undefined;
  const isObservationTime = row.observedAt || (!row.cachedAt && !row.retainedFromCache && snapshot?.snapshotAt);
  const deltaText = heatChange && new Intl.NumberFormat(language, {
    maximumFractionDigits: 1, signDisplay: 'exceptZero',
  }).format(heatChange.delta);
  return (
    <div className="flex flex-wrap gap-x-2 gap-y-0.5 text-xs text-secondary-text">
      {isOld && <span className="font-medium text-warning">{tr('旧缓存', 'Older snapshot')}</span>}
      {isLimited && !isOld && <span className="font-medium text-warning">{tr('降级数据', 'Limited data')}</span>}
      {observationTime
        ? <time dateTime={observationTime.toISOString()}>
          {isObservationTime ? tr('采集', 'Observed') : tr('缓存', 'Cached')} {formatHotspotObservationTime(observationTime, language)}
        </time>
        : <span>{tr('快照时间未知', 'Snapshot time unknown')}</span>}
      {heatChange
        ? <>
          <span className="font-medium text-foreground">{tr('同日热度', 'Same-session heat')} {deltaText} {tr('分', 'pts')}</span>
          {previousTime && <time dateTime={previousTime.toISOString()}>
            {tr('对比', 'vs.')} {formatHotspotObservationTime(previousTime, language, true)}
          </time>}
        </>
        : <span>{tr('可比数据不足', 'No comparable snapshot')}</span>}
    </div>
  );
}
