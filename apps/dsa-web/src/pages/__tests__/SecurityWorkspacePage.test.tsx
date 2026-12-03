import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { alertsApi } from '../../api/alerts';
import { consensusApi } from '../../api/consensus';
import { stocksApi } from '../../api/stocks';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import SecurityWorkspacePage from '../SecurityWorkspacePage';

const hash = 'a'.repeat(64);
vi.mock('../../api/consensus', () => ({
  consensusApi: {
    listRuns: vi.fn().mockResolvedValue({ items: [{
      id: 4, subjectMarket: 'hk', subjectSymbol: '00700', status: 'complete', startedAt: '2026-11-23T08:00:00Z',
    }] }),
    getRun: vi.fn().mockImplementation(() => Promise.resolve({
      id: 4, subjectMarket: 'hk', subjectSymbol: '00700', status: 'complete', analysisMode: 'close_deep',
      evidencePackHash: 'a'.repeat(64), estimatedCostCny: '0',
      evidence: { evidencePackHash: 'a'.repeat(64), asOf: '2026-11-23T08:00:00Z', qualityStatus: 'available', limitations: [], warnings: [], staleFields: [], fallbackFields: [], conflicts: [] },
      opinions: [],
    })),
  },
}));
vi.mock('../../api/portfolio', () => ({
  portfolioApi: {
    getSnapshot: vi.fn().mockResolvedValue({ accounts: [{ accountId: 1, accountName: '测试账户', positions: [
      { market: 'hk', symbol: '00700', quantity: 5, lastPrice: 100, priceAvailable: true, priceDate: '2026-11-23', priceSource: 'history_close' },
      { market: 'cn', symbol: '00700', quantity: 99 },
    ] }] }),
    getRisk: vi.fn().mockResolvedValue({ stopLoss: { items: [] } }),
  },
}));
vi.mock('../../api/stocks', () => ({
  stocksApi: { dailyHistory: vi.fn().mockResolvedValue({ stockCode: 'hk00700', data: [], metadata: { quality: 'unavailable' } }) },
}));
vi.mock('../../api/history', () => ({ historyApi: { getList: vi.fn().mockResolvedValue({ items: [] }) } }));
vi.mock('../../api/alerts', () => ({
  alertsApi: {
    listTriggers: vi.fn().mockResolvedValue({ items: [{ id: 1, reason: '触及预警线', target: 'hk00700' }] }),
    listRules: vi.fn().mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 }),
    createRule: vi.fn().mockResolvedValue({
      id: 10, name: 'hk00700', targetScope: 'single_symbol', target: 'hk00700',
      alertType: 'price_cross', parameters: { direction: 'above', price: 380 }, severity: 'warning', enabled: true, source: 'manual',
    }),
  },
}));

function open(path: string) {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  return render(<MemoryRouter initialEntries={[path]}><UiLanguageProvider><Routes>
    <Route path="/securities/:market/:symbol" element={<SecurityWorkspacePage />} />
  </Routes></UiLanguageProvider></MemoryRouter>);
}

it('scopes the holdings, alerts, and consensus to the market and symbol and prefills a paper proposal', async () => {
  open('/securities/hk/00700');
  expect(await screen.findByText(/测试账户 · 5/)).toBeInTheDocument();
  expect(screen.queryByText(/测试账户 · 99/)).not.toBeInTheDocument();
  expect(await screen.findByText('触及预警线')).toBeInTheDocument();
  expect(consensusApi.listRuns).toHaveBeenCalledWith({ page: 1, pageSize: 20, subjectMarket: 'hk', subjectSymbol: '00700' });
  expect(stocksApi.dailyHistory).toHaveBeenCalledWith('hk00700', 240);
  expect(alertsApi.listTriggers).toHaveBeenCalledWith({ target: 'hk00700', pageSize: 5 });
  const link = await screen.findByRole('link', { name: '填写模拟提案' });
  expect(link).toHaveAttribute('href', '/paper-trading?market=hk&symbol=00700&run=4&evidence=' + hash);
  expect(screen.getByText('暂无可绘制的日线。')).toBeInTheDocument();
});

it('rejects unsupported path parameters', () => {
  open('/securities/us/AAPL');
  expect(screen.getByText('该标的工作台仅支持 A 股和港股。')).toBeInTheDocument();
});

it('links to chat, home, and paper trading with security context and creates an alert rule', async () => {
  open('/securities/hk/00700');
  expect(await screen.findByRole('link', { name: '去 AI 问股' })).toHaveAttribute('href', '/chat?stock=hk00700&name=');
  expect(screen.getByRole('link', { name: '去首页分析' })).toHaveAttribute('href', '/');
  expect(screen.getByRole('link', { name: '模拟盘下单' })).toHaveAttribute('href', '/paper-trading?market=hk&symbol=00700');

  fireEvent.click(screen.getByRole('button', { name: '新建告警' }));
  fireEvent.change(screen.getByLabelText('目标价格'), { target: { value: '380' } });
  fireEvent.click(screen.getByRole('button', { name: '确认创建' }));

  expect(await screen.findByText('已为 hk00700 创建告警规则。')).toBeInTheDocument();
  expect(alertsApi.createRule).toHaveBeenCalledWith({
    targetScope: 'single_symbol',
    target: 'hk00700',
    alertType: 'price_cross',
    severity: 'warning',
    enabled: true,
    name: undefined,
    parameters: { direction: 'above', price: 380 },
  });
});

