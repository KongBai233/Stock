import type React from 'react';
import { useEffect, useMemo, useState } from 'react';
import { getParsedApiError } from '../../api/error';
import type {
  PortfolioLedgerMarket,
  PortfolioPositionItem,
  PortfolioReconciliationCreateRequest,
  PortfolioReconciliationDifference,
  PortfolioReconciliationItem,
} from '../../types/portfolio';
import { Badge, Card, InlineAlert } from '../common';

const INPUT_CLASS =
  'input-surface input-focus-glow h-10 w-full rounded-xl border bg-transparent px-3 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';

type ObservationRow = {
  market: PortfolioLedgerMarket;
  symbol: string;
  quantity: string;
  unitCost: string;
  marketValue: string;
  currency: string;
};

export interface ReconciliationPanelProps {
  accountId?: number;
  baseCurrency: string;
  positions: PortfolioPositionItem[];
  latest?: PortfolioReconciliationItem | null;
  batchId?: number;
  onSubmit: (payload: PortfolioReconciliationCreateRequest) => Promise<PortfolioReconciliationItem>;
}

const statusLabels = {
  matched: '全部匹配',
  warning: '估值警告',
  blocking: '阻断差异',
} as const;

const statusVariants = {
  matched: 'success',
  warning: 'warning',
  blocking: 'danger',
} as const;

const differenceLabels: Record<string, string> = {
  quantity: '数量不一致',
  unit_cost: '单位成本不一致',
  cash: '现金不一致',
  market_value: '市值不一致',
  unknown_instrument: '未知证券',
  missing_ledger_position: '账本缺少持仓',
  missing_broker_position: '券商快照缺少持仓',
  market_value_unavailable: '市值不可核对',
};

function toObservationRows(positions: PortfolioPositionItem[]): ObservationRow[] {
  return positions
    .filter((item) => item.market === 'cn' || item.market === 'hk')
    .map((item) => ({
      market: item.market as PortfolioLedgerMarket,
      symbol: item.symbol,
      quantity: String(item.quantity),
      unitCost: String(item.avgCost),
      marketValue: String(item.quantity * item.lastPrice),
      currency: item.currency,
    }));
}

function formatDifferenceValue(value: number | undefined): string {
  return value === undefined ? '不可用' : String(value);
}

function DifferenceItem({ difference }: { difference: PortfolioReconciliationDifference }) {
  const isUnitCost = difference.kind === 'unit_cost';
  return (
    <li
      data-testid={`reconciliation-difference-${difference.kind}`}
      className={`rounded-lg border px-3 py-2 text-xs ${
        difference.severity === 'blocking'
          ? 'border-danger/30 bg-danger/10'
          : 'border-warning/25 bg-warning/10'
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-semibold text-foreground">{differenceLabels[difference.kind] ?? difference.kind}</span>
        <span className={difference.severity === 'blocking' ? 'text-danger' : 'text-warning'}>
          {difference.severity === 'blocking' ? '阻断' : '警告'}
        </span>
      </div>
      {(difference.market || difference.symbol || difference.currency) ? (
        <p className="mt-1 text-secondary">
          {[difference.market, difference.symbol, difference.currency].filter(Boolean).join(' / ')}
        </p>
      ) : null}
      {difference.brokerValue !== undefined || difference.ledgerValue !== undefined ? (
        <div className="mt-2 grid gap-1 text-secondary sm:grid-cols-2">
          <span>
            {isUnitCost ? '券商申报成本' : '券商申报值'}：{formatDifferenceValue(difference.brokerValue)}
          </span>
          <span>
            {isUnitCost ? '账本计算平均成本' : '账本计算值'}：{formatDifferenceValue(difference.ledgerValue)}
          </span>
        </div>
      ) : null}
      {difference.reason ? <p className="mt-1 text-secondary">原因：{difference.reason}</p> : null}
    </li>
  );
}

export function ReconciliationPanel({
  accountId,
  baseCurrency,
  positions,
  latest,
  batchId,
  onSubmit,
}: ReconciliationPanelProps) {
  const [asOf, setAsOf] = useState(() => new Date().toISOString().slice(0, 16));
  const [cashValues, setCashValues] = useState<Record<string, string>>({ CNY: '', HKD: '' });
  const [rows, setRows] = useState<ObservationRow[]>(() => toObservationRows(positions));
  const [result, setResult] = useState<PortfolioReconciliationItem | null>(latest ?? null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setRows(toObservationRows(positions));
  }, [positions]);

  useEffect(() => {
    setResult(latest ?? null);
  }, [latest]);

  const currencies = useMemo(
    () => Array.from(new Set([baseCurrency.toUpperCase(), 'CNY', 'HKD'])),
    [baseCurrency],
  );

  const updateRow = (index: number, field: keyof ObservationRow, value: string) => {
    setRows((current) => current.map((row, rowIndex) => (
      rowIndex === index ? { ...row, [field]: value } : row
    )));
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!accountId || submitting) return;
    try {
      setSubmitting(true);
      setError(null);
      const payload: PortfolioReconciliationCreateRequest = {
        asOf: new Date(asOf).toISOString(),
        batchId,
        cashByCurrency: Object.fromEntries(
          Object.entries(cashValues)
            .filter(([, value]) => value.trim() !== '')
            .map(([currency, value]) => [currency, Number(value)]),
        ),
        positions: rows.map((row) => ({
          market: row.market,
          symbol: row.symbol,
          quantity: Number(row.quantity),
          unitCost: Number(row.unitCost),
          marketValue: Number(row.marketValue),
          currency: row.currency.toUpperCase(),
        })),
      };
      const created = await onSubmit(payload);
      setResult(created);
    } catch (caught) {
      setError(getParsedApiError(caught).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card padding="md">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">券商对账</h3>
          <p className="mt-1 text-xs text-secondary">录入中信 App 当前观察值；对账只保存差异，不覆盖账本。</p>
        </div>
        {result ? <Badge variant={statusVariants[result.status]}>{statusLabels[result.status]}</Badge> : null}
      </div>

      <form className="mt-4 space-y-3" onSubmit={handleSubmit}>
        <label className="block text-xs text-secondary">
          <span>观察时间</span>
          <input
            aria-label="观察时间"
            type="datetime-local"
            className={`${INPUT_CLASS} mt-1`}
            value={asOf}
            onChange={(event) => setAsOf(event.target.value)}
            required
          />
        </label>

        <fieldset>
          <legend className="text-xs font-medium text-foreground">券商现金余额</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-3">
            {currencies.map((currency) => (
              <label key={currency} className="text-xs text-secondary">
                <span>{currency}</span>
                <input
                  aria-label={`${currency} 券商现金余额`}
                  className={`${INPUT_CLASS} mt-1`}
                  type="number"
                  step="0.01"
                  value={cashValues[currency] ?? ''}
                  onChange={(event) => setCashValues((current) => ({ ...current, [currency]: event.target.value }))}
                />
              </label>
            ))}
          </div>
        </fieldset>

        <fieldset>
          <legend className="text-xs font-medium text-foreground">券商持仓观察</legend>
          <div className="mt-2 max-h-72 space-y-2 overflow-auto">
            {rows.length === 0 ? <p className="text-xs text-secondary">当前账本没有 A 股或港股持仓。</p> : null}
            {rows.map((row, index) => (
              <div key={`${row.market}:${row.symbol}`} className="rounded-lg border border-white/10 p-3">
                <div className="mb-2 flex items-center justify-between text-xs">
                  <span className="font-mono text-foreground">{row.market.toUpperCase()} {row.symbol}</span>
                  <span className="text-secondary">{row.currency}</span>
                </div>
                <div className="grid gap-2 sm:grid-cols-3">
                  <label className="text-xs text-secondary">
                    <span>券商数量</span>
                    <input aria-label={`${row.symbol} 券商数量`} className={`${INPUT_CLASS} mt-1`} type="number" step="0.00000001" value={row.quantity} onChange={(event) => updateRow(index, 'quantity', event.target.value)} required />
                  </label>
                  <label className="text-xs text-secondary">
                    <span>券商申报成本</span>
                    <input aria-label={`${row.symbol} 券商申报成本`} className={`${INPUT_CLASS} mt-1`} type="number" step="0.0001" value={row.unitCost} onChange={(event) => updateRow(index, 'unitCost', event.target.value)} required />
                  </label>
                  <label className="text-xs text-secondary">
                    <span>券商市值</span>
                    <input aria-label={`${row.symbol} 券商市值`} className={`${INPUT_CLASS} mt-1`} type="number" step="0.01" value={row.marketValue} onChange={(event) => updateRow(index, 'marketValue', event.target.value)} required />
                  </label>
                </div>
              </div>
            ))}
          </div>
        </fieldset>

        <button type="submit" className="btn-secondary w-full" disabled={!accountId || submitting}>
          {submitting ? '对账中...' : '保存并对账'}
        </button>
      </form>

      {error ? <InlineAlert variant="danger" title="对账未完成" message={error} className="mt-3 rounded-lg px-3 py-2 text-xs shadow-none" /> : null}
      {result ? (
        <section className="mt-4 space-y-2" aria-label="最近一次对账结果">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-secondary">
            <span>{result.asOf}</span>
            <span>基础币种 {result.baseCurrency}{result.fxStale ? ' · 汇率陈旧' : ''}</span>
          </div>
          {result.differences.length === 0 ? (
            <InlineAlert variant="success" message="券商观察值与账本计算值在容差内一致。" className="rounded-lg px-3 py-2 text-xs shadow-none" />
          ) : (
            <ul className="space-y-2">
              {result.differences.map((difference, index) => (
                <DifferenceItem key={`${difference.kind}:${difference.market ?? ''}:${difference.symbol ?? ''}:${index}`} difference={difference} />
              ))}
            </ul>
          )}
        </section>
      ) : null}
    </Card>
  );
}
