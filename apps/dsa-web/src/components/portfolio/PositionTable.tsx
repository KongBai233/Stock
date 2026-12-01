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
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-semibold text-foreground">{text.positionsTitle}</h2>
        <span className="text-xs text-secondary">{formatUiText(text.countItems, { count: rows.length })}</span>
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
        <div className="overflow-x-auto">
          <table className="min-w-[900px] w-full text-sm">
            <thead className="border-b border-white/10 text-xs text-secondary">
              <tr>
                <th className="py-2 pr-2 text-left">{text.account}</th>
                <th className="py-2 pr-2 text-left">{text.code}</th>
                <th className="py-2 pr-2 text-right">{text.quantity}</th>
                <th className="py-2 pr-2 text-right">账本计算平均成本</th>
                <th className="py-2 pr-2 text-right">{text.lastPrice}</th>
                <th className="py-2 pr-2 text-right">{text.marketValue}</th>
                <th className="py-2 pr-3 text-right">{text.unrealizedPnl}</th>
                <th className="py-2 pr-3 text-right">{text.returnPct}</th>
                <th className="min-w-[9rem] py-2 pr-3 text-right">{t('decisionSignals.portfolioColumn')}</th>
                <th className="w-20 py-2 text-right">{text.action}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const rowKey = getPortfolioPositionRowKey(row);
                const analyzing = analysisLoadingKey === rowKey;
                const signal = signalByPositionKey.get(rowKey);
                return (
                  <tr key={rowKey} className="border-b border-white/5">
                    <td className="py-2 pr-2 text-secondary">{row.accountName}</td>
                    <td className="py-2 pr-2 font-mono text-foreground">{row.symbol}</td>
                    <td className="py-2 pr-2 text-right">{row.quantity.toFixed(2)}</td>
                    <td className="py-2 pr-2 text-right">{row.avgCost.toFixed(4)}</td>
                    <td className="py-2 pr-2 text-right">
                      <div>{formatPositionPrice(row)}</div>
                      <div className={`text-[11px] ${hasPositionPrice(row) ? 'text-secondary' : 'text-warning'}`}>
                        {getPositionPriceLabel(row)}
                      </div>
                    </td>
                    <td className="py-2 pr-2 text-right">{formatPositionMoney(row.marketValueBase, row)}</td>
                    <td className={`py-2 pr-3 text-right ${
                      hasPositionPrice(row)
                        ? row.unrealizedPnlBase >= 0 ? 'text-success' : 'text-danger'
                        : 'text-secondary'
                    }`}>
                      {formatPositionMoney(row.unrealizedPnlBase, row)}
                    </td>
                    <td className={`py-2 pr-3 text-right ${
                      hasPositionPrice(row) && row.unrealizedPnlPct !== null && row.unrealizedPnlPct !== undefined
                        ? row.unrealizedPnlPct >= 0 ? 'text-success' : 'text-danger'
                        : 'text-secondary'
                    }`}>
                      {formatSignedPct(row.unrealizedPnlPct)}
                    </td>
                    <td className="py-2 pr-3 text-right align-top">
                      <PortfolioSignalSummary item={signal} loading={signalsLoading} />
                    </td>
                    <td className="py-2 text-right">
                      <button
                        type="button"
                        onClick={() => onAnalyze(row)}
                        disabled={analyzing}
                        className="btn-secondary px-2 py-1 text-xs disabled:cursor-wait disabled:opacity-60"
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
