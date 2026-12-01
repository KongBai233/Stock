import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import apiClient from '../../api/index';
import AlertsPage from '../AlertsPage';

const defaultAdapter = apiClient.defaults.adapter;

const makeRule = () => ({
  id: 1,
  name: '茅台价格突破',
  target_scope: 'single_symbol',
  target: '600519',
  alert_type: 'price_cross',
  parameters: { direction: 'above', price: 1800 },
  severity: 'warning',
  enabled: true,
  source: 'api',
  created_at: '2026-11-16T01:00:00',
  updated_at: '2026-11-16T01:30:00',
});

const makeStateRow = (id: number, recoveryCount = 1) => ({
  id,
  rule_id: 1,
  target: `6000${String(id).padStart(2, '0')}`,
  current_state: 'normal',
  severity: 'warning',
  fingerprint: null,
  state_version: 1,
  enter_count: 1,
  last_seen_count: 1,
  recovery_count: recoveryCount,
  entered_at: null,
  last_seen_at: null,
  updated_at: '2026-11-16T02:00:00',
});

const makeStatus = (enabled: boolean, active = 3, deadLetter = 1) => ({
  enabled,
  cursors: [],
  run_counts: { succeeded: 2 },
  alert_states: { total: 45, active, normal: Math.max(0, 45 - active) },
  outbox: { pending: 0, processing: 0, retry: 1, sent: 4, dead_letter: deadLetter, total: 5 + deadLetter },
});

let statusConfig: { mode: 'ok'; enabled: boolean } | { mode: 'fail' } = { mode: 'ok', enabled: true };
let statesMode: 'page20' | 'single2' | 'empty' | 'fail' = 'page20';
let outboxItems: Array<Record<string, unknown>> = [];
const calls: string[] = [];
let retryResponse: ((outboxId: number) => Promise<void>) | null = null;

beforeEach(() => {
  statusConfig = { mode: 'ok', enabled: true };
  statesMode = 'page20';
  outboxItems = [
    {
      id: 31,
      event_key: 'event-31',
      trigger_id: 10,
      channel: 'wecom',
      payload: {},
      status: 'dead_letter',
      attempt_count: 5,
      next_attempt_at: null,
      last_error: 'webhook timeout',
    },
  ];
  calls.length = 0;
  retryResponse = null;

  apiClient.defaults.adapter = async (config) => {
    const method = String(config.method ?? 'get').toUpperCase();
    const url = String(config.url ?? '');
    calls.push(`${method} ${url}`);
    const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });

    if (method === 'GET' && url === '/api/v1/alerts/rules') {
      return ok({ items: [makeRule()], total: 1, page: 1, page_size: 20 });
    }
    if (method === 'GET' && url === '/api/v1/alerts/triggers') {
      return ok({ items: [], total: 0, page: 1, page_size: 20 });
    }
    if (method === 'GET' && url === '/api/v1/alerts/notifications') {
      return ok({ items: [], total: 0, page: 1, page_size: 20 });
    }
    if (method === 'GET' && url === '/api/v1/portfolio/accounts') {
      return ok({ accounts: [] });
    }
    if (method === 'GET' && url === '/api/v1/monitoring/status') {
      if (statusConfig.mode === 'fail') throw new Error('status unavailable');
      return ok(makeStatus(statusConfig.enabled));
    }
    if (method === 'GET' && url === '/api/v1/alerts/states') {
      if (statesMode === 'fail') throw new Error('simulated states failure');
      if (statesMode === 'empty') return ok({ items: [], total: 0, page: 1, page_size: 20 });
      if (statesMode === 'single2') {
        return ok({ items: [makeStateRow(1, 2)], total: 1, page: 1, page_size: 20 });
      }
      return ok({
        items: Array.from({ length: 20 }, (_, i) => makeStateRow(i + 1, 1)),
        total: 45,
        page: 1,
        page_size: 20,
      });
    }
    if (method === 'GET' && url === '/api/v1/alerts/outbox') {
      return ok({ items: outboxItems, total: outboxItems.length, page: 1, page_size: 20 });
    }
    const retryMatch = method === 'POST' ? url.match(/^\/api\/v1\/alerts\/outbox\/(\d+)\/retry$/) : null;
    if (retryMatch) {
      const outboxId = Number(retryMatch[1]);
      await retryResponse?.(outboxId);
      let updatedItem: Record<string, unknown> | undefined;
      outboxItems = outboxItems.map((item) => {
        if (item.id === outboxId) {
          updatedItem = { ...item, status: 'pending', attempt_count: 0, last_error: null };
          return updatedItem;
        }
        return item;
      });
      return ok(updatedItem ?? { id: outboxId, status: 'pending', attempt_count: 0, last_error: null });
    }
    throw new Error(`unexpected request: ${method} ${url}`);
  };
});

afterEach(() => {
  apiClient.defaults.adapter = defaultAdapter;
});

const cardValue = (label: string) => screen.getByText(label, { selector: 'p.text-xs' }).nextElementSibling?.textContent;

describe('AlertsPage real-client contract', () => {
  it('keeps keyboard focus on a retry result after the retried notification button disappears', async () => {
    render(<AlertsPage />);
    const retryButton = await screen.findByRole('button', { name: '重试通知' });
    retryButton.focus();
    fireEvent.click(retryButton);

    await waitFor(() => expect(screen.queryByRole('button', { name: '重试通知' })).not.toBeInTheDocument());
    const result = screen.getByRole('status', { name: '通知重试结果' });
    expect(result).toHaveTextContent('通知 #31 已重新加入投递队列');
    expect(result).toHaveFocus();
  });

  it('restores focus to the retry button after a failed retry without removing the dead letter', async () => {
    retryResponse = async () => { throw new Error('synthetic retry failure'); };
    render(<AlertsPage />);
    const retryButton = await screen.findByRole('button', { name: '重试通知' });
    retryButton.focus();
    fireEvent.click(retryButton);

    await waitFor(() => expect(retryButton).toBeEnabled());
    expect(screen.getByRole('status', { name: '通知重试结果' })).toHaveTextContent('通知 #31 重试失败');
    expect(retryButton).toHaveFocus();
    expect(screen.getByText('死信通知：wecom #31')).toBeInTheDocument();
  });

  it('does not steal focus when the user moves elsewhere while a retry is pending', async () => {
    let release!: () => void;
    retryResponse = () => new Promise<void>((resolve) => { release = resolve; });
    render(<AlertsPage />);
    const retryButton = await screen.findByRole('button', { name: '重试通知' });
    retryButton.focus();
    fireEvent.click(retryButton);
    await waitFor(() => expect(retryButton).toBeDisabled());

    const ruleName = screen.getByRole('textbox', { name: /规则名称|Rule name/ });
    ruleName.focus();
    await act(async () => { release(); });
    await waitFor(() => expect(screen.queryByRole('button', { name: '重试通知' })).not.toBeInTheDocument());
    expect(screen.getByRole('status', { name: '通知重试结果' })).toHaveTextContent('通知 #31 已重新加入投递队列');
    expect(ruleName).toHaveFocus();
  });

  it('L3 & L2a: labels monitoring as config flag and scopes recovery count to current 20-row page', async () => {
    render(<AlertsPage />);

    expect(await screen.findByText('已启用（配置）')).toBeInTheDocument();
    expect(cardValue('监控')).toBe('已启用（配置）');
    expect(screen.queryByText('运行中')).not.toBeInTheDocument();
    expect(cardValue('活跃告警')).toBe('3');
    expect(cardValue('本页恢复次数（最多 20 条）')).toBe('20');
    expect(screen.getByText(/共 45 条状态，仅统计当前第 1 页（20 条）/)).toBeInTheDocument();
    expect(cardValue('死信')).toBe('1');
    expect(screen.getByText('死信通知：wecom #31')).toBeInTheDocument();
  });

  it('L3 disabled: labels monitoring as 未启用（配置） when config flag is false', async () => {
    statusConfig = { mode: 'ok', enabled: false };
    render(<AlertsPage />);

    expect(await screen.findByText('未启用（配置）')).toBeInTheDocument();
    expect(screen.queryByText('运行中')).not.toBeInTheDocument();
  });

  it('L2b: shows -- and failure message instead of 0 and empty-state copy when initial states request fails', async () => {
    statesMode = 'fail';
    render(<AlertsPage />);

    expect(await screen.findByText('告警状态加载失败')).toBeInTheDocument();
    expect(cardValue('活跃告警')).toBe('3');
    expect(cardValue('本页恢复次数（最多 20 条）')).toBe('--');
    expect(screen.queryByText('暂无持久化告警状态')).not.toBeInTheDocument();
    expect(screen.getByText('simulated states failure')).toBeInTheDocument();
  });

  it('L2c: clears stale states and shows -- when states refresh fails after an earlier success', async () => {
    statesMode = 'single2';
    render(<AlertsPage />);

    expect(await screen.findByText('600001')).toBeInTheDocument();
    expect(cardValue('本页恢复次数（最多 20 条）')).toBe('2');

    statesMode = 'fail';
    fireEvent.click(screen.getByRole('button', { name: '重试通知' }));

    await waitFor(() => expect(calls).toContain('POST /api/v1/alerts/outbox/31/retry'));
    expect(await screen.findByText('告警状态加载失败')).toBeInTheDocument();
    expect(cardValue('本页恢复次数（最多 20 条）')).toBe('--');
    expect(screen.queryByText('600001')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无持久化告警状态')).not.toBeInTheDocument();
  });

  it('L2d: shows 0 and empty-state message only when states request succeeds with zero items', async () => {
    statesMode = 'empty';
    render(<AlertsPage />);

    expect(await screen.findByText('暂无持久化告警状态')).toBeInTheDocument();
    expect(cardValue('本页恢复次数（最多 20 条）')).toBe('0');
    expect(screen.queryByText('告警状态加载失败')).not.toBeInTheDocument();
  });

  it('F01: gives persistent alert states and outbox tables distinct accessible names while preserving headers, statuses, and retry behavior', async () => {
    render(<AlertsPage />);

    const statesTable = await screen.findByRole('table', { name: '持久化告警状态' });
    const outboxTable = screen.getByRole('table', { name: '通知投递队列' });
    expect(statesTable).not.toBe(outboxTable);

    const statesScope = within(statesTable);
    for (const header of ['标的', '状态', '严重度', '触发/更新/恢复', '更新时间']) {
      expect(statesScope.getByRole('columnheader', { name: header })).toBeInTheDocument();
    }
    expect(statesScope.getAllByText('正常').length).toBeGreaterThan(0);

    const outboxScope = within(outboxTable);
    for (const header of ['渠道', '投递状态', '尝试次数', '下次重试', '最近错误', '操作']) {
      expect(outboxScope.getByRole('columnheader', { name: header })).toBeInTheDocument();
    }
    expect(outboxScope.getByText('wecom #31')).toBeInTheDocument();
    expect(outboxScope.getByText('死信')).toBeInTheDocument();
    expect(outboxScope.getByText('webhook timeout')).toBeInTheDocument();

    fireEvent.click(outboxScope.getByRole('button', { name: '重试通知' }));
    await waitFor(() => expect(calls).toContain('POST /api/v1/alerts/outbox/31/retry'));
    expect(await outboxScope.findByText('待发送')).toBeInTheDocument();
    expect(screen.queryByText('死信通知：wecom #31')).not.toBeInTheDocument();
  });

  it('serializes retries across multiple dead-letter rows while preserving per-row retry focus and state', async () => {
    outboxItems = [
      ...outboxItems,
      {
        id: 32,
        event_key: 'event-32',
        trigger_id: 11,
        channel: 'email',
        payload: {},
        status: 'dead_letter',
        attempt_count: 4,
        next_attempt_at: null,
        last_error: 'smtp timeout',
      },
    ];
    let reject31!: (reason?: unknown) => void;
    retryResponse = (id) => (
      id === 31
        ? new Promise<void>((_resolve, reject) => { reject31 = reject; })
        : Promise.resolve()
    );

    render(<AlertsPage />);
    const outboxScope = within(await screen.findByRole('table', { name: '通知投递队列' }));
    const retryButtons = await outboxScope.findAllByRole('button', { name: '重试通知' });
    expect(retryButtons).toHaveLength(2);
    const [retryBtn31, retryBtn32] = retryButtons;

    retryBtn31.focus();
    fireEvent.click(retryBtn31);
    await waitFor(() => expect(calls).toContain('POST /api/v1/alerts/outbox/31/retry'));
    expect(retryBtn31).toBeDisabled();
    expect(retryBtn32).toBeDisabled();

    fireEvent.click(retryBtn32);
    expect(calls.filter((entry) => entry.includes('/retry'))).toEqual(['POST /api/v1/alerts/outbox/31/retry']);

    await act(async () => {
      reject31(new Error('retry 31 failed'));
    });
    await waitFor(() => expect(retryBtn31).toBeEnabled());
    expect(retryBtn32).toBeEnabled();
    expect(calls.filter((entry) => entry.includes('/retry'))).toEqual(['POST /api/v1/alerts/outbox/31/retry']);
    expect(screen.getByRole('status', { name: '通知重试结果' })).toHaveTextContent('通知 #31 重试失败');
    expect(retryBtn31).toHaveFocus();

    retryBtn32.focus();
    fireEvent.click(retryBtn32);
    await waitFor(() => expect(calls).toContain('POST /api/v1/alerts/outbox/32/retry'));
    expect(await outboxScope.findByText('待发送')).toBeInTheDocument();
    expect(outboxScope.getAllByRole('button', { name: '重试通知' })).toHaveLength(1);
    expect(screen.getByText('死信通知：wecom #31')).toBeInTheDocument();
    const result = screen.getByRole('status', { name: '通知重试结果' });
    expect(result).toHaveTextContent('通知 #32 已重新加入投递队列');
    expect(result).toHaveFocus();
  });

  it('ignores synchronous re-entrant clicks before disabled re-render and keeps result focus semantics on resolve', async () => {
    outboxItems = [
      ...outboxItems,
      {
        id: 32,
        event_key: 'event-32',
        trigger_id: 11,
        channel: 'email',
        payload: {},
        status: 'dead_letter',
        attempt_count: 4,
        next_attempt_at: null,
        last_error: 'smtp timeout',
      },
    ];
    let resolve31!: () => void;
    retryResponse = (id) => (
      id === 31
        ? new Promise<void>((resolve) => { resolve31 = resolve; })
        : Promise.resolve()
    );

    render(<AlertsPage />);
    const outboxScope = within(await screen.findByRole('table', { name: '通知投递队列' }));
    const [retryBtn31, retryBtn32] = await outboxScope.findAllByRole('button', { name: '重试通知' });

    retryBtn31.focus();
    fireEvent.click(retryBtn31);
    fireEvent.click(retryBtn31);
    fireEvent.click(retryBtn32);
    expect(calls.filter((entry) => entry.includes('/retry'))).toEqual(['POST /api/v1/alerts/outbox/31/retry']);

    await waitFor(() => expect(retryBtn31).toBeDisabled());
    expect(retryBtn32).toBeDisabled();

    await act(async () => {
      resolve31();
    });
    await waitFor(() => expect(outboxScope.getAllByRole('button', { name: '重试通知' })).toHaveLength(1));
    expect(outboxScope.getByText('待发送')).toBeInTheDocument();
    expect(screen.getByText('死信通知：email #32')).toBeInTheDocument();
    const result = screen.getByRole('status', { name: '通知重试结果' });
    expect(result).toHaveTextContent('通知 #31 已重新加入投递队列');
    expect(result).toHaveFocus();
  });
});
