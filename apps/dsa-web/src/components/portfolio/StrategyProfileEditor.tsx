import type React from 'react';
import { useEffect, useState } from 'react';
import { getParsedApiError } from '../../api/error';
import type {
  PortfolioRiskLevel,
  PortfolioStrategyProfileItem,
  PortfolioStrategyProfileUpsertRequest,
} from '../../types/portfolio';
import { Card, InlineAlert } from '../common';

const INPUT_CLASS =
  'input-surface input-focus-glow h-10 w-full rounded-xl border bg-transparent px-3 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';

export interface StrategyProfileEditorProps {
  accountId?: number;
  profile?: PortfolioStrategyProfileItem | null;
  onSave: (payload: PortfolioStrategyProfileUpsertRequest) => Promise<PortfolioStrategyProfileItem>;
}

export function StrategyProfileEditor({ accountId, profile, onSave }: StrategyProfileEditorProps) {
  const [form, setForm] = useState({
    objective: '',
    horizon: '',
    riskLevel: 'medium' as PortfolioRiskLevel,
    maxPositionWeightPct: '20',
    notes: '',
  });
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ tone: 'success' | 'danger'; message: string } | null>(null);

  useEffect(() => {
    setForm({
      objective: profile?.objective ?? '',
      horizon: profile?.horizon ?? '',
      riskLevel: profile?.riskLevel ?? 'medium',
      maxPositionWeightPct: String((profile?.maxPositionWeight ?? 0.2) * 100),
      notes: profile?.notes ?? '',
    });
    setFeedback(null);
  }, [accountId, profile]);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!accountId || saving) return;
    try {
      setSaving(true);
      setFeedback(null);
      await onSave({
        objective: form.objective.trim(),
        horizon: form.horizon.trim(),
        riskLevel: form.riskLevel,
        maxPositionWeight: Number(form.maxPositionWeightPct) / 100,
        notes: form.notes.trim() || undefined,
      });
      setFeedback({ tone: 'success', message: '策略资料已保存。' });
    } catch (caught) {
      setFeedback({ tone: 'danger', message: getParsedApiError(caught).message });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card padding="md">
      <h3 className="text-sm font-semibold text-foreground">组合策略资料</h3>
      <p className="mt-1 text-xs text-secondary">用于风险提示和未来模拟交易资格判断，不会自动发出订单。</p>
      <form className="mt-4 space-y-2" onSubmit={handleSubmit}>
        <label className="block text-xs text-secondary">
          <span>投资目标</span>
          <input aria-label="投资目标" className={`${INPUT_CLASS} mt-1`} value={form.objective} onChange={(event) => setForm((current) => ({ ...current, objective: event.target.value }))} required />
        </label>
        <label className="block text-xs text-secondary">
          <span>投资期限</span>
          <input aria-label="投资期限" className={`${INPUT_CLASS} mt-1`} value={form.horizon} onChange={(event) => setForm((current) => ({ ...current, horizon: event.target.value }))} required />
        </label>
        <div className="grid grid-cols-2 gap-2">
          <label className="text-xs text-secondary">
            <span>风险等级</span>
            <select aria-label="风险等级" className={`${INPUT_CLASS} mt-1 appearance-none`} value={form.riskLevel} onChange={(event) => setForm((current) => ({ ...current, riskLevel: event.target.value as PortfolioRiskLevel }))}>
              <option value="low">低</option>
              <option value="medium">中</option>
              <option value="high">高</option>
            </select>
          </label>
          <label className="text-xs text-secondary">
            <span>单一持仓上限（%）</span>
            <input aria-label="单一持仓上限（%）" className={`${INPUT_CLASS} mt-1`} type="number" min="0.01" max="100" step="0.01" value={form.maxPositionWeightPct} onChange={(event) => setForm((current) => ({ ...current, maxPositionWeightPct: event.target.value }))} required />
          </label>
        </div>
        <label className="block text-xs text-secondary">
          <span>备注（可选）</span>
          <textarea aria-label="策略备注" className="input-surface input-focus-glow mt-1 min-h-20 w-full rounded-xl border bg-transparent px-3 py-2 text-sm focus:outline-none" value={form.notes} onChange={(event) => setForm((current) => ({ ...current, notes: event.target.value }))} />
        </label>
        <button type="submit" className="btn-secondary w-full" disabled={!accountId || saving}>
          {saving ? '保存中...' : '保存策略资料'}
        </button>
      </form>
      {feedback ? <InlineAlert variant={feedback.tone} message={feedback.message} className="mt-3 rounded-lg px-3 py-2 text-xs shadow-none" /> : null}
    </Card>
  );
}
