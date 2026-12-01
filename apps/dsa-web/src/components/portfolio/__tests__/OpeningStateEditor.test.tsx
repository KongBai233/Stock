import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { OpeningStateEditor } from '../OpeningStateEditor';

describe('OpeningStateEditor', () => {
  const onSavePosition = vi.fn();
  const onSaveCash = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    onSavePosition.mockResolvedValue(undefined);
    onSaveCash.mockResolvedValue(undefined);
  });

  it('saves typed instrument and opening-position inputs without replacing prior records', async () => {
    render(
      <OpeningStateEditor
        accountId={7}
        positions={[
          {
            id: 1,
            accountId: 7,
            market: 'cn',
            symbol: '600519',
            effectiveDate: '2025-12-31',
            quantity: 100,
            unitCost: 1500,
            brokerUnitCost: 1501,
            createdAt: '2026-08-14T09:00:00',
          },
        ]}
        cashBalances={[]}
        onSavePosition={onSavePosition}
        onSaveCash={onSaveCash}
      />,
    );

    expect(screen.getByText(/600519/)).toBeInTheDocument();
    expect(screen.getByText(/账本计算成本 1500/)).toBeInTheDocument();
    expect(screen.getByText(/券商申报成本 1501/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('市场'), { target: { value: 'hk' } });
    fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '00700' } });
    fireEvent.change(screen.getByLabelText('证券币种'), { target: { value: 'HKD' } });
    fireEvent.change(screen.getByLabelText('每手股数'), { target: { value: '100' } });
    fireEvent.change(screen.getByLabelText('生效日期'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('期初数量'), { target: { value: '200' } });
    fireEvent.change(screen.getByLabelText('账本计算单位成本'), { target: { value: '300' } });
    fireEvent.change(screen.getByLabelText('券商申报单位成本'), { target: { value: '301' } });
    fireEvent.click(screen.getByRole('button', { name: '保存期初持仓' }));

    await waitFor(() => {
      expect(onSavePosition).toHaveBeenCalledWith({
        instrument: {
          market: 'hk',
          symbol: '00700',
          assetType: 'stock',
          currency: 'HKD',
          lotSize: 100,
          name: undefined,
          metadata: {},
        },
        opening: {
          market: 'hk',
          symbol: '00700',
          effectiveDate: '2026-01-01',
          quantity: 200,
          unitCost: 300,
          brokerUnitCost: 301,
        },
      });
    });
    expect(screen.getByText(/600519/)).toBeInTheDocument();
  });

  it('appends typed opening cash', async () => {
    render(
      <OpeningStateEditor
        accountId={7}
        positions={[]}
        cashBalances={[]}
        onSavePosition={onSavePosition}
        onSaveCash={onSaveCash}
      />,
    );

    fireEvent.change(screen.getByLabelText('期初现金币种'), { target: { value: 'HKD' } });
    fireEvent.change(screen.getByLabelText('期初现金生效日期'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('期初现金金额'), { target: { value: '5000' } });
    fireEvent.click(screen.getByRole('button', { name: '保存期初现金' }));

    await waitFor(() => {
      expect(onSaveCash).toHaveBeenCalledWith({
        currency: 'HKD',
        effectiveDate: '2026-01-01',
        amount: 5000,
      });
    });
  });
});
