import { useEffect, useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router-dom';
import { paperTradingApi } from '../api/paperTrading';
import { portfolioApi } from '../api/portfolio';
import { getParsedApiError, type ParsedApiError } from '../api/error';
import { ApiErrorAlert, Card } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { PaperAccount, PaperRiskPreview } from '../types/paperTrading';
import type { PortfolioAccountItem } from '../types/portfolio';

const field = 'rounded-lg border border-border bg-base px-3 py-2 text-sm text-foreground';
const heading = 'mb-3 text-base font-semibold text-foreground';
const secondary = 'text-sm text-secondary-text';

const labels: Record<string, string> = {
  LIVE_DISABLED: '已禁用', PAPER_VALIDATION: '模拟盘验证中', PAPER_ELIGIBLE: '模拟盘验收通过', HALTED: '已停机',
  submitted: '待撮合', filled: '已成交', cancelled: '已撤销', expired: '已到期', rejected: '已拒绝', new: '待提交',
  MISSING_QUOTE: '缺少可用报价', STALE_QUOTE: '报价已过期', MARKET_NOT_OPEN: '市场尚未开市',
  GLOBAL_KILL_SWITCH_ACTIVE: '全局急停已触发', ACCOUNT_KILL_SWITCH_ACTIVE: '账户急停已触发',
  MISSING_OR_INVALID_FEE_PROFILE: '缺少可用费率配置', INVALID_BUY_LOT: '买入数量不符合交易单位',
  MARKET_CLOSED: '当前不在可交易时段', GLOBAL_SAFETY_HALTED: '全局已停机', ACCOUNT_SAFETY_HALTED: '账户已停机',
  GLOBAL_SAFETY_NOT_PAPER_ENABLED: '全局尚未启用模拟盘', ACCOUNT_SAFETY_NOT_PAPER_ENABLED: '账户尚未启用模拟盘',
  SINGLE_ORDER_NOTIONAL_EXCEEDED: '超过单笔金额上限', DAILY_NOTIONAL_LIMIT_EXCEEDED: '超过当日累计金额上限',
  DAILY_ORDER_COUNT_EXCEEDED: '超过当日委托笔数', T_PLUS_1_HOLDING_UNAVAILABLE: '持仓未到 T+1 可卖时间',
  CONSENSUS_INCOMPLETE: '共识尚不完整', CONSENSUS_BLOCKED: '共识被安全规则拦截',
  EVIDENCE_QUALITY_INSUFFICIENT: '证据质量不足', EVIDENCE_HASH_MISMATCH: '证据哈希不匹配',
  PROPOSAL_EXPIRED: '提案已过期', INSUFFICIENT_CASH: '可用资金不足', INSUFFICIENT_HOLDINGS: '可用持仓不足',
  ORDER_COOLDOWN_ACTIVE: '同标的同方向仍在委托冷却期', MISSING_INSTRUMENT_METADATA: '缺少标的交易规则',
  PRICE_OUTSIDE_SESSION_LIMIT: '限价超出当日允许范围', PRICE_DEVIATION_EXCEEDED: '限价偏离参考报价',
  MISSING_OR_INVALID_FX_RATE: '缺少有效汇率', QUOTE_SPREAD_EXCEEDED: '买卖价差超过上限',
  MISSING_OR_INVALID_SESSION_METADATA: '缺少可用的交易时段信息',
  ACCOUNT_RECONCILIATION_BLOCKING: '账户对账未通过',
  qualifyingSessionsPerMarket: '各市场合格场次', validRiskDecisionHashes: '风控决策完整性',
  uniqueIdentities: '订单身份唯一性', orderFillLedgerReconciliation: '成交与账本对账',
  zeroBlockingReconciliations: '无阻塞对账', killSwitchRejectionDrill: '急停拒单演练',
  paperRejectionOrExpiryDrill: '模拟拒单或过期演练', restartIdempotencyDrill: '重启幂等演练',
  dataDisconnectFailClosedDrill: '断线拒单演练', riskGateRegressionPassing: '风控回归记录',
};

async function readWorkbench(id: number) {
  const [proposals, orders, fills, fee, safety, globalSafety, report] = await Promise.all([
    paperTradingApi.proposals(id), paperTradingApi.orders(id), paperTradingApi.fills(id),
    paperTradingApi.feeProfile(id), paperTradingApi.safety(id), paperTradingApi.safety(), paperTradingApi.report(id),
  ]);
  return { id, proposals, orders, fills, fee, safety, globalSafety, report };
}

export default function PaperTradingPage() {
  const { language } = useUiLanguage();
  const [params] = useSearchParams();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const label = (value: string) => language === 'zh' ? labels[value] ?? value : value;
  const [accounts, setAccounts] = useState<PaperAccount[] | null>(null);
  const [sources, setSources] = useState<PortfolioAccountItem[]>([]);
  const [selected, setSelected] = useState<number>();
  const [refresh, setRefresh] = useState(0);
  const [view, setView] = useState<Awaited<ReturnType<typeof readWorkbench>> | null>(null);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [proposalId, setProposalId] = useState('');
  const [preview, setPreview] = useState<{ id: string; result: PaperRiskPreview } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [reason, setReason] = useState('');
  const [globalScope, setGlobalScope] = useState(false);
  const requestedMarket = params.get('market');
  const activeAccount = selected == null
    ? accounts?.find((account) => account.market === requestedMarket) ?? accounts?.[0]
    : accounts?.find((account) => account.id === selected);
  const fromSecurity = Boolean(requestedMarket && requestedMarket === activeAccount?.market && params.get('symbol'));
  const id = activeAccount?.id;
  const detail = view?.id === id ? view : null;
  const activePreview = preview?.id === proposalId ? preview.result : null;
  const safety = globalScope ? detail?.globalSafety : detail?.safety;

  useEffect(() => {
    let active = true;
    void Promise.all([paperTradingApi.accounts(), portfolioApi.getAccounts()]).then(([paper, portfolio]) => {
      if (!active) return;
      setAccounts(paper);
      setSources(portfolio.accounts.filter((account) => account.broker !== 'paper' && account.isActive));
    }).catch((cause: unknown) => { if (active) setError(getParsedApiError(cause)); });
    return () => { active = false; };
  }, [refresh]);

  useEffect(() => {
    if (id == null) return;
    let active = true;
    void readWorkbench(id).then((next) => { if (active) setView(next); })
      .catch((cause: unknown) => { if (active) setError(getParsedApiError(cause)); });
    return () => { active = false; };
  }, [id, refresh]);

  function chooseProposal(next: string) {
    setProposalId(next);
    setPreview(null);
    setConfirmed(false);
  }

  async function run(action: () => Promise<string>, reload = true) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice('');
    try {
      setNotice(await action());
      if (reload) setRefresh((value) => value + 1);
    } catch (cause) {
      setError(getParsedApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  function createAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    void run(async () => {
      const account = await paperTradingApi.createAccount(Number(values.get('source')), String(values.get('asOf')));
      setSelected(account.accountId);
      chooseProposal('');
      return tr('模拟盘账户已就绪。', 'Paper account is ready.');
    });
  }

  function createProposal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activeAccount) return;
    const values = new FormData(event.currentTarget);
    void run(async () => {
      const proposal = await paperTradingApi.createProposal({
        account_id: activeAccount.id, market: activeAccount.market, proposal_id: crypto.randomUUID(),
        symbol: String(values.get('symbol')).trim(), side: String(values.get('side')),
        quantity: Number(values.get('quantity')), limit_price: Number(values.get('price')),
        consensus_run_id: Number(values.get('runId')), evidence_pack_hash: String(values.get('hash')).trim(),
        expires_at: new Date(String(values.get('expires'))).toISOString(),
      });
      chooseProposal(proposal.proposalId);
      return tr('提案已保存。', 'Proposal saved.');
    });
  }

  const safetyAction = (action: Parameters<typeof paperTradingApi.changeSafety>[1]) => void run(async () => {
    await paperTradingApi.changeSafety(globalScope ? undefined : id, action, reason.trim());
    setReason('');
    chooseProposal('');
    return tr('安全状态已更新。', 'Safety state updated.');
  });

  return (
    <div className="mx-auto flex w-full max-w-7xl flex-col gap-5 px-4 py-6 sm:px-6">
      <header className="border-b border-border pb-4">
        <h1 className="text-2xl font-semibold tracking-tight text-foreground">{tr('模拟盘', 'Paper trading')}</h1>
        <p className={secondary}>{tr('仅模拟交易 · 单笔 ¥1,000 · 单日 ¥3,000 · 每日 3 笔', 'Simulation only · ¥1,000 per order · ¥3,000 and 3 orders per day')}</p>
      </header>
      {error && <ApiErrorAlert error={error} />}
      <p role="status" className={notice ? secondary : 'sr-only'}>{notice}</p>
      <Card>
        <h2 className={heading}>{tr('模拟盘账户', 'Paper accounts')}</h2>
        {accounts === null && !error && <p className={secondary}>{tr('正在加载账户…', 'Loading accounts…')}</p>}
        {accounts !== null && accounts.length === 0 && <p className={secondary}>{tr('没有模拟盘账户。请用已对账的来源快照创建。', 'Create a paper account from a reconciled source snapshot.')}</p>}
        {Boolean(accounts?.length) && <div className="flex flex-wrap items-center gap-3">
          <label className={secondary}>{tr('当前账户', 'Current account')}{' '}
            <select className={field} value={id ?? ''} disabled={busy} onChange={(event) => {
              setSelected(Number(event.target.value)); chooseProposal(''); setReason(''); setNotice(''); setError(null);
            }}>
              {accounts?.map((account) => <option key={account.id} value={account.id}>{account.name}</option>)}
              {id == null && <option value="" disabled>{tr('选择模拟盘账户', 'Select a paper account')}</option>}
            </select>
          </label>
          {activeAccount && <p className={secondary}>{tr('来源账户', 'Source account')} {sources.find((source) => source.id === activeAccount.sourceAccountId)?.name ?? activeAccount.sourceAccountId ?? '—'} · {activeAccount.snapshotDate} · {activeAccount.baseCurrency}</p>}
        </div>}
        {sources.length > 0 && <form onSubmit={createAccount} className="mt-4 flex flex-wrap items-end gap-3">
          <label className="grid gap-1 text-sm">{tr('来源账户', 'Source account')}
            <select name="source" className={field} required>{sources.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}</select>
          </label>
          <label className="grid gap-1 text-sm">{tr('对账快照日期', 'Reconciled snapshot date')}<input className={field} name="asOf" type="date" required /></label>
          <button className="btn-secondary" type="submit" disabled={busy}>{tr('创建模拟盘账户', 'Create paper account')}</button>
        </form>}
        {error && <button type="button" className="btn-secondary mt-3" onClick={() => { setError(null); setRefresh((value) => value + 1); }}>{tr('重新加载', 'Reload')}</button>}
      </Card>
      {id != null && !detail && !error && <p className={secondary}>{tr('正在加载工作台…', 'Loading workbench…')}</p>}
      {detail && <>
        <div className="grid gap-5 lg:grid-cols-2">
          <Card>
            <h2 className={heading}>{tr('安全状态', 'Safety')}</h2>
            <p className={secondary}>{tr('全局', 'Global')} {label(detail.globalSafety?.mode ?? '—')} · {tr('账户', 'Account')} {label(detail.safety?.mode ?? '—')}</p>
            <p className="mt-2 text-sm">{detail.safety?.killSwitch || detail.globalSafety?.killSwitch ? tr('急停已触发', 'Kill switch engaged') : tr('急停未触发', 'Kill switch clear')}</p>
            <p className={`mt-2 ${secondary}`}>{tr('费率', 'Fees')} {detail.fee ? `${detail.fee.effectiveDate} · ${detail.fee.versionHash.slice(0, 10)}` : tr('尚未配置', 'Not configured')}</p>
            <div className="mt-4 flex flex-wrap gap-2">
              <label className={secondary}><input type="checkbox" checked={globalScope} disabled={busy} onChange={(event) => { setGlobalScope(event.target.checked); setReason(''); }} /> {tr('操作全局范围', 'Operate on the global scope')}</label>
              <input aria-label={tr('安全操作原因', 'Reason for safety action')} value={reason} onChange={(event) => setReason(event.target.value)} className={field} maxLength={256} placeholder={tr('填写操作原因', 'Enter a reason')} />
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <button type="button" className="btn-secondary" disabled={busy || !reason.trim()} onClick={() => safetyAction(safety?.killSwitch ? 'release_kill_switch' : 'engage_kill_switch')}>{safety?.killSwitch ? tr('解除急停', 'Release kill switch') : tr('触发急停', 'Engage kill switch')}</button>
              <button type="button" className="btn-secondary" disabled={busy || !reason.trim() || !safety || safety.mode === 'HALTED'} onClick={() => safetyAction('halt')}>{tr('停机', 'Halt')}</button>
              <button type="button" className="btn-secondary" disabled={busy || !reason.trim() || safety?.mode !== 'HALTED'} onClick={() => safetyAction('reset')}>{tr('人工重置', 'Manual reset')}</button>
              {(!safety || safety.mode === 'LIVE_DISABLED') && <button type="button" className="btn-secondary" disabled={busy || !reason.trim()} onClick={() => safetyAction(safety ? 'enable_validation' : 'initialize')}>{safety ? tr('启用模拟盘验证', 'Enable paper validation') : tr('初始化安全状态', 'Initialize safety')}</button>}
            </div>
          </Card>
          <Card>
            <h2 className={heading}>{tr('运行验收', 'Acceptance')}</h2>
            {detail.report ? <>
              <p className="font-medium">{detail.report.passed ? tr('通过', 'Passed') : tr('尚未通过', 'Pending')}</p>
              <p className={secondary}>{Object.entries(detail.report.qualifyingCounts).map(([market, count]) => `${market.toUpperCase()} ${count}/30`).join(' · ')}</p>
              <ul className="my-3 space-y-1 text-sm text-secondary-text">
                {Object.entries(detail.report.ruleResults).filter(([, result]) => !result.passed).map(([rule]) => <li key={rule}>{label(rule)} · {tr('待满足', 'Pending')}</li>)}
              </ul>
            </> : <p className={secondary}>{tr('暂无验收报告。', 'No acceptance report yet.')}</p>}
            <button type="button" className="btn-secondary mt-3" disabled={busy} onClick={() => void run(async () => {
              await paperTradingApi.generateReport(detail.id); return tr('已保存最新验收报告。', 'Latest acceptance report saved.');
            })}>{tr('生成验收报告', 'Generate report')}</button>
          </Card>
        </div>
        <Card>
          <h2 className={heading}>{tr('提案与风控', 'Proposals and risk')}</h2>
          <details key={`${id}-${params.toString()}`} open={fromSecurity || undefined} className="mb-4">
            <summary className="cursor-pointer text-sm font-medium">{tr('新建模拟提案', 'New paper proposal')}</summary>
            <form className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4" onSubmit={createProposal}>
              <label className="grid gap-1 text-sm">{tr('标的代码', 'Symbol')}<input name="symbol" className={field} required maxLength={32} defaultValue={fromSecurity ? params.get('symbol') ?? '' : ''} /></label>
              <label className="grid gap-1 text-sm">{tr('方向', 'Side')}<select name="side" className={field}><option value="buy">{tr('买入', 'Buy')}</option><option value="sell">{tr('卖出', 'Sell')}</option></select></label>
              <label className="grid gap-1 text-sm">{tr('数量', 'Quantity')}<input name="quantity" className={field} required type="number" min="0.0001" step="any" /></label>
              <label className="grid gap-1 text-sm">{tr('限价', 'Limit price')}<input name="price" className={field} required type="number" min="0.0001" step="any" /></label>
              <label className="grid gap-1 text-sm">{tr('共识运行 ID', 'Consensus run ID')}<input name="runId" className={field} required type="number" min="1" defaultValue={fromSecurity ? params.get('run') ?? '' : ''} /></label>
              <label className="grid gap-1 text-sm">{tr('证据哈希', 'Evidence hash')}<input name="hash" className={field} required pattern="[a-fA-F0-9]{64}" defaultValue={fromSecurity ? params.get('evidence') ?? '' : ''} /></label>
              <label className="grid gap-1 text-sm">{tr('到期时间', 'Expiry')}<input name="expires" className={field} required type="datetime-local" /></label>
              <button type="submit" className="btn-secondary self-end" disabled={busy}>{tr('保存提案', 'Save proposal')}</button>
            </form>
          </details>
          <div className="flex flex-wrap items-center gap-3">
            <label className={secondary}>{tr('待提交提案', 'Pending proposal')}{' '}
              <select value={proposalId} onChange={(event) => chooseProposal(event.target.value)} disabled={busy} className={field}>
                <option value="">{tr('选择提案', 'Select a proposal')}</option>
                {detail.proposals.filter((proposal) => proposal.status === 'new').map((proposal) => <option key={proposal.proposalId} value={proposal.proposalId}>{proposal.symbol} · {proposal.quantity} @ {proposal.limitPrice}</option>)}
              </select>
            </label>
            <button type="button" className="btn-secondary" disabled={!proposalId || busy} onClick={() => {
              setPreview(null); setConfirmed(false);
              void run(async () => {
                const result = await paperTradingApi.preview(proposalId);
                setPreview({ id: proposalId, result });
                return tr('已更新风控预览。', 'Risk preview updated.');
              }, false);
            }}>{tr('预览风控', 'Preview risk')}</button>
            <label className={secondary}><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} disabled={!activePreview?.allowed || busy} /> {tr('确认模拟交易', 'Confirm paper trading')}</label>
            <button type="button" className="btn-primary" disabled={!proposalId || !activePreview?.allowed || !confirmed || busy} onClick={() => void run(async () => {
              const result = await paperTradingApi.submit(proposalId);
              chooseProposal('');
              return result.status === 'submitted' ? tr('已提交模拟委托。', 'Paper order submitted.') : `${tr('委托被拒绝', 'Order rejected')} · ${result.reasonCodes?.map(label).join(' · ') ?? ''}`;
            })}>{tr('提交模拟委托', 'Submit paper order')}</button>
          </div>
          {activePreview && <div className="mt-3 text-sm">
            {activePreview.allowed ? <p>{tr('风控预览通过', 'Risk preview passed')} · ¥{activePreview.worstCaseCny}</p> : <ul className="space-y-1">{activePreview.reasons.map((item) => <li key={item.code}>{language === 'zh' ? labels[item.code] ?? item.message : item.message}</li>)}</ul>}
          </div>}
          {detail.proposals.some((proposal) => proposal.status === 'rejected') && <div className="mt-4 border-t border-border pt-3">
            <h3 className="mb-2 text-sm font-semibold">{tr('已拒绝提案', 'Rejected proposals')}</h3>
            <ul className="space-y-1 break-words text-sm text-secondary-text">
              {detail.proposals.filter((proposal) => proposal.status === 'rejected').map((proposal) => (
                <li key={proposal.proposalId}>{proposal.symbol} · {proposal.reasonCodes?.length
                  ? proposal.reasonCodes.map(label).join(' · ') : tr('无已保存原因', 'No saved reason')}</li>
              ))}
            </ul>
          </div>}
        </Card>
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className={heading}>{tr('订单与成交', 'Orders and fills')}</h2>
            <button type="button" className="btn-secondary" disabled={busy || !detail.orders.some((order) => order.status === 'submitted')} onClick={() => void run(async () => {
              const results = await paperTradingApi.match(detail.id);
              return `${tr('本次处理订单', 'Orders processed')} ${results.length}`;
            })}>{tr('撮合待处理订单', 'Match pending orders')}</button>
          </div>
          {detail.orders.length === 0 ? <p className={secondary}>{tr('暂无订单。', 'No orders yet.')}</p> : <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">{tr('模拟盘订单与成交', 'Paper orders and fills')}</caption>
              <thead className="border-b border-border"><tr><th scope="col" className="p-2">{tr('订单', 'Order')}</th><th scope="col" className="p-2">{tr('状态', 'Status')}</th><th scope="col" className="p-2">{tr('成交', 'Fill')}</th><th scope="col" className="p-2">{tr('操作', 'Action')}</th></tr></thead>
              <tbody>{detail.orders.map((order) => {
                const fill = detail.fills.find((item) => item.orderId === order.orderId);
                const proposal = detail.proposals.find((item) => item.proposalId === order.proposalId);
                return <tr key={order.orderId} className="border-b border-border/60">
                  <th scope="row" className="p-2 font-medium">{proposal?.symbol ?? order.orderId}</th>
                  <td className="p-2">{label(order.status)}</td>
                  <td className="p-2 tabular-nums">{fill ? `${fill.quantity} @ ${fill.price}` : '—'}</td>
                  <td className="p-2">{order.status === 'submitted' && <button type="button" className="btn-secondary" disabled={busy} onClick={() => void run(async () => {
                    await paperTradingApi.cancel(detail.id, order.orderId); return tr('待处理委托已撤销。', 'Pending order cancelled.');
                  })}>{tr('撤销委托', 'Cancel order')}</button>}</td>
                </tr>;
              })}</tbody>
            </table>
          </div>}
        </Card>
      </>}
    </div>
  );
}
