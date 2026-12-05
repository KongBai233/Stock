import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import PaperTradingPage from '../PaperTradingPage';

const { preview, submit, orders, fills } = vi.hoisted(() => ({
  preview: vi.fn(),
  submit: vi.fn(),
  orders: vi.fn(),
  fills: vi.fn(),
}));

vi.mock('../../api/portfolio', () => ({
  portfolioApi: { getAccounts: vi.fn().mockResolvedValue({ accounts: [
    { id: 1, name: '来源账本', broker: 'synthetic', isActive: true },
  ] }) },
}));

vi.mock('../../api/paperTrading', () => ({
  paperTradingApi: {
    accounts: vi.fn().mockResolvedValue([
      { id: 2, name: '测试模拟盘', market: 'cn', baseCurrency: 'CNY', sourceAccountId: 1, snapshotDate: '2026-08-13' },
    ]),
    proposals: vi.fn().mockResolvedValue([
      { proposalId: 'proposal-1', symbol: '600519', quantity: 100, limitPrice: 9.5, status: 'new' },
      { proposalId: 'proposal-2', symbol: '000001', status: 'rejected', reasonCodes: ['STALE_QUOTE'] },
    ]),
    orders,
    fills,
    feeProfile: vi.fn().mockResolvedValue(null),
    safety: vi.fn().mockResolvedValue({ mode: 'PAPER_VALIDATION', killSwitch: false }),
    report: vi.fn().mockResolvedValue(null),
    preview,
    submit,
  },
}));

beforeEach(() => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  preview.mockReset();
  submit.mockReset();
  orders.mockReset().mockResolvedValue([]);
  fills.mockReset().mockResolvedValue([]);
});

describe('PaperTradingPage', () => {
  it('prefills evidence for the matching market and still requires explicit order details', async () => {
    const hash = 'a'.repeat(64);
    render(<MemoryRouter initialEntries={[`/paper-trading?market=cn&symbol=600519&run=4&evidence=${hash}`]}>
      <UiLanguageProvider><PaperTradingPage /></UiLanguageProvider>
    </MemoryRouter>);
    expect(await screen.findByLabelText('标的代码')).toHaveValue('600519');
    expect(screen.getByLabelText('共识运行 ID')).toHaveValue(4);
    expect(screen.getByText('000001 · 报价已过期')).toBeInTheDocument();
    expect(screen.getByLabelText('证据哈希')).toHaveValue(hash);
    expect(screen.getByLabelText('数量')).toHaveValue(null);
    expect(screen.getByLabelText('限价')).toHaveValue(null);
    expect(screen.getByRole('button', { name: '提交模拟委托' })).toBeDisabled();
  });

  it('requires a successful risk preview and an explicit paper confirmation', async () => {
    preview
      .mockResolvedValueOnce({ allowed: false, reasons: [{ code: 'MISSING_QUOTE', message: 'missing quote' }], worstCaseCny: null })
      .mockResolvedValueOnce({ allowed: true, reasons: [], worstCaseCny: '955.01' });
    submit.mockResolvedValue({ status: 'submitted' });
    render(<MemoryRouter><UiLanguageProvider><PaperTradingPage /></UiLanguageProvider></MemoryRouter>);

    expect(screen.getByText(/仅模拟交易/)).toBeInTheDocument();
    fireEvent.change(await screen.findByLabelText('待提交提案'), { target: { value: 'proposal-1' } });
    const send = screen.getByRole('button', { name: '提交模拟委托' });
    const confirm = screen.getByRole('checkbox', { name: '确认模拟交易' });
    expect(send).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '预览风控' }));
    expect(await screen.findByText('缺少可用报价')).toBeInTheDocument();
    expect(confirm).toBeDisabled();
    expect(send).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '预览风控' }));
    expect(await screen.findByText(/风控预览通过/)).toBeInTheDocument();
    expect(send).toBeDisabled();
    fireEvent.click(confirm);
    expect(send).toBeEnabled();
    fireEvent.click(send);
    await waitFor(() => expect(submit).toHaveBeenCalledWith('proposal-1'));
    expect(await screen.findByText('已提交模拟委托。')).toBeInTheDocument();
  });

  it('formats proposal and fill prices consistently', async () => {
    orders.mockResolvedValue([{
      orderId: 'order-1',
      proposalId: 'proposal-1',
      status: 'filled',
      submittedAt: '2026-08-13T10:00:00Z',
      expiresAt: '2026-08-13T11:00:00Z',
    }]);
    fills.mockResolvedValue([{
      fillId: 'fill-1',
      orderId: 'order-1',
      price: 9.5,
      quantity: 100,
      fees: 0,
      taxes: 0,
    }]);
    render(<MemoryRouter><UiLanguageProvider><PaperTradingPage /></UiLanguageProvider></MemoryRouter>);

    expect(await screen.findByRole('option', { name: '600519 · 100 @ 9.50' })).toBeInTheDocument();
    expect(await screen.findByText('100 @ 9.50')).toBeInTheDocument();
  });
});
