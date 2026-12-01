import type React from 'react';
import { useEffect, useMemo, useState } from 'react';
import { getParsedApiError } from '../../api/error';
import type {
  PortfolioBrokerProfileItem,
  PortfolioBrokerProfileUpsertRequest,
  PortfolioHkChannel,
} from '../../types/portfolio';
import { Badge, Card, InlineAlert } from '../common';

const INPUT_CLASS =
  'input-surface input-focus-glow h-10 w-full rounded-xl border bg-transparent px-3 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';

export interface BrokerProfileEditorProps {
  accountId?: number;
  accountBroker?: string | null;
  profile?: PortfolioBrokerProfileItem | null;
  onSave: (payload: PortfolioBrokerProfileUpsertRequest) => Promise<PortfolioBrokerProfileItem>;
}

export function BrokerProfileEditor({
  accountId,
  accountBroker,
  profile,
  onSave,
}: BrokerProfileEditorProps) {
  const [form, setForm] = useState({
    broker: 'citic',
    hkChannel: 'unknown' as PortfolioHkChannel,
    currencyConfirmed: false,
    feeSemanticsConfirmed: false,
  });
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ tone: 'success' | 'danger'; message: string } | null>(null);

  useEffect(() => {
    setForm({
      broker: profile?.broker ?? (accountBroker?.trim() || 'citic'),
      hkChannel: profile?.hkChannel ?? 'unknown',
      currencyConfirmed: profile?.evidence.currencyConfirmed === true,
      feeSemanticsConfirmed: profile?.evidence.feeSemanticsConfirmed === true,
    });
    setFeedback(null);
  }, [accountBroker, accountId, profile]);

  const ready = useMemo(
    () => form.hkChannel !== 'unknown' && form.currencyConfirmed && form.feeSemanticsConfirmed,
    [form.currencyConfirmed, form.feeSemanticsConfirmed, form.hkChannel],
  );

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!accountId || saving) return;
    try {
      setSaving(true);
      setFeedback(null);
      await onSave({
        broker: form.broker.trim(),
        hkChannel: form.hkChannel,
        evidence: {
          ...(profile?.evidence ?? {}),
          currencyConfirmed: form.currencyConfirmed,
          feeSemanticsConfirmed: form.feeSemanticsConfirmed,
        },
      });
      setFeedback({ tone: 'success', message: '券商资料已保存。' });
    } catch (caught) {
      setFeedback({ tone: 'danger', message: getParsedApiError(caught).message });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card padding="md">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">券商资料</h3>
          <p className="mt-1 text-xs text-secondary">只保存非敏感交易通道证据，不保存中信资金账号。</p>
        </div>
        <Badge variant={ready ? 'success' : 'warning'}>{ready ? '资料已确认' : '需要复核'}</Badge>
      </div>

      {!ready ? (
        <InlineAlert
          variant="warning"
          message="港股通道、币种和费用语义资料确认前不可进入自动过账或模拟交易。"
          className="mt-3 rounded-lg px-3 py-2 text-xs shadow-none"
        />
      ) : null}

      <form className="mt-4 space-y-3" onSubmit={handleSubmit}>
        <label className="block text-xs text-secondary">
          <span>券商</span>
          <input aria-label="券商名称" className={`${INPUT_CLASS} mt-1`} value={form.broker} onChange={(event) => setForm((current) => ({ ...current, broker: event.target.value }))} required />
        </label>
        <label className="block text-xs text-secondary">
          <span>港股交易通道</span>
          <select aria-label="港股交易通道" className={`${INPUT_CLASS} mt-1 appearance-none`} value={form.hkChannel} onChange={(event) => setForm((current) => ({ ...current, hkChannel: event.target.value as PortfolioHkChannel }))}>
            <option value="unknown">尚未确认</option>
            <option value="hk_connect">港股通</option>
            <option value="direct_hk">港股直投</option>
          </select>
        </label>
        <label className="flex items-start gap-2 text-xs text-secondary">
          <input type="checkbox" checked={form.currencyConfirmed} onChange={(event) => setForm((current) => ({ ...current, currencyConfirmed: event.target.checked }))} />
          <span>已核对导出文件的币种字段</span>
        </label>
        <label className="flex items-start gap-2 text-xs text-secondary">
          <input type="checkbox" checked={form.feeSemanticsConfirmed} onChange={(event) => setForm((current) => ({ ...current, feeSemanticsConfirmed: event.target.checked }))} />
          <span>已核对佣金、税费及独立费用的语义</span>
        </label>
        <button type="submit" className="btn-secondary w-full" disabled={!accountId || saving}>
          {saving ? '保存中...' : '保存券商资料'}
        </button>
      </form>
      {feedback ? <InlineAlert variant={feedback.tone} message={feedback.message} className="mt-3 rounded-lg px-3 py-2 text-xs shadow-none" /> : null}
    </Card>
  );
}
