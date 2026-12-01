import { useEffect, useMemo, useState } from 'react';
import { getParsedApiError } from '../../api/error';
import type {
  PortfolioImportBatchCommitResponse,
  PortfolioImportBatchDetail,
  PortfolioImportBrokerItem,
} from '../../types/portfolio';
import { formatBrokerLabel } from '../../utils/portfolioFormat';
import { Badge, Card, InlineAlert } from '../common';

const INPUT_CLASS =
  'input-surface input-focus-glow h-11 w-full rounded-xl border bg-transparent px-4 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';

export interface ImportBatchWizardProps {
  accountId?: number;
  brokers: PortfolioImportBrokerItem[];
  brokerWarning?: string | null;
  postingEligible?: boolean;
  postingBlockedReason?: string;
  onCreateBatch: (input: {
    accountId: number;
    broker: string;
    file: File;
  }) => Promise<PortfolioImportBatchDetail>;
  onCommitBatch: (batchId: number) => Promise<PortfolioImportBatchCommitResponse>;
  onCommitted?: (batch: PortfolioImportBatchCommitResponse) => void;
}

const rowStatusLabels = {
  accepted: '可提交',
  needs_review: '需要复核',
  duplicate: '重复',
  committed: '已提交',
  failed: '失败',
} as const;

const rowStatusVariants = {
  accepted: 'success',
  needs_review: 'warning',
  duplicate: 'default',
  committed: 'success',
  failed: 'danger',
} as const;

function pickInitialBroker(brokers: PortfolioImportBrokerItem[]): string {
  return brokers.find((item) => item.broker === 'citic')?.broker ?? brokers[0]?.broker ?? 'citic';
}

export function ImportBatchWizard({
  accountId,
  brokers,
  brokerWarning,
  postingEligible = true,
  postingBlockedReason = '券商资料需要复核，确认前不能过账或进入模拟交易。',
  onCreateBatch,
  onCommitBatch,
  onCommitted,
}: ImportBatchWizardProps) {
  const [broker, setBroker] = useState(() => pickInitialBroker(brokers));
  const [file, setFile] = useState<File | null>(null);
  const [batch, setBatch] = useState<PortfolioImportBatchDetail | null>(null);
  const [creating, setCreating] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [committedMessage, setCommittedMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!brokers.some((item) => item.broker === broker)) {
      setBroker(pickInitialBroker(brokers));
    }
  }, [broker, brokers]);

  useEffect(() => {
    setFile(null);
    setBatch(null);
    setError(null);
    setCommittedMessage(null);
  }, [accountId]);

  const commitBlockedReason = useMemo(() => {
    if (!accountId) return '请先选择具体账户。';
    if (!batch) return '必须先上传文件并完成持久化预览。';
    if (batch.status === 'committed') return '该批次已经提交。';
    if (batch.status !== 'staged' || batch.needsReviewCount > 0 || batch.failedCount > 0) {
      return '复核完成前不能过账或进入模拟交易。';
    }
    if (batch.acceptedCount <= 0) return '批次没有可提交记录。';
    if (!postingEligible) return postingBlockedReason;
    return null;
  }, [accountId, batch, postingBlockedReason, postingEligible]);

  const handleCreate = async () => {
    if (!accountId || !file) return;
    try {
      setCreating(true);
      setError(null);
      setCommittedMessage(null);
      const created = await onCreateBatch({ accountId, broker, file });
      setBatch(created);
    } catch (reason) {
      setError(getParsedApiError(reason).message);
    } finally {
      setCreating(false);
    }
  };

  const handleCommit = async () => {
    if (!batch || commitBlockedReason) return;
    try {
      setCommitting(true);
      setError(null);
      const committed = await onCommitBatch(batch.id);
      setBatch(committed);
      setCommittedMessage('批次已提交，可以开始券商对账。');
      onCommitted?.(committed);
    } catch (reason) {
      setError(getParsedApiError(reason).message);
    } finally {
      setCommitting(false);
    }
  };

  return (
    <Card padding="md">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">中信账单导入</h3>
          <p className="mt-1 text-xs text-secondary">上传并检查标准化结果后，整批一次性写入账本。</p>
        </div>
        {batch ? <Badge variant={batch.status === 'staged' ? 'info' : batch.status === 'committed' ? 'success' : 'warning'}>{batch.status}</Badge> : null}
      </div>

      <div className="mt-4 space-y-3">
        {brokerWarning ? <InlineAlert variant="warning" message={brokerWarning} className="rounded-lg px-3 py-2 text-xs shadow-none" /> : null}
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          <label className="space-y-1 text-xs text-secondary">
            <span>券商</span>
            <select
              aria-label="券商"
              className={`${INPUT_CLASS} appearance-none`}
              value={broker}
              onChange={(event) => {
                setBroker(event.target.value);
                setBatch(null);
                setCommittedMessage(null);
              }}
            >
              {brokers.length > 0 ? brokers.map((item) => (
                <option key={item.broker} value={item.broker}>
                  {formatBrokerLabel(item.broker, item.displayName)}
                </option>
              )) : <option value="citic">citic（中信）</option>}
            </select>
          </label>
          <label className="space-y-1 text-xs text-secondary">
            <span>选择券商文件</span>
            <input
              aria-label="选择券商文件"
              className={`${INPUT_CLASS} file:mr-3 file:rounded-md file:border-0 file:bg-white/10 file:px-3 file:py-1 file:text-xs file:text-foreground`}
              type="file"
              accept=".csv,.xlsx"
              onChange={(event) => {
                setFile(event.target.files?.[0] ?? null);
                setBatch(null);
                setError(null);
                setCommittedMessage(null);
              }}
            />
          </label>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row">
          <button
            type="button"
            className="btn-secondary flex-1"
            disabled={!accountId || !file || creating || committing}
            onClick={() => void handleCreate()}
          >
            {creating ? '预览中...' : '上传并预览'}
          </button>
          <button
            type="button"
            className="btn-secondary flex-1"
            disabled={Boolean(commitBlockedReason) || creating || committing}
            onClick={() => void handleCommit()}
          >
            {committing ? '提交中...' : '提交批次'}
          </button>
        </div>

        {batch ? (
          <div className="space-y-3 rounded-xl border border-white/10 bg-white/[0.02] p-3">
            <div className="flex flex-wrap gap-2 text-xs">
              <Badge variant="success">可提交 {batch.acceptedCount} 条</Badge>
              <Badge>重复 {batch.duplicateCount} 条</Badge>
              <Badge variant={batch.needsReviewCount > 0 ? 'warning' : 'default'}>需要复核 {batch.needsReviewCount} 条</Badge>
              <Badge variant={batch.failedCount > 0 ? 'danger' : 'default'}>失败 {batch.failedCount} 条</Badge>
            </div>
            <div className="max-h-72 space-y-2 overflow-auto">
              {batch.rows.map((row) => (
                <div key={row.id} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-secondary">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span>第 {row.sourceLineNumber} 行 · {row.eventType ?? '未识别事件'}</span>
                    <Badge variant={rowStatusVariants[row.validationStatus]}>{rowStatusLabels[row.validationStatus]}</Badge>
                  </div>
                  {row.validationError ? <p className="mt-2 text-warning">{row.validationError}</p> : null}
                  <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-secondary">
                    {JSON.stringify(row.normalized, null, 2)}
                  </pre>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {commitBlockedReason && batch ? (
          <InlineAlert variant="warning" message={commitBlockedReason} className="rounded-lg px-3 py-2 text-xs shadow-none" />
        ) : null}
        {error ? <InlineAlert variant="danger" title="导入未完成" message={error} className="rounded-lg px-3 py-2 text-xs shadow-none" /> : null}
        {committedMessage ? <InlineAlert variant="success" message={committedMessage} className="rounded-lg px-3 py-2 text-xs shadow-none" /> : null}
      </div>
    </Card>
  );
}
