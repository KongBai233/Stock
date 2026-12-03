import type { ScreeningHotspot, ScreeningHotspotsResponse } from '../api/screening';

const MARKET_TIME_ZONE = 'Asia/Shanghai';
const marketDateFormat = new Intl.DateTimeFormat('sv-SE', {
  timeZone: MARKET_TIME_ZONE, year: 'numeric', month: '2-digit', day: '2-digit',
});

export function hotspotLink(topic?: string) {
  const query = new URLSearchParams(topic ? { topic } : { hotspots: '1' });
  return `/screening?${query.toString()}#screening-hotspots`;
}

export function hotspotObservation(row: ScreeningHotspot, snapshot?: ScreeningHotspotsResponse) {
  // Retained rows may come from an earlier snapshot, so the envelope's time does not describe them.
  const timestamp = row.observedAt ?? row.cachedAt ?? (row.retainedFromCache
    ? null : snapshot?.snapshotAt ?? snapshot?.cachedAt);
  const date = timestamp ? new Date(timestamp) : undefined;
  const observationTime = date && Number.isFinite(date.valueOf()) ? date : null;
  const observedDate = row.tradeDate ?? (observationTime && marketDateFormat.format(observationTime));
  const currentSession = snapshot?.marketSessionDate;
  const isOld = Boolean(row.stale || row.qualityStatus === 'stale' || row.retainedFromCache || snapshot?.stale
    || (observedDate && currentSession && observedDate < currentSession));
  const isLimited = Boolean(row.fallbackUsed || snapshot?.fallbackUsed || row.qualityStatus === 'failed');
  return {
    observationTime,
    isOld,
    isLimited,
    heatChange: !isOld && !isLimited && row.tradeDate && row.heatChange && Number.isFinite(row.heatChange.delta)
      ? row.heatChange : undefined,
  };
}

export function formatHotspotObservationTime(date: Date, language: string, clockOnly = false) {
  return new Intl.DateTimeFormat(language, {
    timeZone: MARKET_TIME_ZONE, dateStyle: clockOnly ? undefined : 'short', timeStyle: 'short',
  }).format(date);
}
