import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { BellPlus } from 'lucide-react';
import { Link, useParams } from 'react-router-dom';
import { alertsApi } from '../api/alerts';
import { toApiErrorMessage } from '../api/error';
import { historyApi } from '../api/history';
import { portfolioApi } from '../api/portfolio';
import { stocksApi } from '../api/stocks';
import { Card, Loading, PageHeader } from '../components/common';
import { ConsensusPanel } from '../components/consensus/ConsensusPanel';
import SecurityChart from '../components/watchlist/SecurityChart';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { AlertRuleItem, AlertSeverity } from '../types/alerts';

type Market = 'cn' | 'hk';
type QuickAlertType = 'price_cross' | 'price_change_percent';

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
    typeof alertsApi.listRules === 'function'
      ? alertsApi.listRules({ target: code, pageSize: 20 })
      : Promise.resolve({ items: [] as AlertRuleItem[], total: 0, page: 1, pageSize: 20 }),
  ] as const);
}

function SecurityWorkspace({ market, symbol }: { market: Market; symbol: string }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const code = market === 'hk' ? `hk${symbol}` : symbol;
  const [snapshot, setSnapshot] = useState<Awaited<ReturnType<typeof readSecurity>>>();
  const [extraRules, setExtraRules] = useState<AlertRuleItem[]>();
  const [extraTriggers, setExtraTriggers] = useState<Awaited<ReturnType<typeof alertsApi.listTriggers>>['items']>();

  // Quick alert creation state
  const [alertFormOpen, setAlertFormOpen] = useState(false);
  const [alertType, setAlertType] = useState<QuickAlertType>('price_cross');
  const [direction, setDirection] = useState<'above' | 'below' | 'up' | 'down'>('above');
  const [thresholdInput, setThresholdInput] = useState('');
  const [severity, setSeverity] = useState<AlertSeverity>('warning');
  const [ruleName, setRuleName] = useState('');
  const [creatingAlert, setCreatingAlert] = useState(false);
  const [alertFeedback, setAlertFeedback] = useState<{ tone: 'success' | 'error'; message: string } | null>(null);

  useEffect(() => {
    let active = true;
    void readSecurity(market, symbol).then((result) => {
      if (active) setSnapshot(result);
    });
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
  const alerts = extraTriggers ?? (snapshot && read(snapshot[4])?.items);
  const rules = extraRules ?? (snapshot && read(snapshot[5])?.items);
  const unavailable = tr('暂不可用', 'Unavailable');

  const freshness = quote?.metadata?.freshness;
  const freshnessLabel = freshness === 'stale' ? tr('已过期', 'Stale')
    : freshness === 'current' ? tr('当前', 'Current')
    : tr('时效未知', 'Unknown');
  const freshnessBadgeClass = freshness === 'current'
    ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
    : freshness === 'stale'
      ? 'bg-amber-500/15 text-amber-800 dark:text-amber-300'
      : 'bg-muted text-secondary-text';

  const sortedBars = quote ? [...quote.data].sort((a, b) => a.date.localeCompare(b.date)) : [];
  const prevBar = sortedBars.length > 1 ? sortedBars[sortedBars.length - 2] : undefined;
  const dayChange = lastBar && prevBar && prevBar.close > 0 ? (lastBar.close / prevBar.close - 1) * 100 : null;
  const dayChangeTone = dayChange == null || dayChange === 0
    ? 'border-border/60 bg-elevated/60 text-secondary-text'
    : dayChange > 0
      ? 'border-rose-500/20 bg-rose-500/10 text-rose-700 dark:text-rose-300'
      : 'border-emerald-500/20 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300';

  const openAlertForm = useCallback(() => {
    setAlertFormOpen((prev) => {
      const next = !prev;
      if (next) {
        setAlertFeedback(null);
        setAlertType('price_cross');
        setDirection('above');
        setThresholdInput(lastBar ? String(lastBar.close) : '');
        setRuleName('');
      }
      return next;
    });
  }, [lastBar]);

  const handleAlertTypeChange = (nextType: QuickAlertType) => {
    setAlertType(nextType);
    if (nextType === 'price_cross') {
      setDirection('above');
      setThresholdInput(lastBar ? String(lastBar.close) : '');
    } else {
      setDirection('up');
      setThresholdInput('3');
    }
  };

  const handleCreateAlert = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (creatingAlert) return;
    const numeric = Number(thresholdInput);
    if (!Number.isFinite(numeric) || numeric <= 0) {
      setAlertFeedback({
        tone: 'error',
        message: alertType === 'price_cross'
          ? tr('请输入大于 0 的目标价格。', 'Enter a target price greater than 0.')
          : tr('请输入大于 0 的涨跌幅百分比。', 'Enter a change percentage greater than 0.'),
      });
      return;
    }

    setCreatingAlert(true);
    setAlertFeedback(null);
    try {
      await alertsApi.createRule({
        targetScope: 'single_symbol',
        target: code,
        alertType,
        severity,
        enabled: true,
        name: ruleName.trim() || undefined,
        parameters: alertType === 'price_cross'
          ? { direction: direction === 'below' ? 'below' : 'above', price: numeric }
          : { direction: direction === 'down' ? 'down' : 'up', changePct: numeric },
      });

      const [nextRulesRes, nextTriggersRes] = await Promise.allSettled([
        typeof alertsApi.listRules === 'function' ? alertsApi.listRules({ target: code, pageSize: 20 }) : Promise.resolve(null),
        alertsApi.listTriggers({ target: code, pageSize: 5 }),
      ]);
      if (nextRulesRes.status === 'fulfilled' && nextRulesRes.value) {
        setExtraRules(nextRulesRes.value.items);
      }
      if (nextTriggersRes.status === 'fulfilled') {
        setExtraTriggers(nextTriggersRes.value.items);
      }

      setAlertFormOpen(false);
      setAlertFeedback({
        tone: 'success',
        message: tr(`已为 ${code} 创建告警规则。`, `Alert rule created for ${code}.`),
      });
    } catch (error) {
      setAlertFeedback({
        tone: 'error',
        message: toApiErrorMessage(error, tr('创建告警规则失败，请检查参数后重试。', 'Failed to create alert rule.')),
      });
    } finally {
      setCreatingAlert(false);
    }
  };

  const chatHref = `/chat?stock=${encodeURIComponent(code)}&name=${encodeURIComponent(quote?.stockName ?? '')}`;
  const paperHref = `/paper-trading?market=${market}&symbol=${encodeURIComponent(symbol)}`;

  return (
    <div className="mx-auto grid w-full max-w-[1520px] min-w-0 gap-5 px-4 py-6 sm:px-6">
      <PageHeader
        title={`${market.toUpperCase()} · ${symbol}${quote?.stockName ? ` ${quote.stockName}` : ''}`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Link className="btn-secondary" to={chatHref}>{tr('去 AI 问股', 'Ask AI')}</Link>
            <Link
              className="btn-secondary"
              to="/"
              state={{ stockCode: code, stockName: quote?.stockName ?? undefined }}
            >
              {tr('去首页分析', 'Analyze on Home')}
            </Link>
            <Link className="btn-secondary" to={paperHref}>{tr('模拟盘下单', 'Paper order')}</Link>
            <button
              type="button"
              className="btn-secondary inline-flex items-center gap-1.5"
              aria-expanded={alertFormOpen}
              onClick={openAlertForm}
            >
              <BellPlus className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>{tr('新建告警', 'New alert')}</span>
            </button>
            <Link className="btn-secondary" to="/today">{tr('返回今日总览', 'Back to today')}</Link>
          </div>
        }
      />

      {lastBar ? (
        <Card padding="sm" className="min-w-0">
          <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-lg border border-border/60 bg-elevated/60 px-2.5 py-1 font-mono text-sm font-semibold text-foreground">{market.toUpperCase()} {symbol}</span>
              <span className="rounded-full border border-cyan/30 bg-cyan/10 px-2.5 py-0.5 text-xs font-medium text-cyan">{market === 'hk' ? tr('港股', 'HK') : tr('A 股', 'A-share')}</span>
              <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${freshnessBadgeClass}`}>{freshnessLabel}</span>
            </div>
            <div className="flex items-baseline gap-3">
              <span className="text-3xl font-semibold tabular-nums tracking-tight text-foreground">{lastBar.close}</span>
              {dayChange != null ? (
                <span className={`rounded-full border px-2.5 py-0.5 font-mono text-sm font-semibold tabular-nums ${dayChangeTone}`}>
                  {dayChange > 0 ? '+' : ''}{dayChange.toFixed(2)}%
                </span>
              ) : null}
              <span className="text-xs tabular-nums text-secondary-text">{lastBar.date}</span>
            </div>
          </div>
        </Card>
      ) : null}

      {alertFormOpen ? (
        <Card title={tr(`为 ${code} 新建告警`, `Create alert for ${code}`)} className="min-w-0">
          <form onSubmit={(event) => void handleCreateAlert(event)} className="flex flex-wrap items-end gap-3">
            <label className="grid gap-1 text-xs font-medium text-secondary-text">
              {tr('告警类型', 'Alert type')}
              <select
                className="input-surface h-9 rounded-xl px-3 text-sm text-foreground"
                disabled={creatingAlert}
                value={alertType}
                onChange={(event) => handleAlertTypeChange(event.target.value as QuickAlertType)}
              >
                <option value="price_cross">{tr('价格突破', 'Price cross')}</option>
                <option value="price_change_percent">{tr('涨跌幅', 'Change %')}</option>
              </select>
            </label>

            <label className="grid gap-1 text-xs font-medium text-secondary-text">
              {tr('触发方向', 'Direction')}
              <select
                className="input-surface h-9 rounded-xl px-3 text-sm text-foreground"
                disabled={creatingAlert}
                value={direction}
                onChange={(event) => setDirection(event.target.value as 'above' | 'below' | 'up' | 'down')}
              >
                {alertType === 'price_cross' ? (
                  <>
                    <option value="above">{tr('上破', 'Above')}</option>
                    <option value="below">{tr('下破', 'Below')}</option>
                  </>
                ) : (
                  <>
                    <option value="up">{tr('上涨达到', 'Up by')}</option>
                    <option value="down">{tr('下跌达到', 'Down by')}</option>
                  </>
                )}
              </select>
            </label>

            <label className="grid gap-1 text-xs font-medium text-secondary-text">
              {alertType === 'price_cross' ? tr('目标价格', 'Target price') : tr('涨跌幅 (%)', 'Change (%)')}
              <input
                type="number"
                step="any"
                min="0"
                required
                disabled={creatingAlert}
                value={thresholdInput}
                onChange={(event) => setThresholdInput(event.target.value)}
                className="input-surface h-9 w-32 rounded-xl px-3 text-sm text-foreground tabular-nums"
              />
            </label>

            <label className="grid gap-1 text-xs font-medium text-secondary-text">
              {tr('级别', 'Severity')}
              <select
                className="input-surface h-9 rounded-xl px-3 text-sm text-foreground"
                disabled={creatingAlert}
                value={severity}
                onChange={(event) => setSeverity(event.target.value as AlertSeverity)}
              >
                <option value="info">{tr('提示', 'Info')}</option>
                <option value="warning">{tr('警告', 'Warning')}</option>
                <option value="critical">{tr('严重', 'Critical')}</option>
              </select>
            </label>

            <label className="grid min-w-[160px] grow gap-1 text-xs font-medium text-secondary-text">
              {tr('规则名称（可选）', 'Rule name (optional)')}
              <input
                type="text"
                maxLength={80}
                disabled={creatingAlert}
                value={ruleName}
                onChange={(event) => setRuleName(event.target.value)}
                placeholder={tr(`如 ${code} 突破提醒`, `e.g. ${code} alert`)}
                className="input-surface h-9 rounded-xl px-3 text-sm text-foreground"
              />
            </label>

            <div className="flex items-center gap-2">
              <button type="submit" className="btn-primary text-xs" disabled={creatingAlert}>
                {creatingAlert ? tr('创建中…', 'Creating...') : tr('确认创建', 'Create rule')}
              </button>
              <button type="button" className="btn-secondary text-xs" disabled={creatingAlert} onClick={() => setAlertFormOpen(false)}>
                {tr('取消', 'Cancel')}
              </button>
            </div>
          </form>
        </Card>
      ) : null}

      {alertFeedback ? (
        <p
          role={alertFeedback.tone === 'error' ? 'alert' : 'status'}
          className={`rounded-xl border px-3 py-2 text-xs ${
            alertFeedback.tone === 'error'
              ? 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300'
              : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
          }`}
        >
          {alertFeedback.message}
        </p>
      ) : null}

      {snapshot && <SecurityChart history={quote} />}
      {!snapshot ? <Loading label={tr('正在加载标的资料', 'Loading security')} /> : <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <Card title={tr('日线行情与质量', 'Daily quote quality')} className="min-w-0">
          {quote ? (
            <dl className="divide-y divide-border/50 break-words text-sm">
              <div className="flex items-center justify-between gap-4 py-2 first:pt-0">
                <dt className="text-secondary-text">{tr('收盘价', 'Close')}</dt>
                <dd className="text-right font-medium tabular-nums text-foreground">
                  {lastBar ? `${lastBar.close} · ${lastBar.date}` : unavailable}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-4 py-2">
                <dt className="text-secondary-text">{tr('来源', 'Source')}</dt>
                <dd className="text-right text-foreground">{quote.metadata?.source ?? unavailable}</dd>
              </div>
              <div className="flex items-center justify-between gap-4 py-2 last:pb-0">
                <dt className="text-secondary-text">{tr('时效', 'Freshness')}</dt>
                <dd>
                  <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${freshnessBadgeClass}`}>
                    {freshnessLabel}
                  </span>
                </dd>
              </div>
              {quote.metadata?.unavailableReason ? (
                <div className="flex items-center justify-between gap-4 py-2 last:pb-0">
                  <dt className="text-secondary-text">{tr('数据状态', 'Data state')}</dt>
                  <dd className="text-right text-secondary-text">{quote.metadata.unavailableReason}</dd>
                </div>
              ) : null}
            </dl>
          ) : <p className="text-sm">{unavailable}</p>}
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
        <Card className="min-w-0">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-lg font-semibold tracking-tight text-foreground">{tr('最近告警', 'Recent alerts')}</h3>
            <div className="flex items-center gap-2">
              {rules && rules.length > 0 ? (
                <span className="rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary tabular-nums">
                  {tr(`生效规则 ${rules.filter((r) => r.enabled).length}`, `${rules.filter((r) => r.enabled).length} active rules`)}
                </span>
              ) : null}
              <Link className="text-xs font-medium text-primary hover:underline" to="/alerts">
                {tr('去告警中心', 'Alert center')}
              </Link>
            </div>
          </div>

          {rules && rules.length > 0 ? (
            <ul className="mb-3 space-y-1.5 border-b border-border/60 pb-3 text-xs">
              {rules.slice(0, 5).map((rule) => (
                <li key={rule.id} className="flex items-center justify-between gap-2 rounded-lg bg-muted/30 px-2.5 py-1.5">
                  <span className="truncate font-medium text-foreground">{rule.name || `${rule.target} · ${rule.alertType}`}</span>
                  <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] ${
                    rule.enabled
                      ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                      : 'bg-muted text-secondary-text'
                  }`}>
                    {rule.enabled ? tr('启用', 'On') : tr('停用', 'Off')}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}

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
