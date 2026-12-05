import type { DecisionSignalItem } from '../../types/decisionSignals';
import type { PortfolioPositionItem } from '../../types/portfolio';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { PORTFOLIO_TEXT } from '../../locales/featureText';
import { formatUiText } from '../../i18n/uiText';
import {
  formatPositionMoney,
  formatPositionPrice,
  formatSignedPct,
  getPositionPriceLabel,
  hasPositionPrice,
} from '../../utils/portfolioFormat';
import { PortfolioSignalSummary } from '../decision-signals/DecisionSignalDisplay';
import { Card, EmptyState, InlineAlert } from '../common';

export type PortfolioPositionRow = PortfolioPositionItem & {
  accountId: number;
  accountName: string;
};

export interface PositionTableProps {
  rows: PortfolioPositionRow[];
  signalByPositionKey: Map<string, DecisionSignalItem>;
  signalsLoading: boolean;
  signalsWarning?: string | null;
  analysisLoadingKey?: string | null;
  onAnalyze: (row: PortfolioPositionRow) => void;
}

function getPortfolioPositionRowKey(row: PortfolioPositionRow): string {
  return `${row.accountId}-${row.symbol}-${row.market}`;
}

export function PositionTable({
  rows,
  signalByPositionKey,
  signalsLoading,
  signalsWarning,
  analysisLoadingKey,
  onAnalyze,
}: PositionTableProps) {
  const { language, t } = useUiLanguage();
  const text = PORTFOLIO_TEXT[language];

  return (
    <Card className="xl:col-span-2" padding="md">
      <div className="mb-4 flex items-center justify-between">
        <h2 className="text-base font-semibold tracking-tight text-foreground">{text.positionsTitle}</h2>
        <span className="rounded-full border border-border/60 bg-elevated/60 px-2.5 py-0.5 text-xs tabular-nums text-secondary-text">{formatUiText(text.countItems, { count: rows.length })}</span>
      </div>
      {signalsWarning ? (
        <InlineAlert
          variant="warning"
          title={t('decisionSignals.portfolioWarningTitle')}
          message={signalsWarning}
          className="mb-3 rounded-xl px-3 py-2 text-xs shadow-none"
        />
      ) : null}
      {rows.length === 0 ? (
        <EmptyState
          title={text.noPositionsTitle}
          description={text.noPositionsDescription}
          className="border-none bg-transparent px-4 py-8 shadow-none"
        />
      ) : (
        <div className="overflow-x-auto rounded-xl border border-border/60">
          <table className="min-w-[900px] w-full text-sm">
            <thead className="border-b border-border/60 bg-elevated/40 text-xs text-secondary-text">
              <tr>
                <th className="px-3 py-2.5 text-left font-medium">{text.account}</th>
                <th className="px-3 py-2.5 text-left font-medium">{text.code}</th>
                <th className="px-3 py-2.5 text-right font-medium">{text.quantity}</th>
                <th className="px-3 py-2.5 text-right font-medium">账本计算平均成本</th>
                <th className="px-3 py-2.5 text-right font-medium">{text.lastPrice}</th>
                <th className="px-3 py-2.5 text-right font-medium">{text.marketValue}</th>
                <th className="px-3 py-2.5 text-right font-medium">{text.unrealizedPnl}</th>
                <th className="px-3 py-2.5 text-right font-medium">{text.returnPct}</th>
                <th className="min-w-[9rem] px-3 py-2.5 text-right font-medium">{t('decisionSignals.portfolioColumn')}</th>
                <th className="w-20 px-3 py-2.5 text-right font-medium">{text.action}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const rowKey = getPortfolioPositionRowKey(row);
                const analyzing = analysisLoadingKey === rowKey;
                const signal = signalByPositionKey.get(rowKey);
                return (
                  <tr key={rowKey} className="border-b border-border/50 transition-colors last:border-b-0 hover:bg-primary/5">
                    <td className="px-3 py-2.5 text-secondary-text">{row.accountName}</td>
                    <td className="px-3 py-2.5 font-mono font-medium text-foreground">{row.symbol}</td>
                    <td className="px-3 py-2.5 text-right font-medium tabular-nums">{row.quantity.toFixed(2)}</td>
                    <td className="px-3 py-2.5 text-right font-medium tabular-nums">{row.avgCost.toFixed(4)}</td>
                    <td className="px-3 py-2.5 text-right font-medium tabular-nums">
                      <div>{formatPositionPrice(row)}</div>
                      <div className={`text-[11px] ${hasPositionPrice(row) ? 'text-secondary' : 'text-warning'}`}>
                        {getPositionPriceLabel(row)}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-right font-medium tabular-nums">{formatPositionMoney(row.marketValueBase, row)}</td>
                    <td className={`px-3 py-2.5 text-right font-medium tabular-nums ${
                      hasPositionPrice(row)
                        ? row.unrealizedPnlBase >= 0 ? 'text-success' : 'text-danger'
                        : 'text-secondary'
                    }`}>
                      {formatPositionMoney(row.unrealizedPnlBase, row)}
                    </td>
                    <td className={`px-3 py-2.5 text-right font-medium tabular-nums ${
                      hasPositionPrice(row) && row.unrealizedPnlPct !== null && row.unrealizedPnlPct !== undefined
                        ? row.unrealizedPnlPct >= 0 ? 'text-success' : 'text-danger'
                        : 'text-secondary'
                    }`}>
                      {formatSignedPct(row.unrealizedPnlPct)}
                    </td>
                    <td className="px-3 py-2.5 text-right align-top">
                      <PortfolioSignalSummary item={signal} loading={signalsLoading} />
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => onAnalyze(row)}
                        disabled={analyzing}
                        className="btn-secondary !px-3 !py-1 text-xs disabled:cursor-wait disabled:opacity-60"
                      >
                        {analyzing ? text.submitting : text.analyze}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
