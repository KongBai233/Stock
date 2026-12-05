import type React from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { BellRing } from 'lucide-react';
import { alertsApi } from '../api/alerts';
import { monitoringApi } from '../api/monitoring';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import { AlertRuleForm } from '../components/alerts/AlertRuleForm';
import {
  AlertRuleList,
  type AlertRuleBusyState,
  type AlertRuleEnabledFilter,
  type AlertTypeFilter,
} from '../components/alerts/AlertRuleList';
import { AlertTriggerHistory } from '../components/alerts/AlertTriggerHistory';
import { ApiErrorAlert, AppPage, Card, EmptyState, InlineAlert, Loading, PageHeader } from '../components/common';
import type {
  AlertNotificationItem,
  AlertOutboxItem,
  AlertRuleCreateRequest,
  AlertRuleItem,
  AlertRuleTestResponse,
  AlertStateItem,
  AlertTriggerItem,
  AlertType,
} from '../types/alerts';
import type { MonitoringStatusResponse } from '../types/monitoring';
import { formatDateTime } from '../utils/format';

const PAGE_SIZE = 20;

function enabledFilterToQuery(value: AlertRuleEnabledFilter): boolean | undefined {
  if (value === 'enabled') return true;
  if (value === 'disabled') return false;
  return undefined;
}

function alertTypeFilterToQuery(value: AlertTypeFilter): AlertType | undefined {
  return value === 'all' ? undefined : value;
}

function testVariant(result: AlertRuleTestResponse): 'success' | 'warning' | 'danger' {
  if (result.status === 'evaluation_error') return 'danger';
  return result.triggered ? 'success' : 'warning';
}

function renderTestResultMessage(result: AlertRuleTestResponse): React.ReactNode {
  const targetResults = result.targetResults ?? [];
  return (
    <div className="space-y-2">
      <div>
        {result.message}
        {' · 状态：'}
        {result.status}
        {' · 触发：'}
        {result.triggered ? '是' : '否'}
        {' · 观察值：'}
        {result.observedValue == null ? '--' : String(result.observedValue)}
      </div>
      {result.evaluatedCount != null && result.evaluatedCount > 1 ? (
        <div className="text-xs">
          评估 {result.evaluatedCount} · 触发 {result.triggeredCount ?? 0} · 降级 {result.degradedCount ?? 0} · 跳过 {result.skippedCount ?? 0}
        </div>
      ) : null}
      {targetResults.length > 1 ? (
        <div className="grid gap-1 text-xs">
          {targetResults.slice(0, 20).map((item) => (
            <div key={`${item.target}-${item.status}`} className="flex flex-wrap justify-between gap-2">
              <span>{item.displayTarget ?? item.target}</span>
              <span>
                {item.status}
                {item.recordStatus ? ` / ${item.recordStatus}` : ''}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

const notificationChannelLabel: Record<string, string> = {
  __cooldown__: '业务冷却',
  __cooldown_read_failed__: '冷却读取失败',
  __noise_suppressed__: '通知降噪',
  __no_channel__: '无可用渠道',
  __dispatch__: '通知调度',
  __context__: '会话渠道',
};

function formatNotificationChannel(channel: string): string {
  return notificationChannelLabel[channel] ?? channel;
}

const outboxStatusLabel: Record<string, string> = {
  pending: '待发送',
  processing: '处理中',
  retry: '重试中',
  sent: '已发送',
  dead_letter: '死信',
};

function formatAlertStateLabel(state: string): string {
  if (state === 'active') return '活跃';
  if (state === 'normal') return '正常';
  return state || '未知';
}

function formatNotificationStatus(notification: AlertNotificationItem): string {
  if (notification.success) return '成功';
  if (notification.errorCode === 'cooldown_active') return '冷却抑制';
  if (notification.errorCode === 'cooldown_read_failed') return '冷却读取失败';
  if (notification.errorCode === 'noise_suppressed') return '降噪抑制';
  if (notification.errorCode === 'no_channel') return '无渠道';
  return '失败';
}

const AlertsPage: React.FC = () => {
  useEffect(() => {
    document.title = '告警中心 - Stock';
  }, []);

  const [rules, setRules] = useState<AlertRuleItem[]>([]);
  const [rulesTotal, setRulesTotal] = useState(0);
  const [rulesPage, setRulesPage] = useState(1);
  const [enabledFilter, setEnabledFilter] = useState<AlertRuleEnabledFilter>('all');
  const [alertTypeFilter, setAlertTypeFilter] = useState<AlertTypeFilter>('all');
  const [rulesLoading, setRulesLoading] = useState(false);
  const [rulesError, setRulesError] = useState<ParsedApiError | null>(null);
  const [rulesLoaded, setRulesLoaded] = useState(false);

  const [triggers, setTriggers] = useState<AlertTriggerItem[]>([]);
  const [triggersLoading, setTriggersLoading] = useState(false);
  const [triggersError, setTriggersError] = useState<ParsedApiError | null>(null);

  const [notifications, setNotifications] = useState<AlertNotificationItem[]>([]);
  const [notificationsLoading, setNotificationsLoading] = useState(false);
  const [notificationsError, setNotificationsError] = useState<ParsedApiError | null>(null);

  const [alertStates, setAlertStates] = useState<AlertStateItem[]>([]);
  const [alertStatesTotal, setAlertStatesTotal] = useState<number | null>(null);
  const [alertStatesFailed, setAlertStatesFailed] = useState(false);
  const [outbox, setOutbox] = useState<AlertOutboxItem[]>([]);
  const [monitoringStatus, setMonitoringStatus] = useState<MonitoringStatusResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const [retryingOutboxId, setRetryingOutboxId] = useState<number | null>(null);
  const [healthError, setHealthError] = useState<ParsedApiError | null>(null);
  const [retryMessage, setRetryMessage] = useState('');
  const retryResultRef = useRef<HTMLParagraphElement>(null);
  const retryButtonRef = useRef<HTMLButtonElement | null>(null);
  const retryInFlightRef = useRef(false);

  const [createLoading, setCreateLoading] = useState(false);
  const [createError, setCreateError] = useState<ParsedApiError | null>(null);
  const [createSuccess, setCreateSuccess] = useState<string | null>(null);
  const [busyRule, setBusyRule] = useState<AlertRuleBusyState | null>(null);
  const [testResult, setTestResult] = useState<AlertRuleTestResponse | null>(null);
  const rulesRequestIdRef = useRef(0);

  const loadRules = useCallback(async (pageOverride?: number) => {
    const requestId = rulesRequestIdRef.current + 1;
    rulesRequestIdRef.current = requestId;
    const isLatestRequest = () => rulesRequestIdRef.current === requestId;
    const requestedPage = pageOverride ?? rulesPage;
    const baseQuery = {
      enabled: enabledFilterToQuery(enabledFilter),
      alertType: alertTypeFilterToQuery(alertTypeFilter),
      pageSize: PAGE_SIZE,
    };
    setRulesLoading(true);
    try {
      let response = await alertsApi.listRules({ ...baseQuery, page: requestedPage });
      if (!isLatestRequest()) return null;
      const lastPage = Math.max(1, Math.ceil(response.total / PAGE_SIZE));
      if (response.items.length === 0 && response.total > 0 && requestedPage > lastPage) {
        setRulesPage(lastPage);
        response = await alertsApi.listRules({ ...baseQuery, page: lastPage });
        if (!isLatestRequest()) return null;
      } else if (pageOverride !== undefined && pageOverride !== rulesPage) {
        setRulesPage(pageOverride);
      }
      setRules(response.items);
      setRulesTotal(response.total);
      setRulesError(null);
      setRulesLoaded(true);
      return response;
    } catch (error) {
      if (!isLatestRequest()) return null;
      setRulesError(getParsedApiError(error));
      return null;
    } finally {
      if (isLatestRequest()) {
        setRulesLoading(false);
      }
    }
  }, [alertTypeFilter, enabledFilter, rulesPage]);

  const loadTriggers = useCallback(async () => {
    setTriggersLoading(true);
    try {
      const response = await alertsApi.listTriggers({ page: 1, pageSize: PAGE_SIZE });
      setTriggers(response.items);
      setTriggersError(null);
    } catch (error) {
      setTriggersError(getParsedApiError(error));
    } finally {
      setTriggersLoading(false);
    }
  }, []);

  const loadNotifications = useCallback(async () => {
    setNotificationsLoading(true);
    try {
      const response = await alertsApi.listNotifications({ page: 1, pageSize: PAGE_SIZE });
      setNotifications(response.items);
      setNotificationsError(null);
    } catch (error) {
      setNotificationsError(getParsedApiError(error));
    } finally {
      setNotificationsLoading(false);
    }
  }, []);

  const loadHealth = useCallback(async () => {
    setHealthLoading(true);
    try {
      const [statesRes, outboxRes, statusRes] = await Promise.allSettled([
        alertsApi.listStates({ page: 1, pageSize: PAGE_SIZE }),
        alertsApi.listOutbox({ page: 1, pageSize: PAGE_SIZE }),
        monitoringApi.getStatus(),
      ]);
      if (statesRes.status === 'fulfilled') {
        setAlertStates(statesRes.value.items);
        setAlertStatesTotal(statesRes.value.total);
        setAlertStatesFailed(false);
      } else {
        setAlertStates([]);
        setAlertStatesTotal(null);
        setAlertStatesFailed(true);
      }
      if (outboxRes.status === 'fulfilled') setOutbox(outboxRes.value.items);
      if (statusRes.status === 'fulfilled') {
        setMonitoringStatus(statusRes.value);
      } else {
        setMonitoringStatus(null);
      }
      const firstRejected = [statesRes, outboxRes, statusRes].find(
        (result): result is PromiseRejectedResult => result.status === 'rejected',
      );
      setHealthError(firstRejected ? getParsedApiError(firstRejected.reason) : null);
    } finally {
      setHealthLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRules();
  }, [loadRules]);

  useEffect(() => {
    if (!rulesLoaded) return;
    void loadTriggers();
    void loadNotifications();
    void loadHealth();
  }, [loadHealth, loadNotifications, loadTriggers, rulesLoaded]);

  const handleCreateRule = async (payload: AlertRuleCreateRequest) => {
    setCreateLoading(true);
    setCreateError(null);
    setCreateSuccess(null);
    try {
      const created = await alertsApi.createRule(payload);
      setCreateSuccess(`已创建告警规则「${created.name}」`);
      await loadRules(1);
      return true;
    } catch (error) {
      setCreateError(getParsedApiError(error));
      return false;
    } finally {
      setCreateLoading(false);
    }
  };

  const handleToggleEnabled = async (rule: AlertRuleItem) => {
    setBusyRule({ id: rule.id, action: 'toggle' });
    try {
      if (rule.enabled) {
        await alertsApi.disableRule(rule.id);
      } else {
        await alertsApi.enableRule(rule.id);
      }
      await loadRules();
    } catch (error) {
      setRulesError(getParsedApiError(error));
    } finally {
      setBusyRule(null);
    }
  };

  const handleDeleteRule = async (rule: AlertRuleItem) => {
    setBusyRule({ id: rule.id, action: 'delete' });
    try {
      await alertsApi.deleteRule(rule.id);
      await loadRules();
    } catch (error) {
      setRulesError(getParsedApiError(error));
    } finally {
      setBusyRule(null);
    }
  };

  useEffect(() => {
    if (retryingOutboxId != null || healthLoading || !retryMessage) return;
    const button = retryButtonRef.current;
    retryButtonRef.current = null;
    if (!button || (document.activeElement !== document.body && document.activeElement !== button)) return;
    if (button.isConnected) button.focus();
    else retryResultRef.current?.focus();
  }, [healthLoading, retryMessage, retryingOutboxId]);

  const handleRetryOutbox = async (outboxId: number, button: HTMLButtonElement) => {
    if (retryInFlightRef.current) return;
    retryInFlightRef.current = true;
    retryButtonRef.current = button;
    setRetryMessage('');
    setRetryingOutboxId(outboxId);
    try {
      await alertsApi.retryOutbox(outboxId);
      setRetryMessage(`通知 #${outboxId} 已重新加入投递队列`);
      await loadHealth();
    } catch (error) {
      setRetryMessage(`通知 #${outboxId} 重试失败`);
      setHealthError(getParsedApiError(error));
    } finally {
      retryInFlightRef.current = false;
      setRetryingOutboxId(null);
    }
  };

  const handleTestRule = async (rule: AlertRuleItem) => {
    setBusyRule({ id: rule.id, action: 'test' });
    setTestResult(null);
    try {
      const result = await alertsApi.testRule(rule.id);
      setTestResult(result);
    } catch (error) {
      setRulesError(getParsedApiError(error));
    } finally {
      setBusyRule(null);
    }
  };

  return (
    <AppPage className="space-y-5">
      <PageHeader
        eyebrow="Alert Center"
        title="告警中心"
        description="管理事件告警、日线技术指标、自选股、持仓/账户联动和大盘红绿灯规则，执行一次性测试，并查看后台评估任务记录的触发历史。"
      />

      {createError ? <ApiErrorAlert error={createError} onDismiss={() => setCreateError(null)} /> : null}
      {createSuccess ? (
        <InlineAlert
          title="创建成功"
          message={createSuccess}
          variant="success"
          action={(
            <button type="button" className="text-sm underline" onClick={() => setCreateSuccess(null)}>
              关闭
            </button>
          )}
        />
      ) : null}
      {rulesError ? <ApiErrorAlert error={rulesError} onDismiss={() => setRulesError(null)} /> : null}

      <div className="grid grid-cols-1 items-stretch gap-5 xl:grid-cols-[380px_minmax(0,1fr)]">
        <AlertRuleForm onSubmit={handleCreateRule} isSubmitting={createLoading} />
        <div className="flex h-full min-h-0 flex-col gap-4">
          <AlertRuleList
            className="flex h-full min-h-0 flex-col"
            rules={rules}
            total={rulesTotal}
            page={rulesPage}
            pageSize={PAGE_SIZE}
            isLoading={rulesLoading}
            enabledFilter={enabledFilter}
            alertTypeFilter={alertTypeFilter}
            onEnabledFilterChange={(value) => {
              setEnabledFilter(value);
              setRulesPage(1);
            }}
            onAlertTypeFilterChange={(value) => {
              setAlertTypeFilter(value);
              setRulesPage(1);
            }}
            onPageChange={setRulesPage}
            onToggleEnabled={(rule) => void handleToggleEnabled(rule)}
            onDelete={(rule) => void handleDeleteRule(rule)}
            onTest={(rule) => void handleTestRule(rule)}
            busyRule={busyRule}
          />
          {testResult ? (
            <InlineAlert
              title="测试结果"
              variant={testVariant(testResult)}
              message={renderTestResultMessage(testResult)}
            />
          ) : null}
        </div>
      </div>

      {healthError ? <ApiErrorAlert error={healthError} onDismiss={() => setHealthError(null)} /> : null}
      <Card title="告警生命周期与投递健康" subtitle="STATE & OUTBOX" variant="bordered" padding="md">
        <p
          ref={retryResultRef}
          role="status"
          aria-label="通知重试结果"
          tabIndex={-1}
          className="text-sm text-secondary-text focus-visible:outline focus-visible:outline-2"
        >
          {retryMessage}
        </p>
        {healthLoading ? <Loading label="正在加载告警健康状态" /> : null}
        {!healthLoading ? (
          <div className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <div className="rounded-xl border border-border/60 bg-elevated/30 p-3">
                <p className="text-xs text-muted-text">监控</p>
                <p className="mt-1 text-lg font-semibold">
                  {monitoringStatus == null ? '--' : monitoringStatus.enabled ? '已启用（配置）' : '未启用（配置）'}
                </p>
              </div>
              <div className="rounded-xl border border-border/60 bg-elevated/30 p-3">
                <p className="text-xs text-muted-text">活跃告警</p>
                <p className="mt-1 text-lg font-semibold">{monitoringStatus == null ? '--' : monitoringStatus.alertStates.active}</p>
              </div>
              <div className="rounded-xl border border-border/60 bg-elevated/30 p-3">
                <p className="text-xs text-muted-text">本页恢复次数（最多 {PAGE_SIZE} 条）</p>
                <p className="mt-1 text-lg font-semibold">
                  {alertStatesFailed || alertStatesTotal == null
                    ? '--'
                    : alertStates.reduce((sum, item) => sum + item.recoveryCount, 0)}
                </p>
                {!alertStatesFailed && alertStatesTotal != null && alertStatesTotal > alertStates.length ? (
                  <p className="mt-1 text-xs text-muted-text">
                    共 {alertStatesTotal} 条状态，仅统计当前第 1 页（{alertStates.length} 条）
                  </p>
                ) : null}
              </div>
              <div className="rounded-xl border border-border/60 bg-elevated/30 p-3">
                <p className="text-xs text-muted-text">死信</p>
                <p className="mt-1 text-lg font-semibold text-danger">
                  {monitoringStatus == null ? '--' : monitoringStatus.outbox.deadLetter}
                </p>
              </div>
            </div>
            {monitoringStatus ? (
              <p className="text-xs text-muted-text">
                投递队列：待发送 {monitoringStatus.outbox.pending} · 处理中 {monitoringStatus.outbox.processing} · 重试中 {monitoringStatus.outbox.retry} · 已发送 {monitoringStatus.outbox.sent} · 死信 {monitoringStatus.outbox.deadLetter}
              </p>
            ) : null}
            {alertStatesFailed ? (
              <p className="text-sm text-danger">告警状态加载失败</p>
            ) : alertStates.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[680px] text-left text-sm">
                  <caption className="sr-only">持久化告警状态</caption>
                  <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
                    <tr><th className="px-3 py-2">标的</th><th className="px-3 py-2">状态</th><th className="px-3 py-2">严重度</th><th className="px-3 py-2">触发/更新/恢复</th><th className="px-3 py-2">更新时间</th></tr>
                  </thead>
                  <tbody className="divide-y divide-border/40">
                    {alertStates.map((item) => (
                      <tr key={item.id}>
                        <td className="px-3 py-3 font-mono">{item.target}</td>
                        <td className="px-3 py-3">{formatAlertStateLabel(item.currentState)}</td>
                        <td className="px-3 py-3">{item.severity}</td>
                        <td className="px-3 py-3">{item.enterCount} / {item.lastSeenCount} / {item.recoveryCount}</td>
                        <td className="px-3 py-3">{formatDateTime(item.updatedAt)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : alertStatesTotal != null ? (
              <p className="text-sm text-secondary-text">暂无持久化告警状态</p>
            ) : null}
            {outbox.some((item) => item.status === 'dead_letter') ? (
              <div className="rounded-xl border border-danger/30 bg-danger/8 p-3 text-sm text-danger">
                死信通知：{outbox.filter((item) => item.status === 'dead_letter').map((item) => `${item.channel} #${item.id}`).join('、')}
              </div>
            ) : null}
            {outbox.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[680px] text-left text-sm">
                  <caption className="sr-only">通知投递队列</caption>
                  <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
                    <tr>
                      <th className="px-3 py-2">渠道</th>
                      <th className="px-3 py-2">投递状态</th>
                      <th className="px-3 py-2">尝试次数</th>
                      <th className="px-3 py-2">下次重试</th>
                      <th className="px-3 py-2">最近错误</th>
                      <th className="px-3 py-2">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/40">
                    {outbox.map((item) => (
                      <tr key={item.id}>
                        <td className="px-3 py-3">{item.channel} #{item.id}</td>
                        <td className="px-3 py-3">{outboxStatusLabel[item.status] ?? item.status}</td>
                        <td className="px-3 py-3">{item.attemptCount}</td>
                        <td className="px-3 py-3">{item.nextAttemptAt ? formatDateTime(item.nextAttemptAt) : '--'}</td>
                        <td className="px-3 py-3">{item.lastError ?? '--'}</td>
                        <td className="px-3 py-3">
                          {item.status === 'dead_letter' ? (
                            <button
                              type="button"
                              className="btn-secondary px-2.5 py-1 text-xs"
                              disabled={retryingOutboxId !== null}
                              onClick={(event) => void handleRetryOutbox(item.id, event.currentTarget)}
                            >
                              重试通知
                            </button>
                          ) : '--'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </div>
        ) : null}
      </Card>

      {triggersError ? <ApiErrorAlert error={triggersError} onDismiss={() => setTriggersError(null)} /> : null}
      <AlertTriggerHistory triggers={triggers} isLoading={triggersLoading} />

      {notificationsError ? <ApiErrorAlert error={notificationsError} onDismiss={() => setNotificationsError(null)} /> : null}
      <Card title="通知尝试记录" subtitle="通知结果" variant="bordered" padding="md">
        {notificationsLoading ? <Loading label="正在加载通知尝试记录" /> : null}
        {!notificationsLoading && notifications.length === 0 ? (
          <EmptyState
            icon={<BellRing className="h-6 w-6" />}
            title="暂无通知尝试记录"
            description="当前没有可展示的通知尝试明细；告警触发仍会按已配置通知渠道发送。"
          />
        ) : null}
        {!notificationsLoading && notifications.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] text-left text-sm">
              <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
                <tr>
                  <th className="px-3 py-2 font-medium">渠道</th>
                  <th className="px-3 py-2 font-medium">状态</th>
                  <th className="px-3 py-2 font-medium">错误码</th>
                  <th className="px-3 py-2 font-medium">耗时</th>
                  <th className="px-3 py-2 font-medium">时间</th>
                  <th className="px-3 py-2 font-medium">诊断</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/40">
                {notifications.map((notification) => (
                  <tr key={notification.id}>
                    <td className="px-3 py-3">{formatNotificationChannel(notification.channel)}</td>
                    <td className="px-3 py-3">{formatNotificationStatus(notification)}</td>
                    <td className="px-3 py-3">{notification.errorCode ?? '--'}</td>
                    <td className="px-3 py-3">{notification.latencyMs == null ? '--' : `${notification.latencyMs}ms`}</td>
                    <td className="px-3 py-3">{formatDateTime(notification.createdAt)}</td>
                    <td className="px-3 py-3">{notification.diagnostics ?? '--'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>
    </AppPage>
  );
};

export default AlertsPage;
