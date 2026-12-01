import type React from 'react';
import { useState } from 'react';
import { getParsedApiError } from '../../api/error';
import type {
  PortfolioInstrumentType,
  PortfolioLedgerMarket,
  PortfolioOpeningCashCreateRequest,
  PortfolioOpeningCashItem,
  PortfolioOpeningPositionCreateRequest,
  PortfolioOpeningPositionItem,
} from '../../types/portfolio';
import { Card, InlineAlert } from '../common';

const INPUT_CLASS =
  'input-surface input-focus-glow h-10 w-full rounded-xl border bg-transparent px-3 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';

export interface OpeningPositionSaveInput {
  instrument: {
    market: PortfolioLedgerMarket;
    symbol: string;
    assetType: PortfolioInstrumentType;
    currency: string;
    lotSize?: number;
    name?: string;
    metadata: Record<string, unknown>;
  };
  opening: PortfolioOpeningPositionCreateRequest;
}

export interface OpeningStateEditorProps {
  accountId?: number;
  positions: PortfolioOpeningPositionItem[];
  cashBalances: PortfolioOpeningCashItem[];
  onSavePosition: (input: OpeningPositionSaveInput) => Promise<void>;
  onSaveCash: (input: PortfolioOpeningCashCreateRequest) => Promise<void>;
}

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

export function OpeningStateEditor({
  accountId,
  positions,
  cashBalances,
  onSavePosition,
  onSaveCash,
}: OpeningStateEditorProps) {
  const [positionForm, setPositionForm] = useState({
    market: 'cn' as PortfolioLedgerMarket,
    symbol: '',
    assetType: 'stock' as PortfolioInstrumentType,
    currency: 'CNY',
    lotSize: '',
    name: '',
    effectiveDate: todayIso(),
    quantity: '',
    unitCost: '',
    brokerUnitCost: '',
  });
  const [cashForm, setCashForm] = useState({
    currency: 'CNY',
    effectiveDate: todayIso(),
    amount: '',
  });
  const [savingPosition, setSavingPosition] = useState(false);
  const [savingCash, setSavingCash] = useState(false);
  const [feedback, setFeedback] = useState<{ tone: 'success' | 'danger'; message: string } | null>(null);

  const handlePositionSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!accountId || savingPosition) return;
    try {
      setSavingPosition(true);
      setFeedback(null);
      await onSavePosition({
        instrument: {
          market: positionForm.market,
          symbol: positionForm.symbol.trim(),
          assetType: positionForm.assetType,
          currency: positionForm.currency.trim().toUpperCase(),
          lotSize: positionForm.lotSize ? Number(positionForm.lotSize) : undefined,
          name: positionForm.name.trim() || undefined,
          metadata: {},
        },
        opening: {
          market: positionForm.market,
          symbol: positionForm.symbol.trim(),
          effectiveDate: positionForm.effectiveDate,
          quantity: Number(positionForm.quantity),
          unitCost: Number(positionForm.unitCost),
          brokerUnitCost: positionForm.brokerUnitCost ? Number(positionForm.brokerUnitCost) : undefined,
        },
      });
      setPositionForm((current) => ({
        ...current,
        symbol: '',
        name: '',
        quantity: '',
        unitCost: '',
        brokerUnitCost: '',
      }));
      setFeedback({ tone: 'success', message: '期初持仓已追加。已有期初记录没有被覆盖。' });
    } catch (caught) {
      setFeedback({ tone: 'danger', message: getParsedApiError(caught).message });
    } finally {
      setSavingPosition(false);
    }
  };

  const handleCashSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!accountId || savingCash) return;
    try {
      setSavingCash(true);
      setFeedback(null);
      await onSaveCash({
        currency: cashForm.currency.trim().toUpperCase(),
        effectiveDate: cashForm.effectiveDate,
        amount: Number(cashForm.amount),
      });
      setCashForm((current) => ({ ...current, amount: '' }));
      setFeedback({ tone: 'success', message: '期初现金已追加。已有期初记录没有被覆盖。' });
    } catch (caught) {
      setFeedback({ tone: 'danger', message: getParsedApiError(caught).message });
    } finally {
      setSavingCash(false);
    }
  };

  return (
    <Card padding="md">
      <div>
        <h3 className="text-sm font-semibold text-foreground">期初状态</h3>
        <p className="mt-1 text-xs text-secondary">期初持仓不扣减现金；新记录只追加，纠错请使用冲正。</p>
      </div>

      {feedback ? (
        <InlineAlert
          variant={feedback.tone}
          message={feedback.message}
          className="mt-3 rounded-lg px-3 py-2 text-xs shadow-none"
        />
      ) : null}

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <form className="space-y-2" onSubmit={handlePositionSubmit}>
          <h4 className="text-xs font-semibold text-foreground">追加期初持仓</h4>
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-secondary">
              <span>市场</span>
              <select
                aria-label="市场"
                className={`${INPUT_CLASS} mt-1 appearance-none`}
                value={positionForm.market}
                onChange={(event) => {
                  const market = event.target.value as PortfolioLedgerMarket;
                  setPositionForm((current) => ({
                    ...current,
                    market,
                    currency: market === 'hk' ? 'HKD' : 'CNY',
                  }));
                }}
              >
                <option value="cn">A 股</option>
                <option value="hk">港股</option>
              </select>
            </label>
            <label className="text-xs text-secondary">
              <span>证券类型</span>
              <select aria-label="证券类型" className={`${INPUT_CLASS} mt-1 appearance-none`} value={positionForm.assetType} onChange={(event) => setPositionForm((current) => ({ ...current, assetType: event.target.value as PortfolioInstrumentType }))}>
                <option value="stock">股票</option>
                <option value="etf">ETF</option>
                <option value="exchange_fund">场内基金</option>
                <option value="convertible_bond">可转债</option>
              </select>
            </label>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-secondary">
              <span>股票代码</span>
              <input aria-label="股票代码" className={`${INPUT_CLASS} mt-1`} value={positionForm.symbol} onChange={(event) => setPositionForm((current) => ({ ...current, symbol: event.target.value }))} required />
            </label>
            <label className="text-xs text-secondary">
              <span>证券币种</span>
              <input aria-label="证券币种" className={`${INPUT_CLASS} mt-1`} value={positionForm.currency} onChange={(event) => setPositionForm((current) => ({ ...current, currency: event.target.value.toUpperCase() }))} required />
            </label>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-secondary">
              <span>证券名称（可选）</span>
              <input aria-label="证券名称" className={`${INPUT_CLASS} mt-1`} value={positionForm.name} onChange={(event) => setPositionForm((current) => ({ ...current, name: event.target.value }))} />
            </label>
            <label className="text-xs text-secondary">
              <span>每手股数</span>
              <input aria-label="每手股数" className={`${INPUT_CLASS} mt-1`} type="number" min="0" step="1" value={positionForm.lotSize} onChange={(event) => setPositionForm((current) => ({ ...current, lotSize: event.target.value }))} />
            </label>
          </div>
          <label className="block text-xs text-secondary">
            <span>生效日期</span>
            <input aria-label="生效日期" className={`${INPUT_CLASS} mt-1`} type="date" value={positionForm.effectiveDate} onChange={(event) => setPositionForm((current) => ({ ...current, effectiveDate: event.target.value }))} required />
          </label>
          <div className="grid grid-cols-3 gap-2">
            <label className="text-xs text-secondary">
              <span>期初数量</span>
              <input aria-label="期初数量" className={`${INPUT_CLASS} mt-1`} type="number" min="0" step="0.0001" value={positionForm.quantity} onChange={(event) => setPositionForm((current) => ({ ...current, quantity: event.target.value }))} required />
            </label>
            <label className="text-xs text-secondary">
              <span>账本计算单位成本</span>
              <input aria-label="账本计算单位成本" className={`${INPUT_CLASS} mt-1`} type="number" min="0" step="0.0001" value={positionForm.unitCost} onChange={(event) => setPositionForm((current) => ({ ...current, unitCost: event.target.value }))} required />
            </label>
            <label className="text-xs text-secondary">
              <span>券商申报单位成本</span>
              <input aria-label="券商申报单位成本" className={`${INPUT_CLASS} mt-1`} type="number" min="0" step="0.0001" value={positionForm.brokerUnitCost} onChange={(event) => setPositionForm((current) => ({ ...current, brokerUnitCost: event.target.value }))} />
            </label>
          </div>
          <button type="submit" className="btn-secondary w-full" disabled={!accountId || savingPosition}>
            {savingPosition ? '保存中...' : '保存期初持仓'}
          </button>
        </form>

        <form className="space-y-2" onSubmit={handleCashSubmit}>
          <h4 className="text-xs font-semibold text-foreground">追加期初现金</h4>
          <label className="block text-xs text-secondary">
            <span>期初现金币种</span>
            <input aria-label="期初现金币种" className={`${INPUT_CLASS} mt-1`} value={cashForm.currency} onChange={(event) => setCashForm((current) => ({ ...current, currency: event.target.value.toUpperCase() }))} required />
          </label>
          <label className="block text-xs text-secondary">
            <span>期初现金生效日期</span>
            <input aria-label="期初现金生效日期" className={`${INPUT_CLASS} mt-1`} type="date" value={cashForm.effectiveDate} onChange={(event) => setCashForm((current) => ({ ...current, effectiveDate: event.target.value }))} required />
          </label>
          <label className="block text-xs text-secondary">
            <span>期初现金金额</span>
            <input aria-label="期初现金金额" className={`${INPUT_CLASS} mt-1`} type="number" min="0" step="0.01" value={cashForm.amount} onChange={(event) => setCashForm((current) => ({ ...current, amount: event.target.value }))} required />
          </label>
          <button type="submit" className="btn-secondary w-full" disabled={!accountId || savingCash}>
            {savingCash ? '保存中...' : '保存期初现金'}
          </button>
        </form>
      </div>

      <div className="mt-4 grid gap-3 xl:grid-cols-2">
        <section aria-label="已有期初持仓">
          <h4 className="text-xs font-semibold text-foreground">已有期初持仓</h4>
          <div className="mt-2 max-h-48 space-y-2 overflow-auto">
            {positions.length === 0 ? <p className="text-xs text-secondary">尚未录入。</p> : positions.map((item) => (
              <div key={item.id} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-secondary">
                <p className="font-mono text-foreground">{item.market.toUpperCase()} {item.symbol} · {item.effectiveDate}</p>
                <p className="mt-1">数量 {item.quantity} · 账本计算成本 {item.unitCost}{item.brokerUnitCost == null ? '' : ` · 券商申报成本 ${item.brokerUnitCost}`}</p>
              </div>
            ))}
          </div>
        </section>
        <section aria-label="已有期初现金">
          <h4 className="text-xs font-semibold text-foreground">已有期初现金</h4>
          <div className="mt-2 max-h-48 space-y-2 overflow-auto">
            {cashBalances.length === 0 ? <p className="text-xs text-secondary">尚未录入。</p> : cashBalances.map((item) => (
              <div key={item.id} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-secondary">
                {item.effectiveDate} · {item.currency} {item.amount}
              </div>
            ))}
          </div>
        </section>
      </div>
    </Card>
  );
}
