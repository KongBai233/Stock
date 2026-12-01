import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { PortfolioReconciliationItem } from '../../../types/portfolio';
import { ReconciliationPanel } from '../ReconciliationPanel';

const blockingResult: PortfolioReconciliationItem = {
  id: 51,
  accountId: 7,
  batchId: 11,
  asOf: '2026-08-14T10:00:00',
  status: 'blocking',
  baseCurrency: 'CNY',
  fxStale: false,
  unavailableReasons: [],
  tolerances: { quantity: 1e-8, unitCost: 0.01, cash: 0.01, marketValue: 0.01 },
  brokerSnapshot: {},
  calculatedSnapshot: {},
  differences: [
    {
      kind: 'quantity',
      severity: 'blocking',
      market: 'cn',
      symbol: '600519',
      brokerValue: 100,
      ledgerValue: 90,
      delta: 10,
      tolerance: 1e-8,
    },
    {
      kind: 'unit_cost',
      severity: 'warning',
      market: 'cn',
      symbol: '600519',
      brokerValue: 1510,
      ledgerValue: 1500,
      delta: 10,
      tolerance: 0.01,
    },
  ],
  createdAt: '2026-08-14T10:00:01',
};

describe('ReconciliationPanel', () => {
  it('uses text as well as color for blocking differences and separates broker from ledger costs', () => {
    render(
      <ReconciliationPanel
        accountId={7}
        baseCurrency="CNY"
        positions={[]}
        latest={blockingResult}
        onSubmit={vi.fn()}
      />,
    );

    expect(screen.getByText('阻断差异')).toBeInTheDocument();
    const quantityDifference = screen.getByTestId('reconciliation-difference-quantity');
    expect(within(quantityDifference).getByText('数量不一致')).toBeInTheDocument();
    expect(within(quantityDifference).getByText('券商申报值：100')).toBeInTheDocument();
    expect(within(quantityDifference).getByText('账本计算值：90')).toBeInTheDocument();

    const costDifference = screen.getByTestId('reconciliation-difference-unit_cost');
    expect(within(costDifference).getByText('券商申报成本：1510')).toBeInTheDocument();
    expect(within(costDifference).getByText('账本计算平均成本：1500')).toBeInTheDocument();
  });
});
