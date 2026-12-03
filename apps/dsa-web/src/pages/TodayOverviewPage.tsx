import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { consensusApi } from '../api/consensus';
import { monitoringApi } from '../api/monitoring';
import { paperTradingApi } from '../api/paperTrading';
import { portfolioApi } from '../api/portfolio';
import { Card, Loading, PageHeader } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { getMarketPhaseLabel, isActiveTradingPhase } from '../utils/marketPhase';
import { normalizeHoldingKey, type WatchlistHoldingInfo } from '../utils/stockCode';
import WatchlistOverview from '../components/watchlist/WatchlistOverview';
import HotspotsOverview from '../components/watchlist/HotspotsOverview';

export const AUTO_REFRESH_STORAGE_KEY = 'dsa.today.autoRefreshSeconds';
type AutoRefreshSeconds = 0 | 30 | 60;

function readAutoRefreshPreference(): AutoRefreshSeconds {
  if (typeof window === 'undefined') return 0;
  try {
    const raw = window.localStorage.getItem(AUTO_REFRESH_STORAGE_KEY);
    return raw === '30' ? 30 : raw === '60' ? 60 : 0;
  } catch {
    return 0;
  }
}

async function readOverview() {
  return Promise.allSettled([
    monitoringApi.getStatus(),
    portfolioApi.getSnapshot({ includePaper: false }).then(async (snapshot) => {
      const [reconciliations, risks] = await Promise.all([
        Promise.allSettled(snapshot.accounts.map(async (account) => {
          const { items } = await portfolioApi.listReconciliations(account.accountId, { pageSize: 1 });
          return { account: account.accountName, status: items[0]?.status };
        })),
        Promise.allSettled(snapshot.accounts.map((account) => portfolioApi.getRisk({ accountId: account.accountId }))),
      ]);
      return { snapshot, reconciliations, risks };
    }),
    consensusApi.listRuns({ page: 1, pageSize: 1 }).then(async ({ items }) => {
      const latest = items[0];
      if (!latest) return null;
      const detail = await consensusApi.getRun(latest.id);
      return { latest, dissent: detail.result?.strongestDissent };
    }),
    Promise.all([paperTradingApi.accounts(), paperTradingApi.safety()]),
    portfolioApi.getSnapshot({ includePaper: true }),
  ] as const);
}

function value<T>(result: PromiseSettledResult<T>): T | undefined {
  return result.status === 'fulfilled' ? result.value : undefined;
}

export default function TodayOverviewPage() {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [snapshot, setSnapshot] = useState<Awaited<ReturnType<typeof readOverview>>>();
  const [refresh, setRefresh] = useState(0);
  const [quoteRefresh, setQuoteRefresh] = useState(0);
  const [autoRefreshSeconds, setAutoRefreshSeconds] = useState<AutoRefreshSeconds>(readAutoRefreshPreference);
  const [lastAutoRefreshAt, setLastAutoRefreshAt] = useState<Date | null>(null);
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
    let active = true;
    void readOverview().then((result) => { if (active) setSnapshot(result); });
    return () => { active = false; };
  }, [refresh]);

  const unavailable = tr('暂不可用', 'Unavailable');
  const monitoring = snapshot && value(snapshot[0]);
  const portfolio = snapshot && value(snapshot[1]);
  const consensus = snapshot && value(snapshot[2]);
  const paper = snapshot && value(snapshot[3]);
  const portfolioSnapshot = portfolio?.snapshot;

  const isCnTrading = Boolean(
    monitoring?.marketSessions?.some((session) => session.market === 'cn' && isActiveTradingPhase(session.phase)),
  );
  const isAnyMarketTrading = Boolean(
    monitoring?.marketSessions?.some((session) => isActiveTradingPhase(session.phase)),
  );

  useEffect(() => {
    if (autoRefreshSeconds === 0 || !isAnyMarketTrading || !isVisible) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      setQuoteRefresh((previous) => previous + 1);
      setLastAutoRefreshAt(new Date());
    }, autoRefreshSeconds * 1000);
    return () => window.clearInterval(timer);
  }, [autoRefreshSeconds, isAnyMarketTrading, isVisible]);

  const handleAutoRefreshChange = (seconds: AutoRefreshSeconds) => {
    setAutoRefreshSeconds(seconds);
    try {
      window.localStorage.setItem(AUTO_REFRESH_STORAGE_KEY, String(seconds));
    } catch {
      // ignore storage errors
    }
  };

  const holdingsByCode = useMemo(() => {
    const snapAll = snapshot && value(snapshot[4]);
    const snapReal = snapshot && value(snapshot[1])?.snapshot;
    const sourceSnapshot = snapAll ?? snapReal;
    if (!sourceSnapshot?.accounts) return undefined;
    const map: Record<string, WatchlistHoldingInfo> = {};
    for (const account of sourceSnapshot.accounts) {
      const isPaper = account.broker === 'paper';
      for (const pos of account.positions ?? []) {
        if (!pos.quantity || pos.quantity <= 0) continue;
        const key = normalizeHoldingKey(pos.symbol, pos.market);
        const existing = map[key] ?? {
          realQuantity: 0,
          paperQuantity: 0,
          realPnlPct: null,
          paperPnlPct: null,
        };
        const pnl = pos.unrealizedPnlPct != null && Number.isFinite(pos.unrealizedPnlPct) ? pos.unrealizedPnlPct : null;
        if (isPaper) {
          existing.paperQuantity += pos.quantity;
          if (pnl != null) existing.paperPnlPct = pnl;
        } else {
          existing.realQuantity += pos.quantity;
          if (pnl != null) existing.realPnlPct = pnl;
        }
        map[key] = existing;
      }
    }
    return map;
  }, [snapshot]);

  const amount = (number: number) => new Intl.NumberFormat(language, { maximumFractionDigits: 2 }).format(number);
  const dataIssues = [
    ...monitoring?.cursors.flatMap((item) => item.lastError ? [`${tr('数据异常', 'Data issue')} · ${item.jobKey} · ${item.lastError}`] : []) ?? [],
    ...portfolioSnapshot?.limitations ?? [],
    ...(snapshot?.some((item) => item.status === 'rejected')
      || portfolio?.reconciliations.some((item) => item.status === 'rejected') || portfolio?.risks.some((item) => item.status === 'rejected')
      ? [tr('部分数据加载失败。', 'Some data could not be loaded.')] : []),
  ];
  const reconciliationIssues = portfolio?.reconciliations.flatMap((item) => {
    const record = value(item);
    return record?.status === 'blocking' ? [`${tr('对账未通过', 'Reconciliation blocked')} · ${record.account}`] : [];
  }) ?? [];
  const riskTriggered = portfolio?.risks.some((item) => {
    const risk = value(item);
    return risk && (risk.concentration.alert || risk.sectorConcentration.alert || risk.drawdown.alert
      || risk.stopLoss.nearAlert || risk.stopLoss.triggeredCount > 0 || (risk.decisionSignalRisk?.total ?? 0) > 0);
  });
  const priorities = [
    ...dataIssues, ...reconciliationIssues,
    ...(riskTriggered ? [tr('持仓风险已触发', 'Portfolio risk flagged')] : []),
    ...(paper?.[1]?.killSwitch ? [tr('模拟盘全局急停已触发', 'Global paper kill switch engaged')] : []),
    ...(consensus?.dissent ? [`${tr('最强反方', 'Strongest dissent')} · ${consensus.dissent}`] : []),
  ];
  const priorityLabel = tr('优先事项', 'Priorities');
  const lastRefreshTimeStr = lastAutoRefreshAt
    ? new Intl.DateTimeFormat(language, { timeStyle: 'medium', timeZone: 'Asia/Shanghai' }).format(lastAutoRefreshAt)
    : null;

  return (
    <div className="mx-auto grid w-full max-w-[1520px] min-w-0 gap-5 px-4 py-6 sm:px-6">
      <PageHeader
        title={tr('今日总览', 'Today overview')}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5 rounded-xl border border-border/70 bg-card/70 px-2.5 py-1 text-xs">
              <label htmlFor="overview-auto-refresh" className="text-secondary-text">
                {tr('自动刷新', 'Auto refresh')}
              </label>
              <select
                id="overview-auto-refresh"
                aria-label={tr('自动刷新', 'Auto refresh')}
                value={String(autoRefreshSeconds)}
                onChange={(event) => handleAutoRefreshChange(Number(event.target.value) as AutoRefreshSeconds)}
                className="bg-transparent font-medium text-foreground focus:outline-none"
              >
                <option value="0">{tr('关闭', 'Off')}</option>
                <option value="30">{tr('30 秒', '30s')}</option>
                <option value="60">{tr('60 秒', '60s')}</option>
              </select>
              {autoRefreshSeconds > 0 ? (
                <span className={`ml-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                  isAnyMarketTrading
                    ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
                    : 'bg-muted text-secondary-text'
                }`}>
                  {isAnyMarketTrading
                    ? tr(
                        `盘中每 ${autoRefreshSeconds} 秒自动刷新${lastRefreshTimeStr ? ` · 上次 ${lastRefreshTimeStr}` : ''}`,
                        `Every ${autoRefreshSeconds}s${lastRefreshTimeStr ? ` · ${lastRefreshTimeStr}` : ''}`,
                      )
                    : tr('盘后已暂停', 'Paused after hours')}
                </span>
              ) : null}
            </div>
            <button type="button" className="btn-secondary" disabled={!snapshot} onClick={() => {
              setSnapshot(undefined);
              setRefresh((previous) => previous + 1);
            }}>{tr('刷新', 'Refresh')}</button>
          </div>
        }
      />

      {!snapshot ? (
        <Loading label={tr('正在加载总览', 'Loading overview')} />
      ) : (
        <section
          aria-label={tr('全局状态概览', 'Global status overview')}
          className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5"
        >
          <Card padding="sm" className="min-w-0">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-secondary-text">{tr('交易时段', 'Market sessions')}</span>
              <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${
                monitoring?.enabled
                  ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
                  : 'bg-muted text-secondary-text'
              }`}>
                {monitoring
                  ? monitoring.enabled ? tr('监控已启用', 'Monitoring enabled') : tr('监控已停用', 'Monitoring disabled')
                  : unavailable}
              </span>
            </div>
            <ul className="mt-2 space-y-1 text-xs font-medium text-foreground">
              {(['cn', 'hk'] as const).map((market) => {
                const session = monitoring?.marketSessions?.find((item) => item.market === market);
                return <li key={market}>{market.toUpperCase()} · {getMarketPhaseLabel(session?.phase ?? 'unknown', language)}</li>;
              })}
            </ul>
          </Card>

          <Card padding="sm" className="min-w-0">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-secondary-text">{priorityLabel}</span>
              <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold tabular-nums ${
                priorities.length > 0
                  ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                  : 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
              }`}>
                {priorities.length}
              </span>
            </div>
            <p className="mt-2 truncate text-xs text-foreground" title={priorities[0] ?? ''}>
              {priorities[0] ?? tr('当前无优先事项。', 'No priorities reported.')}
            </p>
            <a href="#overview-priorities" className="mt-2 inline-block text-xs text-primary hover:underline">
              {tr('查看详情', 'View details')}
            </a>
          </Card>

          <Card padding="sm" className="min-w-0">
            <span className="text-xs font-medium text-secondary-text">{tr('投资组合', 'Portfolio')}</span>
            {portfolioSnapshot && portfolioSnapshot.currency ? (
              <div className="mt-1.5 space-y-0.5">
                <p className="text-base font-semibold tabular-nums text-foreground">
                  {portfolioSnapshot.currency} {amount(portfolioSnapshot.totalEquity)}
                </p>
                <p className="text-xs tabular-nums text-secondary-text">
                  {tr('现金', 'Cash')} {portfolioSnapshot.currency} {amount(portfolioSnapshot.totalCash)}
                </p>
              </div>
            ) : (
              <p className="mt-2 text-xs text-secondary-text">{unavailable}</p>
            )}
            <Link className="mt-2 inline-block text-xs text-primary hover:underline" to="/portfolio">
              {tr('查看投资组合', 'View portfolio')}
            </Link>
          </Card>

          <Card padding="sm" className="min-w-0">
            <span className="text-xs font-medium text-secondary-text">{tr('生效中的告警', 'Active alerts')}</span>
            <p className="mt-1.5 text-lg font-semibold tabular-nums text-foreground">
              {monitoring?.alertStates.active ?? unavailable}
            </p>
            <Link className="mt-2 inline-block text-xs text-primary hover:underline" to="/alerts">
              {tr('查看告警', 'View alerts')}
            </Link>
          </Card>

          <Card padding="sm" className="col-span-2 min-w-0 sm:col-span-1">
            <span className="text-xs font-medium text-secondary-text">{tr('模拟盘', 'Paper trading')}</span>
            <p className="mt-1.5 text-sm font-medium text-foreground">
              {paper ? `${paper[0].length} ${tr('个模拟盘账户', 'paper accounts')}` : unavailable}
            </p>
            <Link className="mt-2 inline-block text-xs text-primary hover:underline" to="/paper-trading">
              {tr('打开模拟盘', 'Open paper trading')}
            </Link>
          </Card>
        </section>
      )}

      <div className="grid min-w-0 gap-5 lg:grid-cols-[minmax(0,1.65fr)_minmax(320px,1fr)] lg:items-start">
        <div className="min-w-0">
          <WatchlistOverview refresh={refresh} quoteRefresh={quoteRefresh} holdingsByCode={holdingsByCode} />
        </div>

        <div className="grid min-w-0 gap-5">
          <HotspotsOverview refresh={refresh} isCnTrading={isCnTrading} />

          {snapshot ? (
            <>
              <div id="overview-priorities" className="min-w-0">
                <Card className="min-w-0">
                  <div className="mb-3 flex items-center justify-between gap-2">
                    <h2 className="font-semibold text-foreground">{priorityLabel}</h2>
                    {priorities.length > 0 ? (
                      <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-xs font-semibold tabular-nums text-amber-700 dark:text-amber-300">
                        {priorities.length}
                      </span>
                    ) : null}
                  </div>
                  {priorities.length === 0 ? (
                    <p className="text-sm text-secondary-text">{tr('当前无优先事项。', 'No priorities reported.')}</p>
                  ) : (
                    <ul aria-label={priorityLabel} className="space-y-2 break-words text-sm">
                      {priorities.map((item, index) => (
                        <li key={`${index}-${item}`} className="rounded-lg border border-border/60 bg-muted/30 px-3 py-2">
                          {item}
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              </div>

              <Card title={tr('最新共识', 'Latest consensus')} className="min-w-0">
                {consensus ? (
                  <Link
                    className="inline-flex items-center gap-1.5 break-words text-sm font-medium text-primary hover:underline"
                    to={`/securities/${consensus.latest.subjectMarket}/${encodeURIComponent(consensus.latest.subjectSymbol)}`}
                  >
                    {consensus.latest.subjectMarket.toUpperCase()} · {consensus.latest.subjectSymbol}
                  </Link>
                ) : (
                  <p className="text-sm text-secondary-text">
                    {consensus === null ? tr('暂无共识记录。', 'No consensus runs yet.') : unavailable}
                  </p>
                )}
              </Card>
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
