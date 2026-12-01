import type React from 'react';
import { useState } from 'react';
import { getParsedApiError } from '../../api/error';
import type { PortfolioLedgerEventType, PortfolioReversalResponse } from '../../types/portfolio';
import { Badge, Card, EmptyState, InlineAlert } from '../common';

export interface PortfolioLedgerTimelineItem {
  key: string;
  eventType: PortfolioLedgerEventType;
  eventId: number;
  date: string;
  title: string;
  detail?: string;
}

export interface LedgerTimelineProps {
  events: PortfolioLedgerTimelineItem[];
  loading: boolean;
  writeEnabled: boolean;
  page: number;
  totalPages: number;
  filters?: React.ReactNode;
  onPageChange: (page: number) => void;
  onRefresh: () => void;
  onReverse: (input: {
    eventType: PortfolioLedgerEventType;
    eventId: number;
    reason: string;
  }) => Promise<PortfolioReversalResponse>;
}

export function LedgerTimeline({
  events,
  loading,
  writeEnabled,
  page,
  totalPages,
  filters,
  onPageChange,
  onRefresh,
  onReverse,
}: LedgerTimelineProps) {
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const [reversing, setReversing] = useState(false);
  const [reversedKeys, setReversedKeys] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState<string | null>(null);

  const handleReverse = async (item: PortfolioLedgerTimelineItem) => {
    const normalizedReason = reason.trim();
    if (!normalizedReason || reversing) return;
    try {
      setReversing(true);
      setError(null);
      await onReverse({
        eventType: item.eventType,
        eventId: item.eventId,
        reason: normalizedReason,
      });
      setReversedKeys((current) => new Set(current).add(item.key));
      setPendingKey(null);
      setReason('');
    } catch (caught) {
      setError(getParsedApiError(caught).message);
    } finally {
      setReversing(false);
    }
  };

  return (
    <Card padding="md">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">不可变账本时间线</h3>
          <p className="mt-1 text-xs text-secondary">纠错会追加冲正记录，原事件始终保留。</p>
        </div>
        <button type="button" className="btn-secondary text-xs" onClick={onRefresh} disabled={loading}>
          {loading ? '加载中...' : '刷新流水'}
        </button>
      </div>

      {filters ? <div className="mt-3">{filters}</div> : null}
      {error ? <InlineAlert variant="danger" message={error} className="mt-3 rounded-lg px-3 py-2 text-xs shadow-none" /> : null}

      <div className="mt-3 max-h-96 space-y-2 overflow-auto">
        {!loading && events.length === 0 ? (
          <EmptyState
            title="暂无流水"
            description="调整筛选条件，或先录入交易、资金流水和公司行为。"
            className="border-none bg-transparent px-3 py-6 shadow-none"
          />
        ) : null}
        {events.map((item) => {
          const reversed = reversedKeys.has(item.key);
          const pending = pendingKey === item.key;
          return (
            <article key={item.key} className="rounded-xl border border-white/10 bg-white/[0.02] px-3 py-3">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <time className="font-mono text-xs text-secondary">{item.date}</time>
                    <Badge variant={reversed ? 'history' : 'success'}>{reversed ? '已冲正' : '有效事件'}</Badge>
                  </div>
                  <p className="mt-2 text-sm font-medium text-foreground">{item.title}</p>
                  {item.detail ? <p className="mt-1 text-xs text-secondary">{item.detail}</p> : null}
                </div>
                {writeEnabled && !reversed ? (
                  <button
                    type="button"
                    className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                    onClick={() => {
                      setPendingKey(pending ? null : item.key);
                      setReason('');
                      setError(null);
                    }}
                  >
                    冲正
                  </button>
                ) : null}
              </div>
              {pending ? (
                <div className="mt-3 rounded-lg border border-warning/20 bg-warning/5 p-3">
                  <label className="block text-xs text-secondary">
                    <span>冲正原因</span>
                    <input
                      aria-label="冲正原因"
                      className="input-surface input-focus-glow mt-1 h-10 w-full rounded-xl border bg-transparent px-3 text-sm focus:outline-none"
                      value={reason}
                      onChange={(event) => setReason(event.target.value)}
                      maxLength={255}
                    />
                  </label>
                  <div className="mt-2 flex justify-end gap-2">
                    <button
                      type="button"
                      className="btn-secondary !px-3 !py-1 text-xs"
                      disabled={reversing}
                      onClick={() => {
                        setPendingKey(null);
                        setReason('');
                      }}
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      className="btn-secondary !px-3 !py-1 text-xs"
                      disabled={!reason.trim() || reversing}
                      onClick={() => void handleReverse(item)}
                    >
                      {reversing ? '冲正中...' : '确认冲正'}
                    </button>
                  </div>
                </div>
              ) : null}
            </article>
          );
        })}
      </div>

      <div className="mt-3 flex items-center justify-between text-xs text-secondary">
        <span>第 {page} / {Math.max(1, totalPages)} 页</span>
        <div className="flex gap-2">
          <button type="button" className="btn-secondary !px-3 !py-1 text-xs" disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
            上一页
          </button>
          <button type="button" className="btn-secondary !px-3 !py-1 text-xs" disabled={page >= totalPages} onClick={() => onPageChange(page + 1)}>
            下一页
          </button>
        </div>
      </div>
    </Card>
  );
}
