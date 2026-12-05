import type { FxRefreshFeedback } from '../../utils/portfolioFormat';
import {
  formatMoney,
  getFxRefreshFeedbackVariant,
} from '../../utils/portfolioFormat';
import type { PortfolioSnapshotResponse } from '../../types/portfolio';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { PORTFOLIO_TEXT } from '../../locales/featureText';
import { Badge, Card, InlineAlert } from '../common';

export interface PortfolioSummaryCardsProps {
  snapshot: PortfolioSnapshotResponse | null;
  hasAccounts: boolean;
  loading: boolean;
  fxRefreshing: boolean;
  fxRefreshFeedback: FxRefreshFeedback | null;
  onRefreshFx: () => void;
}

export function PortfolioSummaryCards({
  snapshot,
  hasAccounts,
  loading,
  fxRefreshing,
  fxRefreshFeedback,
  onRefreshFx,
}: PortfolioSummaryCardsProps) {
  const { language } = useUiLanguage();
  const text = PORTFOLIO_TEXT[language];
  const currency = snapshot?.currency || 'CNY';

  return (
    <section className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4" aria-label="组合摘要">
      <Card variant="gradient" padding="md">
        <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-secondary-text">{text.totalEquity}</p>
        <p className="mt-2 truncate text-2xl font-semibold tabular-nums tracking-tight text-foreground">{formatMoney(snapshot?.totalEquity, currency)}</p>
      </Card>
      <Card variant="gradient" padding="md">
        <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-secondary-text">{text.totalMarketValue}</p>
        <p className="mt-2 truncate text-2xl font-semibold tabular-nums tracking-tight text-foreground">{formatMoney(snapshot?.totalMarketValue, currency)}</p>
      </Card>
      <Card variant="gradient" padding="md">
        <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-secondary-text">{text.totalCash}</p>
        <p className="mt-2 truncate text-2xl font-semibold tabular-nums tracking-tight text-foreground">{formatMoney(snapshot?.totalCash, currency)}</p>
      </Card>
      <Card variant="gradient" padding="md">
        <div className="flex items-start justify-between gap-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-secondary-text">{text.fxStatus}</p>
          <button
            type="button"
            className="btn-secondary !px-3 !py-1 !text-xs shrink-0"
            onClick={onRefreshFx}
            disabled={!hasAccounts || loading || fxRefreshing}
          >
            {fxRefreshing ? text.refreshing : text.refreshFx}
          </button>
        </div>
        <div className="mt-2">
          {snapshot?.fxStale
            ? <Badge variant="warning">{text.stale}</Badge>
            : <Badge variant="success">{text.latest}</Badge>}
        </div>
        {fxRefreshFeedback ? (
          <InlineAlert
            variant={getFxRefreshFeedbackVariant(fxRefreshFeedback.tone)}
            title={text.fxRefreshResult}
            message={fxRefreshFeedback.text}
            className="mt-3 rounded-xl px-3 py-2 text-xs shadow-none"
          />
        ) : null}
      </Card>
    </section>
  );
}
