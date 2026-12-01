import type React from 'react';
import { Badge } from '../common';
import type { EvidenceQualityItem } from '../../types/consensus';
import { formatDateTime } from '../../utils/format';

interface EvidenceQualityPanelProps {
  evidence: EvidenceQualityItem;
}

function qualityVariant(status: string): 'success' | 'warning' | 'danger' | 'default' {
  if (status === 'good') return 'success';
  if (status === 'usable' || status === 'limited') return 'warning';
  if (status === 'poor') return 'danger';
  return 'default';
}

function QualityList({ label, items }: { label: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <p className="text-xs font-medium text-muted-text">{label}</p>
      <ul className="mt-1 space-y-1 text-sm text-secondary-text">
        {items.map((item, index) => <li key={`${item}-${index}`}>· {item}</li>)}
      </ul>
    </div>
  );
}

export const EvidenceQualityPanel: React.FC<EvidenceQualityPanelProps> = ({ evidence }) => (
  <section className="rounded-xl border border-border/60 bg-elevated/35 p-4" aria-label="证据质量">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <p className="text-sm font-semibold text-foreground">证据质量</p>
        <p className="mt-1 text-xs text-muted-text">
          {formatDateTime(evidence.asOf)} · 哈希 {evidence.evidencePackHash.slice(0, 12)}
        </p>
      </div>
      <div className="flex items-center gap-2">
        <Badge variant={qualityVariant(evidence.qualityStatus)}>{evidence.qualityStatus}</Badge>
        {evidence.overallScore != null ? <span className="font-mono text-sm">{evidence.overallScore}/100</span> : null}
      </div>
    </div>
    <div className="mt-3 grid gap-3 md:grid-cols-2">
      <QualityList label="限制" items={evidence.limitations} />
      <QualityList label="警告" items={evidence.warnings} />
      <QualityList label="冲突" items={evidence.conflicts} />
      <QualityList label="陈旧字段" items={evidence.staleFields} />
      <QualityList label="降级字段" items={evidence.fallbackFields} />
    </div>
  </section>
);
