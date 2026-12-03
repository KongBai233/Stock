import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { analysisApi } from '../../api/analysis';
import { portfolioApi } from '../../api/portfolio';
import { stocksApi } from '../../api/stocks';
import { screeningApi } from '../../api/screening';
import { systemConfigApi } from '../../api/systemConfig';
import TodayOverviewPage from '../TodayOverviewPage';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';

vi.mock('../../api/analysis', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/analysis')>();
  return {
    ...actual,
    analysisApi: {
      analyzeAsync: vi.fn().mockResolvedValue({
        accepted: [{ taskId: 't1', stockCode: '600519', status: 'pending' }],
        duplicates: [],
        message: 'ok',
      }),
    },
  };
});

vi.mock('../../api/systemConfig', () => ({
  systemConfigApi: {
    addToWatchlist: vi.fn().mockResolvedValue(['600519', 'HK00700', '512480']),
  },
}));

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
  expect(screeningApi.getHotspots).not.toHaveBeenCalledWith(expect.objectContaining({ refresh: true }));
});

it('refreshes hotspots only when user clicks the manual refresh button', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  const refreshButton = await screen.findByRole('button', { name: '刷新热点' });
  expect(screeningApi.getHotspots).not.toHaveBeenCalledWith(expect.objectContaining({ refresh: true }));

  fireEvent.click(refreshButton);
  await screen.findByRole('link', { name: 'AI算力/液冷' });
  expect(screeningApi.getHotspots).toHaveBeenCalledWith({ top: 5, refresh: true });
});

it('filters watchlist by search query and toggles sorting', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  await screen.findByText('1,200.00');

  const searchInput = screen.getByLabelText('筛选自选标的');
  fireEvent.change(searchInput, { target: { value: 'HK00700' } });
  expect(screen.getByRole('link', { name: 'HK00700' })).toBeInTheDocument();
  expect(screen.queryByRole('link', { name: '600519' })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '清空搜索' }));
  expect(screen.getByRole('link', { name: '600519' })).toBeInTheDocument();
});

beforeEach(() => {
  vi.clearAllMocks();
});

it('uses quotesBatch when available and falls back to per-symbol quote on failure', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  const batchMock = vi.fn().mockResolvedValue({
    quotes: {
      '600519': { stockName: '贵州茅台', price: 1500, changePercent: 2.34, providerTimestamp: '2026-12-03T07:00:00+08:00', isStale: false },
    },
    errors: { HK00700: 'unavailable' },
  });
  (stocksApi as unknown as { quotesBatch?: typeof batchMock }).quotesBatch = batchMock;

  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  expect(await screen.findByText('贵州茅台')).toBeInTheDocument();
  expect(batchMock).toHaveBeenCalledWith(['600519', 'HK00700'], expect.objectContaining({ signal: expect.any(AbortSignal) }));
  expect(stocksApi.quote).not.toHaveBeenCalled();

  delete (stocksApi as unknown as { quotesBatch?: typeof batchMock }).quotesBatch;
});

it('adds a stock to watchlist from the inline quick-add form and submits group batch analysis', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  await screen.findByRole('button', { name: '添加自选' });

  // Quick add
  fireEvent.click(screen.getByRole('button', { name: '添加自选' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '512480' } });
  fireEvent.change(screen.getByLabelText('分组名称（可选）'), { target: { value: 'ETF' } });
  fireEvent.change(screen.getByLabelText('备注（可选）'), { target: { value: '半导体' } });
  fireEvent.click(screen.getByRole('button', { name: '确认添加' }));

  expect(await screen.findByText('已将 512480 加入自选。')).toBeInTheDocument();
  expect(systemConfigApi.addToWatchlist).toHaveBeenCalledWith('512480');
  expect(stocksApi.saveWatchlistDetails).toHaveBeenCalledWith({
    stockCode: '512480',
    groupName: 'ETF',
    note: '半导体',
  });

  // Group batch analysis with confirmation
  fireEvent.click(screen.getByRole('button', { name: /分析当前组/ }));
  expect(screen.getByRole('region', { name: '确认批量分析' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '确认提交' }));

  await waitFor(() => {
    expect(analysisApi.analyzeAsync).toHaveBeenCalledWith({ stockCodes: ['600519', 'HK00700'] });
  });
  expect(await screen.findByText(/已提交 1 只分析任务/)).toBeInTheDocument();
  expect(screen.getByRole('link', { name: '前往首页查看进度' })).toHaveAttribute('href', '/');
});

it('displays real and paper holding badges and filters by holdings only', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  vi.mocked(portfolioApi.getSnapshot).mockResolvedValueOnce({
    asOf: '2026-12-03',
    costMethod: 'fifo',
    currency: 'CNY',
    accountCount: 1,
    totalCash: 2000,
    totalMarketValue: 10345,
    totalEquity: 12345,
    realizedPnl: 0,
    unrealizedPnl: 500,
    feeTotal: 0,
    taxTotal: 0,
    fxStale: false,
    accounts: [
      {
        accountId: 7, accountName: '实盘账户', broker: 'manual', market: 'cn', baseCurrency: 'CNY',
        asOf: '2026-12-03', costMethod: 'fifo', totalCash: 2000, totalMarketValue: 10345, totalEquity: 12345, realizedPnl: 0, unrealizedPnl: 500, feeTotal: 0, taxTotal: 0, fxStale: false,
        positions: [{
          market: 'cn', symbol: '600519', currency: 'CNY', quantity: 100, avgCost: 1150, totalCost: 115000,
          lastPrice: 1200, marketValueBase: 120000, unrealizedPnlBase: 5000, unrealizedPnlPct: 4.2, valuationCurrency: 'CNY',
        }],
      },
    ],
  }).mockResolvedValueOnce({
    asOf: '2026-12-03',
    costMethod: 'fifo',
    currency: 'CNY',
    accountCount: 2,
    totalCash: 2000,
    totalMarketValue: 10345,
    totalEquity: 12345,
    realizedPnl: 0,
    unrealizedPnl: 500,
    feeTotal: 0,
    taxTotal: 0,
    fxStale: false,
    accounts: [
      {
        accountId: 7, accountName: '实盘账户', broker: 'manual', market: 'cn', baseCurrency: 'CNY',
        asOf: '2026-12-03', costMethod: 'fifo', totalCash: 2000, totalMarketValue: 10345, totalEquity: 12345, realizedPnl: 0, unrealizedPnl: 500, feeTotal: 0, taxTotal: 0, fxStale: false,
        positions: [{
          market: 'cn', symbol: '600519', currency: 'CNY', quantity: 100, avgCost: 1150, totalCost: 115000,
          lastPrice: 1200, marketValueBase: 120000, unrealizedPnlBase: 5000, unrealizedPnlPct: 4.2, valuationCurrency: 'CNY',
        }],
      },
      {
        accountId: 8, accountName: '模拟账户', broker: 'paper', market: 'hk', baseCurrency: 'HKD',
        asOf: '2026-12-03', costMethod: 'fifo', totalCash: 10000, totalMarketValue: 5000, totalEquity: 15000, realizedPnl: 0, unrealizedPnl: -100, feeTotal: 0, taxTotal: 0, fxStale: false,
        positions: [{
          market: 'hk', symbol: '00700', currency: 'HKD', quantity: 200, avgCost: 400, totalCost: 80000,
          lastPrice: 394, marketValueBase: 78800, unrealizedPnlBase: -1200, unrealizedPnlPct: -1.5, valuationCurrency: 'HKD',
        }],
      },
    ],
  });

  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  expect(await screen.findByText('持仓')).toBeInTheDocument();
  expect(screen.getByText('+4.20%')).toBeInTheDocument();
  expect(screen.getByText('模拟仓')).toBeInTheDocument();
  expect(screen.getByText('-1.50%')).toBeInTheDocument();

  const holdingsToggle = screen.getByRole('button', { name: /仅看持仓/ });
  fireEvent.click(holdingsToggle);
  expect(holdingsToggle).toHaveAttribute('aria-pressed', 'true');
});

it('polls quotes during trading hours when auto-refresh is enabled and pauses after hours', async () => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  localStorage.removeItem('dsa.today.autoRefreshSeconds');
  localStorage.removeItem('dsa.today.hotspotAutoSample');
  const { monitoringApi } = await import('../../api/monitoring');

  // 1. Intraday -> auto-refresh active
  render(<MemoryRouter><UiLanguageProvider><TodayOverviewPage /></UiLanguageProvider></MemoryRouter>);
  const autoSelect = await screen.findByLabelText('自动刷新');
  fireEvent.change(autoSelect, { target: { value: '30' } });
  expect(screen.getByText(/盘中每 30 秒自动刷新/)).toBeInTheDocument();

  // 2. Postmarket -> paused after hours & hotspot auto-sample paused
  vi.mocked(monitoringApi.getStatus).mockResolvedValueOnce({
    enabled: true,
    marketSessions: [{ market: 'cn', phase: 'postmarket', warnings: [] }, { market: 'hk', phase: 'non_trading', warnings: [] }],
    cursors: [],
    runCounts: {},
    alertStates: { total: 0, active: 0, normal: 0 },
    outbox: { total: 0, pending: 0, processing: 0, retry: 0, sent: 0, deadLetter: 0 },
  });
  fireEvent.click(screen.getByRole('button', { name: '刷新' }));
  expect(await screen.findByText('盘后已暂停')).toBeInTheDocument();

  const sampleCheckbox = screen.getByLabelText('盘中自动采样');
  fireEvent.click(sampleCheckbox);
  expect(screen.getByText('盘后暂停采样')).toBeInTheDocument();
  expect(screeningApi.getHotspots).not.toHaveBeenCalledWith(expect.objectContaining({ refresh: true }));
});
