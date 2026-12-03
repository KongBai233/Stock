import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { consensusApi } from '../api/consensus';
import { monitoringApi } from '../api/monitoring';
import { paperTradingApi } from '../api/paperTrading';
import { portfolioApi } from '../api/portfolio';
import { Card, Loading, PageHeader } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { getMarketPhaseLabel } from '../utils/marketPhase';
import WatchlistOverview from '../components/watchlist/WatchlistOverview';
import HotspotsOverview from '../components/watchlist/HotspotsOverview';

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

  return (
    <div className="mx-auto grid w-full max-w-7xl min-w-0 gap-5 px-4 py-6 sm:px-6">
      <PageHeader title={tr('今日总览', 'Today overview')} actions={
        <button type="button" className="btn-secondary" disabled={!snapshot} onClick={() => {
          setSnapshot(undefined);
          setRefresh((previous) => previous + 1);
        }}>{tr('刷新', 'Refresh')}</button>
      } />
      <HotspotsOverview refresh={refresh} />
      <WatchlistOverview refresh={refresh} />
      {!snapshot ? <Loading label={tr('正在加载总览', 'Loading overview')} /> : <>
        <Card className="min-w-0">
          <h2 className="mb-3 font-semibold">{priorityLabel}</h2>
          {priorities.length === 0 ? <p className="text-sm text-secondary-text">{tr('当前无优先事项。', 'No priorities reported.')}</p> :
            <ul aria-label={priorityLabel} className="space-y-2 text-sm break-words">
              {priorities.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
            </ul>}
        </Card>
        <div className="grid min-w-0 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Card title={tr('交易时段', 'Market sessions')} className="min-w-0">
            <ul className="space-y-2 text-sm">
              {(['cn', 'hk'] as const).map((market) => {
                const session = monitoring?.marketSessions?.find((item) => item.market === market);
                return <li key={market}>{market.toUpperCase()} · {getMarketPhaseLabel(session?.phase ?? 'unknown', language)}</li>;
              })}
            </ul>
            <p className="mt-2 text-sm text-secondary-text">{monitoring
              ? monitoring.enabled ? tr('监控已启用', 'Monitoring enabled') : tr('监控已停用', 'Monitoring disabled')
              : unavailable}</p>
          </Card>
          <Card title={tr('投资组合', 'Portfolio')} className="min-w-0">
            {portfolioSnapshot && portfolioSnapshot.currency
              ? <dl className="space-y-1 text-sm">
                <div><dt>{tr('总权益', 'Total equity')}</dt><dd className="font-semibold tabular-nums">{portfolioSnapshot.currency} {amount(portfolioSnapshot.totalEquity)}</dd></div>
                <div><dt>{tr('现金', 'Cash')}</dt><dd className="tabular-nums">{portfolioSnapshot.currency} {amount(portfolioSnapshot.totalCash)}</dd></div>
              </dl> : <p className="text-sm text-secondary-text">{unavailable}</p>}
            <Link className="mt-3 inline-block text-sm text-primary" to="/portfolio">{tr('查看投资组合', 'View portfolio')}</Link>
          </Card>
          <Card title={tr('生效中的告警', 'Active alerts')}>
            <p className="text-lg font-semibold">{monitoring?.alertStates.active ?? unavailable}</p>
            <Link className="mt-3 inline-block text-sm text-primary" to="/alerts">{tr('查看告警', 'View alerts')}</Link>
          </Card>
          <Card title={tr('最新共识', 'Latest consensus')} className="min-w-0">
            {consensus ? <Link className="break-words text-sm text-primary" to={`/securities/${consensus.latest.subjectMarket}/${encodeURIComponent(consensus.latest.subjectSymbol)}`}>
              {consensus.latest.subjectMarket.toUpperCase()} · {consensus.latest.subjectSymbol}
            </Link> : <p className="text-sm text-secondary-text">{consensus === null ? tr('暂无共识记录。', 'No consensus runs yet.') : unavailable}</p>}
          </Card>
          <Card title={tr('模拟盘', 'Paper trading')}>
            <p className="text-sm">{paper ? `${paper[0].length} ${tr('个模拟盘账户', 'paper accounts')}` : unavailable}</p>
            <Link className="mt-3 inline-block text-sm text-primary" to="/paper-trading">{tr('打开模拟盘', 'Open paper trading')}</Link>
          </Card>
        </div>
      </>}
    </div>
  );
}
