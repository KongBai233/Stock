import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { alertsApi } from '../api/alerts';
import { historyApi } from '../api/history';
import { portfolioApi } from '../api/portfolio';
import { stocksApi } from '../api/stocks';
import { Card, Loading, PageHeader } from '../components/common';
import { ConsensusPanel } from '../components/consensus/ConsensusPanel';
import SecurityChart from '../components/watchlist/SecurityChart';
import { useUiLanguage } from '../contexts/UiLanguageContext';

type Market = 'cn' | 'hk';

async function readSecurity(market: Market, symbol: string) {
  const code = market === 'hk' ? `hk${symbol}` : symbol;
  return Promise.allSettled([
    stocksApi.dailyHistory(code, 240),
    portfolioApi.getSnapshot(),
    portfolioApi.getRisk(),
    historyApi.getList({ stockCode: code, limit: 1 }).then(async ({ items }) => {
      return items[0] ? (await historyApi.getNews(items[0].id, 5)).items : [];
    }),
    alertsApi.listTriggers({ target: code, pageSize: 5 }),
  ] as const);
}

function SecurityWorkspace({ market, symbol }: { market: Market; symbol: string }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [snapshot, setSnapshot] = useState<Awaited<ReturnType<typeof readSecurity>>>();

  useEffect(() => {
    let active = true;
    void readSecurity(market, symbol).then((result) => { if (active) setSnapshot(result); });
    return () => { active = false; };
  }, [market, symbol]);

  const read = <T,>(result: PromiseSettledResult<T>): T | undefined => result.status === 'fulfilled' ? result.value : undefined;
  const normalizeSymbol = (value: string) => market === 'hk' ? value.replace(/^hk/i, '').padStart(5, '0') : value;
  const matches = (item: { market: string; symbol: string }) => item.market === market && normalizeSymbol(item.symbol) === symbol;
  const quote = snapshot && read(snapshot[0]);
  const lastBar = quote?.data.reduce<NonNullable<typeof quote>['data'][number] | undefined>(
    (latest, row) => !latest || row.date > latest.date ? row : latest, undefined,
  );
  const positions = snapshot && read(snapshot[1])?.accounts.flatMap((account) =>
    account.positions.filter(matches).map((position) => ({ id: account.accountId, name: account.accountName, paper: account.broker === 'paper', position })));
  const riskSummary = snapshot && read(snapshot[2]);
  const risk = riskSummary?.stopLoss.items.filter((item) =>
    positions?.some((position) => position.id === item.accountId && normalizeSymbol(item.symbol) === symbol));
  const signalRisk = riskSummary?.decisionSignalRisk?.items.filter(matches);
  const news = snapshot && read(snapshot[3]);
  const alerts = snapshot && read(snapshot[4])?.items;
  const unavailable = tr('暂不可用', 'Unavailable');

  return (
    <div className="mx-auto grid w-full max-w-7xl min-w-0 gap-5 px-4 py-6 sm:px-6">
      <PageHeader title={`${market.toUpperCase()} · ${symbol}${quote?.stockName ? ` ${quote.stockName}` : ''}`}
        actions={<Link className="btn-secondary" to="/today">{tr('返回今日总览', 'Back to today')}</Link>} />
      {snapshot && <SecurityChart history={quote} />}
      {!snapshot ? <Loading label={tr('正在加载标的资料', 'Loading security')} /> : <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <Card title={tr('日线行情与质量', 'Daily quote quality')} className="min-w-0">
          {quote ? <dl className="space-y-1 break-words text-sm">
            <div><dt>{tr('收盘价', 'Close')}</dt><dd>{lastBar ? `${lastBar.close} · ${lastBar.date}` : unavailable}</dd></div>
            <div><dt>{tr('来源', 'Source')}</dt><dd>{quote.metadata?.source ?? unavailable}</dd></div>
            <div><dt>{tr('时效', 'Freshness')}</dt><dd>{quote.metadata?.freshness === 'stale' ? tr('已过期', 'Stale')
              : quote.metadata?.freshness === 'current' ? tr('当前', 'Current') : tr('时效未知', 'Unknown')}</dd></div>
            {quote.metadata?.unavailableReason && <div><dt>{tr('数据状态', 'Data state')}</dt><dd>{quote.metadata.unavailableReason}</dd></div>}
          </dl> : <p className="text-sm">{unavailable}</p>}
        </Card>
        <Card title={tr('持仓与风险', 'Holdings and risk')} className="min-w-0">
          <p className="text-sm">{positions == null ? unavailable : positions.length === 0 ? tr('暂无持仓。', 'No positions.') : null}</p>
          {Boolean(positions?.length) && <ul className="space-y-1 text-sm">
            {positions?.map(({ id, name, paper, position }) => <li key={id}>{name} · {position.quantity}{paper ? tr(' · 模拟盘', ' · Paper account') : ''}{position.priceStale ? tr(' · 估值已过期', ' · Stale valuation') : ''}</li>)}
          </ul>}
          <p className="mt-2 text-sm text-secondary-text">{risk == null || positions == null ? tr('风险数据暂不可用。', 'Risk data is unavailable.')
            : risk.some((item) => item.isTriggered) || Boolean(signalRisk?.length) ? tr('标的有风险信号。', 'Risk signals are present.')
              : risk.length ? tr('接近止损阈值。', 'Near the stop-loss threshold.') : tr('暂无标的级风险记录。', 'No security-level risk records.')}</p>
        </Card>
        <Card title={tr('关联新闻', 'Related news')} className="min-w-0">
          {news?.length ? <ul className="space-y-2 break-words text-sm">{news.map((item, index) => <li key={`${index}-${item.title}`}>{item.title}</li>)}</ul>
            : <p className="text-sm text-secondary-text">{news ? tr('暂无关联新闻。', 'No related news.') : unavailable}</p>}
        </Card>
        <Card title={tr('最近告警', 'Recent alerts')} className="min-w-0">
          {alerts?.length ? <ul className="space-y-2 break-words text-sm">{alerts.map((item) => <li key={item.id}>{item.reason ?? item.status}</li>)}</ul>
            : <p className="text-sm text-secondary-text">{alerts ? tr('暂无告警记录。', 'No alerts recorded.') : unavailable}</p>}
        </Card>
      </div>}
      <ConsensusPanel subjectMarket={market} subjectSymbol={symbol} />
    </div>
  );
}

export default function SecurityWorkspacePage() {
  const { market, symbol } = useParams();
  const { language } = useUiLanguage();
  const codePattern = market === 'hk' ? /^(?:hk)?\d{1,5}$/i : /^\d{6}$/;
  if ((market !== 'cn' && market !== 'hk') || !symbol || !codePattern.test(symbol)) {
    return <div className="p-6"><p role="alert">{language === 'zh' ? '该标的工作台仅支持 A 股和港股。' : 'This workspace supports A-shares and Hong Kong shares.'}</p></div>;
  }
  const normalized = market === 'hk' ? symbol.replace(/^hk/i, '').padStart(5, '0') : symbol;
  return <SecurityWorkspace key={`${market}/${normalized}`} market={market} symbol={normalized} />;
}
