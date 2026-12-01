import type React from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { RefreshCw, Scale } from 'lucide-react';
import { consensusApi } from '../../api/consensus';
import { getParsedApiError, type ParsedApiError } from '../../api/error';
import type { ConsensusRunDetail, ConsensusRunSummary, ConsensusStatus } from '../../types/consensus';
import { formatDateTime } from '../../utils/format';
import { ApiErrorAlert, Badge, Card, EmptyState, Loading } from '../common';
import { EvidenceQualityPanel } from './EvidenceQualityPanel';
import { ModelOpinionCards } from './ModelOpinionCards';
import { formatUsageTokens } from './usage';

const statusLabel: Record<ConsensusStatus, string> = {
  created: '待采集',
  collecting: '采集中',
  judging: '裁决中',
  complete: '完整',
  incomplete: '不完整',
  judge_failed: '裁决失败',
  blocked: '已拦截',
};

function statusVariant(status: ConsensusStatus): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'complete') return 'success';
  if (status === 'blocked' || status === 'judge_failed') return 'danger';
  if (status === 'incomplete') return 'warning';
  return 'info';
}

function redactAuditIdentity(run: ConsensusRunDetail): ConsensusRunDetail {
  return {
    ...run,
    opinions: run.opinions.map((opinion) => ({
      ...opinion,
      providerId: null,
      modelName: null,
      backendName: null,
    })),
    decisionAudit: run.decisionAudit
      ? {
          ...run.decisionAudit,
          judgeProviderId: null,
          judgeModel: null,
          judgeBackend: null,
        }
      : null,
  };
}

function BulletList({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <p className="text-xs font-medium uppercase tracking-wide text-muted-text">{title}</p>
      <ul className="mt-1 space-y-1 text-sm text-secondary-text">
        {items.map((item, index) => <li key={`${item}-${index}`}>· {item}</li>)}
      </ul>
    </div>
  );
}

interface ConsensusPanelProps {
  subjectMarket?: ConsensusRunSummary['subjectMarket'];
  subjectSymbol?: string;
}

export const ConsensusPanel: React.FC<ConsensusPanelProps> = ({ subjectMarket, subjectSymbol }) => {
  const [runs, setRuns] = useState<ConsensusRunSummary[]>([]);
  const [detail, setDetail] = useState<ConsensusRunDetail | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [revealAudit, setRevealAudit] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const requestIdRef = useRef(0);

  const load = useCallback(async (preferredId?: number, reveal = revealAudit) => {
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    const expectedId = preferredId ?? selectedId;
    if (expectedId != null) {
      setDetail((prev) => (prev && prev.id === expectedId ? prev : null));
    }
    setLoading(true);
    try {
      const response = await consensusApi.listRuns({ page: 1, pageSize: 20, ...(subjectMarket && { subjectMarket, subjectSymbol }) });
      if (requestIdRef.current !== requestId) return;
      setRuns(response.items);
      const targetId = preferredId ?? selectedId ?? response.items[0]?.id ?? null;
      setSelectedId(targetId);
      setDetail((prev) => (prev && targetId != null && prev.id === targetId ? prev : null));
      const nextDetail = targetId == null ? null : await consensusApi.getRun(targetId, reveal);
      if (requestIdRef.current !== requestId) return;
      setDetail(nextDetail == null ? null : reveal ? nextDetail : redactAuditIdentity(nextDetail));
      setError(null);
    } catch (loadError) {
      if (requestIdRef.current !== requestId) return;
      setDetail((prev) => (prev && expectedId != null && prev.id === expectedId ? prev : null));
      setError(getParsedApiError(loadError));
    } finally {
      if (requestIdRef.current === requestId) {
        setLoading(false);
      }
    }
  }, [revealAudit, selectedId, subjectMarket, subjectSymbol]);

  useEffect(() => {
    void load();
    // Initial fetch only; later selections call load explicitly.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const choose = (runId: number) => {
    setSelectedId(runId);
    setDetail((prev) => (prev && prev.id === runId ? prev : null));
    void load(runId);
  };

  const toggleAudit = (checked: boolean) => {
    setRevealAudit(checked);
    if (!checked) {
      setDetail((prev) => (prev ? redactAuditIdentity(prev) : prev));
    }
    const targetId = selectedId ?? detail?.id ?? null;
    if (targetId != null) {
      void load(targetId, checked);
    } else if (!checked) {
      requestIdRef.current += 1;
    }
  };

  return (
    <Card title="多模型共识" subtitle="ANONYMOUS CONSENSUS" variant="bordered" padding="md">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-3xl text-sm text-secondary-text">三个独立观点经匿名裁决后展示；拦截和不完整状态不会伪装成可执行结论。</p>
        <button type="button" className="btn-secondary inline-flex items-center gap-2" onClick={() => void load()}>
          <RefreshCw className="h-4 w-4" /> 刷新共识
        </button>
      </div>
      {error ? <ApiErrorAlert className="mt-3" error={error} /> : null}
      {loading && runs.length === 0 ? <Loading label="正在加载共识记录" /> : null}
      {loading && runs.length > 0 && detail == null ? <Loading label="正在加载共识详情" /> : null}
      {!loading && runs.length === 0 ? (
        <EmptyState icon={<Scale className="h-6 w-6" />} title="暂无共识记录" description="监控或手动分析产生共识后会显示在这里。" />
      ) : null}
      {runs.length > 0 ? (
        <div className="mt-4 flex gap-2 overflow-x-auto pb-2">
          {runs.map((run) => (
            <button
              key={run.id}
              type="button"
              className={`min-w-44 rounded-xl border p-3 text-left ${selectedId === run.id ? 'border-cyan/60 bg-cyan/8' : 'border-border/60 bg-elevated/25'}`}
              onClick={() => choose(run.id)}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-sm">{run.subjectSymbol}</span>
                <Badge variant={statusVariant(run.status)}>{statusLabel[run.status] ?? run.status}</Badge>
              </div>
              <p className="mt-2 text-xs text-muted-text">{formatDateTime(run.startedAt)}</p>
            </button>
          ))}
        </div>
      ) : null}
      {detail ? (
        <div className="mt-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Badge variant={statusVariant(detail.status)}>{statusLabel[detail.status] ?? detail.status}</Badge>
              <span className="text-sm text-secondary-text">{detail.subjectMarket.toUpperCase()} · {detail.subjectSymbol} · {detail.analysisMode}</span>
            </div>
            <label className="flex items-center gap-2 text-sm text-secondary-text">
              <input type="checkbox" checked={revealAudit} onChange={(event) => toggleAudit(event.target.checked)} />
              显示本地模型审计身份
            </label>
          </div>
          <EvidenceQualityPanel evidence={detail.evidence} />
          {subjectMarket === detail.subjectMarket && subjectSymbol === detail.subjectSymbol
            && detail.status === 'complete' && /^[a-f0-9]{64}$/i.test(detail.evidencePackHash) && (
              <Link className="btn-secondary inline-block" to={`/paper-trading?${new URLSearchParams({
                market: detail.subjectMarket, symbol: detail.subjectSymbol, run: String(detail.id), evidence: detail.evidencePackHash,
              })}`}>填写模拟提案</Link>
            )}
          <ModelOpinionCards opinions={detail.opinions} revealAudit={revealAudit} />
          {detail.result ? (
            <section className="grid gap-3 rounded-xl border border-border/60 p-4 md:grid-cols-2">
              <div>
                <p className="text-sm font-semibold">守护后结论</p>
                <p className="mt-1 text-sm text-secondary-text">
                  {detail.result.direction ?? '无方向'} · 置信度 {detail.result.confidence == null ? '--' : `${Math.round(detail.result.confidence * 100)}%`}
                </p>
              </div>
              <div className="text-sm text-secondary-text">
                守护状态：{detail.decisionAudit?.guardrailState ?? '--'}
                {detail.decisionAudit?.guardrailReasons.length ? `（${detail.decisionAudit.guardrailReasons.join('；')}）` : ''}
                {detail.decisionAudit?.errorCode ? ` · 裁决错误：${detail.decisionAudit.errorCode}` : ''}
              </div>
              <BulletList title="共识" items={detail.result.agreement} />
              <BulletList title="分歧" items={detail.result.dissent} />
              {detail.result.strongestDissent && !detail.result.dissent.includes(detail.result.strongestDissent) ? (
                <p className="text-sm text-secondary-text md:col-span-2">
                  最强反方：{detail.result.strongestDissent}
                </p>
              ) : null}
              <BulletList title="失效条件" items={detail.result.invalidationConditions} />
              <BulletList title="下一步检查" items={detail.result.nextChecks} />
              <p className="text-xs text-muted-text md:col-span-2">
                总成本 ¥{detail.actualCostCny ?? detail.estimatedCostCny}
                {detail.decisionAudit ? ` · 裁决 ${formatUsageTokens(detail.decisionAudit.usage)}` : ''}
                {revealAudit && detail.decisionAudit?.judgeProviderId
                  ? ` · 裁决模型：${detail.decisionAudit.judgeProviderId} / ${detail.decisionAudit.judgeModel ?? '--'}`
                  : ''}
              </p>
            </section>
          ) : null}
        </div>
      ) : null}
    </Card>
  );
};
