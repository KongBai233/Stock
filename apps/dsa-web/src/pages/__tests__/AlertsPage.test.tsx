import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { monitoringApi } from '../../api/monitoring';
import AlertsPage from '../AlertsPage';

const {
  listRules,
  createRule,
  deleteRule,
  enableRule,
  disableRule,
  testRule,
  listTriggers,
  listNotifications,
  listStates,
  listOutbox,
  retryOutbox,
} = vi.hoisted(() => ({
  listRules: vi.fn(),
  createRule: vi.fn(),
  deleteRule: vi.fn(),
  enableRule: vi.fn(),
  disableRule: vi.fn(),
  testRule: vi.fn(),
  listTriggers: vi.fn(),
  listNotifications: vi.fn(),
  listStates: vi.fn(),
  listOutbox: vi.fn(),
  retryOutbox: vi.fn(),
}));

vi.mock('../../api/alerts', () => ({
  alertsApi: {
    listRules,
    createRule,
    deleteRule,
    enableRule,
    disableRule,
    testRule,
    listTriggers,
    listNotifications,
    listStates,
    listOutbox,
    retryOutbox,
  },
}));

vi.mock('../../api/monitoring', () => ({
  monitoringApi: {
    getStatus: vi.fn().mockResolvedValue({
      enabled: true,
      cursors: [],
      runCounts: { succeeded: 1 },
      alertStates: { total: 1, active: 1, normal: 0 },
      outbox: { total: 1, pending: 0, processing: 0, retry: 0, sent: 0, deadLetter: 1 },
    }),
  },
}));

vi.mock('../../api/portfolio', () => ({
  portfolioApi: {
    getAccounts: vi.fn().mockResolvedValue({ accounts: [] }),
  },
}));

const parsedError = {
  title: '加载失败',
  message: '告警 API 不可用',
  rawMessage: '告警 API 不可用',
  category: 'http_error' as const,
  status: 500,
};

const rule = {
  id: 1,
  name: '茅台价格突破',
  targetScope: 'single_symbol' as const,
  target: '600519',
  alertType: 'price_cross' as const,
  parameters: { direction: 'above' as const, price: 1800 },
  severity: 'warning' as const,
  enabled: true,
  source: 'api',
  createdAt: '2026-05-18T09:00:00',
  updatedAt: '2026-05-18T09:30:00',
};

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((promiseResolve) => {
    resolve = promiseResolve;
  });
  return { promise, resolve };
}

beforeEach(() => {
  vi.clearAllMocks();
  listRules.mockResolvedValue({ items: [rule], total: 1, page: 1, pageSize: 20 });
  listTriggers.mockResolvedValue({
    items: [
      {
        id: 10,
        ruleId: 1,
        target: '600519',
        observedValue: 1801,
        threshold: 1800,
        reason: '600519 price above 1800',
        dataSource: 'realtime_quote',
        dataTimestamp: '2026-05-18T09:30:00',
        triggeredAt: '2026-05-18T09:30:01',
        status: 'triggered',
      },
      {
        id: 11,
        ruleId: 1,
        target: '600519',
        reason: 'price returned below threshold',
        triggeredAt: '2026-05-18T09:40:01',
        status: 'recovered',
      },
    ],
    total: 1,
    page: 1,
    pageSize: 20,
  });
  listNotifications.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 });
  listStates.mockResolvedValue({
    items: [{
      id: 21,
      ruleId: 1,
      target: '600519',
      currentState: 'active',
      severity: 'warning',
      stateVersion: 3,
      enterCount: 1,
      lastSeenCount: 1,
      recoveryCount: 1,
      updatedAt: '2026-05-18T09:31:00',
    }],
    total: 1,
    page: 1,
    pageSize: 20,
  });
  listOutbox.mockResolvedValue({
    items: [{
      id: 31,
      eventKey: 'event-31',
      triggerId: 10,
      channel: 'wecom',
      payload: {},
      status: 'dead_letter',
      attemptCount: 5,
    }],
    total: 1,
    page: 1,
    pageSize: 20,
  });
  testRule.mockResolvedValue({
    ruleId: 1,
    status: 'triggered',
    triggered: true,
    observedValue: 1801,
    message: '600519 price above 1800',
  });
  createRule.mockResolvedValue(rule);
  disableRule.mockResolvedValue({ ...rule, enabled: false });
  enableRule.mockResolvedValue(rule);
  deleteRule.mockResolvedValue({ deleted: 1 });
  retryOutbox.mockResolvedValue({
    id: 31,
    eventKey: 'event-31',
    triggerId: 10,
    channel: 'wecom',
    payload: {},
    status: 'pending',
    attemptCount: 5,
  });
});

describe('AlertsPage', () => {
  it('loads rules, trigger history, and notification empty state', async () => {
    render(<AlertsPage />);

    expect(screen.getByText('管理事件告警、日线技术指标、自选股、持仓/账户联动和大盘红绿灯规则，执行一次性测试，并查看后台评估任务记录的触发历史。')).toBeInTheDocument();
    expect(await screen.findByText('茅台价格突破')).toBeInTheDocument();
    expect(await screen.findByText('600519 price above 1800')).toBeInTheDocument();
    expect(await screen.findByText('已恢复')).toBeInTheDocument();
    expect(await screen.findByText('暂无通知尝试记录')).toBeInTheDocument();
    expect(await screen.findByText('告警生命周期与投递健康')).toBeInTheDocument();
    expect(screen.getByText('死信通知：wecom #31')).toBeInTheDocument();
    expect(listRules).toHaveBeenCalledWith({
      enabled: undefined,
      alertType: undefined,
      page: 1,
      pageSize: 20,
    });
    expect(listTriggers).toHaveBeenCalledWith({ page: 1, pageSize: 20 });
    expect(listNotifications).toHaveBeenCalledWith({ page: 1, pageSize: 20 });
    expect(listStates).toHaveBeenCalledWith({ page: 1, pageSize: 20 });
    expect(listOutbox).toHaveBeenCalledWith({ page: 1, pageSize: 20 });
  });

  it('runs a dry-run test and renders only declared response fields', async () => {
    listTriggers.mockResolvedValueOnce({ items: [], total: 0, page: 1, pageSize: 20 });
    render(<AlertsPage />);

    fireEvent.click(await screen.findByRole('button', { name: '测试' }));

    await waitFor(() => expect(testRule).toHaveBeenCalledWith(1));
    expect(await screen.findByText('测试结果')).toBeInTheDocument();
    expect(screen.getByText(/600519 price above 1800/)).toBeInTheDocument();
    expect(screen.getByText(/观察值：1801/)).toBeInTheDocument();
    expect(screen.queryByText(/realtime_quote/)).not.toBeInTheDocument();
  });

  it('renders batch dry-run summary and target results', async () => {
    testRule.mockResolvedValueOnce({
      ruleId: 1,
      targetScope: 'watchlist',
      status: 'triggered',
      triggered: true,
      observedValue: 11,
      message: 'Evaluated 2 targets',
      evaluatedCount: 2,
      triggeredCount: 1,
      degradedCount: 1,
      skippedCount: 0,
      targetResults: [
        {
          target: '600519',
          displayTarget: '自选股 - 600519',
          status: 'triggered',
          recordStatus: 'triggered',
          triggered: true,
          observedValue: 11,
          message: 'triggered',
        },
        {
          target: '000001',
          displayTarget: '自选股 - 000001',
          status: 'not_triggered',
          recordStatus: 'degraded',
          triggered: false,
          observedValue: null,
          message: 'degraded',
        },
      ],
    });
    render(<AlertsPage />);

    fireEvent.click(await screen.findByRole('button', { name: '测试' }));

    expect(await screen.findByText(/评估 2 · 触发 1 · 降级 1 · 跳过 0/)).toBeInTheDocument();
    expect(screen.getByText('自选股 - 600519')).toBeInTheDocument();
    expect(screen.getByText(/not_triggered \/ degraded/)).toBeInTheDocument();
  });

  it('creates a rule through the page form and reloads rules', async () => {
    render(<AlertsPage />);

    await screen.findByText('茅台价格突破');
    fireEvent.change(screen.getByLabelText('标的代码'), { target: { value: 'aapl' } });
    fireEvent.change(screen.getByLabelText('价格阈值'), { target: { value: '200' } });
    fireEvent.click(screen.getByRole('button', { name: '创建规则' }));

    await waitFor(() => {
      expect(createRule).toHaveBeenCalledWith(expect.objectContaining({
        target: 'AAPL',
        alertType: 'price_cross',
        parameters: { direction: 'above', price: 200 },
      }));
    });
    expect(await screen.findByText(/已创建告警规则/)).toBeInTheDocument();
  });

  it('keeps create form values when create API fails', async () => {
    createRule.mockRejectedValueOnce({ parsedError });
    render(<AlertsPage />);

    await screen.findByText('茅台价格突破');
    fireEvent.change(screen.getByLabelText('标的代码'), { target: { value: 'aapl' } });
    fireEvent.change(screen.getByLabelText('价格阈值'), { target: { value: '200' } });
    fireEvent.click(screen.getByRole('button', { name: '创建规则' }));

    expect(await screen.findByText('加载失败')).toBeInTheDocument();
    expect(screen.getByLabelText('标的代码')).toHaveValue('aapl');
    expect(screen.getByLabelText('价格阈值')).toHaveValue(200);
  });

  it('clamps rules pagination when a mutation leaves the current page empty', async () => {
    const page2Rule = { ...rule, id: 2, name: '第二页规则', target: 'AAPL' };
    listRules
      .mockResolvedValueOnce({ items: [rule], total: 21, page: 1, pageSize: 20 })
      .mockResolvedValueOnce({ items: [page2Rule], total: 21, page: 2, pageSize: 20 })
      .mockResolvedValueOnce({ items: [], total: 20, page: 2, pageSize: 20 })
      .mockResolvedValue({ items: [rule], total: 20, page: 1, pageSize: 20 });

    render(<AlertsPage />);

    expect(await screen.findByText('茅台价格突破')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '2' }));
    expect(await screen.findByText('第二页规则')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('删除 第二页规则'));
    fireEvent.click(await screen.findByRole('button', { name: '删除' }));

    await waitFor(() => expect(deleteRule).toHaveBeenCalledWith(2));
    await waitFor(() => {
      expect(listRules).toHaveBeenCalledWith({
        enabled: undefined,
        alertType: undefined,
        page: 1,
        pageSize: 20,
      });
    });
    expect(await screen.findByText('茅台价格突破')).toBeInTheDocument();
  });

  it('keeps the latest rules response when filter requests resolve out of order', async () => {
    const initialRequest = createDeferred<{ items: Array<typeof rule>; total: number; page: number; pageSize: number }>();
    const filteredRequest = createDeferred<{ items: Array<typeof rule>; total: number; page: number; pageSize: number }>();
    const staleRule = { ...rule, id: 3, name: '旧筛选规则', enabled: true };
    const filteredRule = { ...rule, id: 4, name: '停用规则', enabled: false };
    listRules
      .mockReset()
      .mockReturnValueOnce(initialRequest.promise)
      .mockReturnValueOnce(filteredRequest.promise);

    render(<AlertsPage />);

    fireEvent.change(screen.getByLabelText('启停状态'), { target: { value: 'disabled' } });
    await waitFor(() => expect(listRules).toHaveBeenCalledTimes(2));

    filteredRequest.resolve({ items: [filteredRule], total: 1, page: 1, pageSize: 20 });
    expect(await screen.findByText('停用规则')).toBeInTheDocument();

    initialRequest.resolve({ items: [staleRule], total: 1, page: 1, pageSize: 20 });
    await waitFor(() => expect(screen.queryByText('旧筛选规则')).not.toBeInTheDocument());
    expect(screen.getByText('停用规则')).toBeInTheDocument();
  });

  it('renders API errors through ApiErrorAlert', async () => {
    listRules.mockRejectedValueOnce({ parsedError });

    render(<AlertsPage />);

    expect(await screen.findByText('加载失败')).toBeInTheDocument();
    expect(screen.getByText('告警 API 不可用')).toBeInTheDocument();
  });

  it('shows fallback -- instead of fabricating status/counts when monitoringStatus fails', async () => {
    vi.mocked(monitoringApi.getStatus).mockRejectedValueOnce({ parsedError });
    listStates.mockResolvedValueOnce({
      items: [{
        id: 22,
        ruleId: 1,
        target: '000001',
        currentState: 'degraded' as unknown as 'normal',
        severity: 'warning',
        stateVersion: 1,
        enterCount: 1,
        lastSeenCount: 1,
        recoveryCount: 0,
        updatedAt: '2026-05-18T09:31:00',
      }],
      total: 1,
      page: 1,
      pageSize: 20,
    });

    render(<AlertsPage />);

    expect(await screen.findByText('告警 API 不可用')).toBeInTheDocument();
    expect(screen.getByText('告警生命周期与投递健康')).toBeInTheDocument();
    expect(screen.queryByText('未启用')).not.toBeInTheDocument();
    expect(screen.queryByText('未启用（配置）')).not.toBeInTheDocument();
    expect(screen.queryByText('已启用（配置）')).not.toBeInTheDocument();
    expect(screen.queryByText('运行中')).not.toBeInTheDocument();
    expect(screen.getByText('degraded')).toBeInTheDocument();
  });

  it('renders outbox states and triggers dead-letter retry', async () => {
    listOutbox.mockResolvedValue({
      items: [
        {
          id: 31,
          eventKey: 'event-31',
          triggerId: 10,
          channel: 'wecom',
          payload: {},
          status: 'dead_letter',
          attemptCount: 5,
          lastError: 'webhook timeout',
        },
        {
          id: 32,
          eventKey: 'event-32',
          triggerId: 11,
          channel: 'email',
          payload: {},
          status: 'retry',
          attemptCount: 2,
          nextAttemptAt: '2026-05-18T09:35:00',
        },
      ],
      total: 2,
      page: 1,
      pageSize: 20,
    });

    render(<AlertsPage />);

    expect(await screen.findByText('死信通知：wecom #31')).toBeInTheDocument();
    expect(screen.getByRole('table', { name: '持久化告警状态' })).toBeInTheDocument();
    expect(screen.getByRole('table', { name: '通知投递队列' })).toBeInTheDocument();
    expect(screen.getByText(/webhook timeout/)).toBeInTheDocument();
    expect(screen.getByText('重试中')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '重试通知' }));

    await waitFor(() => expect(retryOutbox).toHaveBeenCalledWith(31));
    await waitFor(() => expect(listOutbox).toHaveBeenCalledTimes(2));
  });

  it('shows config-based monitoring label, partial-page recovery scope, and -- when listStates fails', async () => {
    listStates.mockResolvedValueOnce({
      items: [{
        id: 21,
        ruleId: 1,
        target: '600519',
        currentState: 'normal',
        severity: 'warning',
        stateVersion: 1,
        enterCount: 1,
        lastSeenCount: 1,
        recoveryCount: 4,
        updatedAt: '2026-05-18T09:31:00',
      }],
      total: 45,
      page: 1,
      pageSize: 20,
    });
    const { unmount } = render(<AlertsPage />);

    expect(await screen.findByText('已启用（配置）')).toBeInTheDocument();
    expect(screen.queryByText('运行中')).not.toBeInTheDocument();
    expect(screen.getByText('本页恢复次数（最多 20 条）').nextElementSibling?.textContent).toBe('4');
    expect(screen.getByText(/共 45 条状态，仅统计当前第 1 页（1 条）/)).toBeInTheDocument();
    unmount();

    listStates.mockRejectedValueOnce({ parsedError });
    render(<AlertsPage />);

    expect(await screen.findByText('告警状态加载失败')).toBeInTheDocument();
    expect(screen.getByText('本页恢复次数（最多 20 条）').nextElementSibling?.textContent).toBe('--');
    expect(screen.queryByText('暂无持久化告警状态')).not.toBeInTheDocument();
  });
});
