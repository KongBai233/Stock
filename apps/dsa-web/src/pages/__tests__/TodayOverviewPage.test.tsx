import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { portfolioApi } from '../../api/portfolio';
import TodayOverviewPage from '../TodayOverviewPage';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';

vi.mock('../../api/monitoring', () => ({
  monitoringApi: { getStatus: vi.fn().mockResolvedValue({
    enabled: true, marketSessions: [{ market: 'cn', phase: 'intraday' }, { market: 'hk', phase: 'non_trading' }],
    cursors: [{ jobKey: 'cn/close', lastError: '源不可用' }], alertStates: { active: 2 },
  }) },
}));
vi.mock('../../api/portfolio', () => ({
  portfolioApi: {
    getSnapshot: vi.fn().mockResolvedValue({ currency: 'CNY', totalEquity: 12345, totalCash: 2000, accounts: [{ accountId: 7, accountName: '来源账户' }] }),
    listReconciliations: vi.fn().mockResolvedValue({ items: [] }),
    getRisk: vi.fn().mockResolvedValue({ concentration: { alert: true }, sectorConcentration: {}, drawdown: {}, stopLoss: {} }),
  },
}));
vi.mock('../../api/consensus', () => ({
  consensusApi: {
    listRuns: vi.fn().mockResolvedValue({ items: [{ id: 4, subjectMarket: 'cn', subjectSymbol: '600519' }] }),
    getRun: vi.fn().mockResolvedValue({ result: { strongestDissent: '需求转弱' } }),
  },
}));
vi.mock('../../api/paperTrading', () => ({
  paperTradingApi: { accounts: vi.fn().mockResolvedValue([]), safety: vi.fn().mockResolvedValue(null) },
}));

it('prioritizes data, risk, and dissent and links to the corresponding security', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  const list = await screen.findByRole('list', { name: '优先事项' });
  expect(within(list).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
    '数据异常 · cn/close · 源不可用', '持仓风险已触发', '最强反方 · 需求转弱',
  ]);
  expect(screen.getByText('CN · 盘中')).toBeInTheDocument();
  expect(screen.getByText('HK · 非交易日')).toBeInTheDocument();
  expect(screen.getByText('CNY 12,345')).toBeInTheDocument();
  expect(portfolioApi.getSnapshot).toHaveBeenCalledWith({ includePaper: false });
  expect(portfolioApi.getRisk).toHaveBeenCalledWith({ accountId: 7 });
  expect(screen.getByRole('link', { name: 'CN · 600519' })).toHaveAttribute('href', '/securities/cn/600519');
});

