import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { portfolioApi } from '../../api/portfolio';
import { stocksApi } from '../../api/stocks';
import { screeningApi } from '../../api/screening';
import TodayOverviewPage from '../TodayOverviewPage';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';

vi.mock('../../api/screening', () => ({
  screeningApi: {
    getStatus: vi.fn().mockResolvedValue({ enabled: true, available: true }),
    getHotspots: vi.fn().mockResolvedValue({
      provider: 'akshare', enabled: true, hotspotCount: 2, marketSessionDate: '2026-12-01',
      hotspots: [
        { topic: 'AI算力/液冷', heatScore: 80, tradeDate: '2026-12-01', observedAt: '2026-12-01T02:30:00Z',
          heatChange: { delta: 6, previousHeatScore: 74, previousObservedAt: '2026-12-01T01:40:00Z' } },
        { topic: '机器人', heatScore: 72, retainedFromCache: true, cachedAt: '2026-11-30T03:00:00Z' },
      ],
    }),
  },
}));

vi.mock('../../api/stocks', () => ({
  stocksApi: {
    watchlistDetails: vi.fn().mockResolvedValue([
      { stockCode: '600519', groupName: null, note: '' },
      { stockCode: 'HK00700', groupName: '科技', note: '' },
    ]),
    quote: vi.fn().mockImplementation((code: string) => code === 'HK00700'
      ? Promise.reject(new Error('Provider unavailable'))
      : Promise.resolve({ price: 1200, changePercent: 1.25, providerTimestamp: '2026-11-30T07:00:00Z', isStale: true })),
    saveWatchlistDetails: vi.fn().mockImplementation((row) => Promise.resolve(row)),
  },
}));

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

it('displays quote failures independently and saves and filters watchlist annotations', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  expect(await screen.findByText('已过期')).toBeInTheDocument();
  expect(screen.getByText('行情不可用')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'HK00700' })).toHaveAttribute('href', '/securities/hk/00700');
  const firstRow = screen.getByRole('row', { name: /600519/ });
  expect(within(firstRow).getByText('默认')).toBeInTheDocument();
  expect(within(firstRow).getByText('+1.25%')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '编辑 600519' }));
  fireEvent.change(screen.getByLabelText('分组名称'), { target: { value: '消费' } });
  fireEvent.change(screen.getByLabelText('备注'), { target: { value: '留意财报' } });
  fireEvent.click(screen.getByRole('button', { name: '保存' }));
  expect(await screen.findByText('留意财报')).toBeInTheDocument();
  expect(stocksApi.saveWatchlistDetails).toHaveBeenCalledWith({ stockCode: '600519', groupName: '消费', note: '留意财报' });

  fireEvent.change(screen.getByLabelText('自选分组'), { target: { value: '1' } });
  expect(screen.queryByRole('link', { name: 'HK00700' })).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: '600519' })).toBeInTheDocument();
});

it('opens cached topics from the overview with truthful timestamps and heat labels', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  const topic = await screen.findByRole('link', { name: 'AI算力/液冷' });
  expect(topic).toHaveAttribute('href', '/screening?topic=AI%E7%AE%97%E5%8A%9B%2F%E6%B6%B2%E5%86%B7#screening-hotspots');
  expect(screen.getByText(/同日热度 \+6 分/)).toBeInTheDocument();
  expect(screen.getByText('对比 09:40')).toHaveAttribute('datetime', '2026-12-01T01:40:00.000Z');
  const older = screen.getByRole('link', { name: '机器人' }).closest('li');
  expect(older?.querySelector('time')).toHaveAttribute('datetime', '2026-11-30T03:00:00.000Z');
  expect(screen.getByText('旧缓存')).toBeInTheDocument();
  expect(screen.getByText('可比数据不足')).toBeInTheDocument();
  expect(screeningApi.getHotspots).toHaveBeenCalledWith({ top: 5 }, expect.any(AbortSignal));
});
