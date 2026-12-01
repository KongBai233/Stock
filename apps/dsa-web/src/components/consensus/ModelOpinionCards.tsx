import type React from 'react';
import { Badge } from '../common';
import type { ModelOpinionItem } from '../../types/consensus';
import { formatUsageTokens } from './usage';

interface ModelOpinionCardsProps {
  opinions: ModelOpinionItem[];
  revealAudit?: boolean;
}

export const ModelOpinionCards: React.FC<ModelOpinionCardsProps> = ({ opinions, revealAudit = false }) => (
  <div className="grid gap-3 xl:grid-cols-3">
    {opinions.map((opinion, index) => (
      <article
        key={opinion.anonymousLabel ?? `${opinion.status}-${index}`}
        className="rounded-xl border border-border/60 bg-elevated/30 p-4"
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="flex h-8 w-8 items-center justify-center rounded-full bg-cyan/10 font-mono font-semibold text-cyan">
              {opinion.anonymousLabel ?? '?'}
            </span>
            <div>
              <p className="text-sm font-semibold">匿名观点 {opinion.anonymousLabel ?? '--'}</p>
              {revealAudit && opinion.providerId ? (
                <p className="text-xs text-muted-text">{opinion.providerId} / {opinion.modelName ?? '--'}</p>
              ) : null}
            </div>
          </div>
          <Badge variant={opinion.status === 'succeeded' ? 'success' : 'danger'}>{opinion.status}</Badge>
        </div>
        {opinion.stance ? (
          <p className="mt-3 text-sm">
            方向 <strong>{opinion.stance}</strong> · 置信度 {opinion.confidence == null ? '--' : `${Math.round(opinion.confidence * 100)}%`}
          </p>
        ) : null}
        {opinion.thesis.length > 0 ? <p className="mt-2 text-sm text-secondary-text">{opinion.thesis.join('；')}</p> : null}
        {opinion.risks.length > 0 ? <p className="mt-2 text-xs text-warning">风险：{opinion.risks.join('；')}</p> : null}
        {opinion.errorCode ? <p className="mt-2 text-xs text-danger">错误码：{opinion.errorCode}</p> : null}
        <p className="mt-3 text-xs text-muted-text">
          {formatUsageTokens(opinion.usage)} · ¥{opinion.actualCostCny ?? opinion.estimatedCostCny}
          {opinion.latencyMs == null ? '' : ` · ${opinion.latencyMs}ms`}
        </p>
      </article>
    ))}
  </div>
);
