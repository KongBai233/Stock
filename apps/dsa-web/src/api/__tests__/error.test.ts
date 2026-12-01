import { describe, expect, it } from 'vitest';
import { parseApiError } from '../error';

describe('API error classification', () => {
  it.each([502, 503])('does not infer an upstream network fault from HTTP %i alone', (status) => {
    const parsed = parseApiError({
      message: `Request failed with status code ${status}`,
      response: { status, data: { error: 'service_unavailable', message: '本地任务暂不可用' } },
    });

    expect(parsed.category).toBe('http_error');
    expect(parsed.message).toBe('本地任务暂不可用');
    expect(parsed.status).toBe(status);
  });

  it('keeps a structured service rejection as an HTTP error', () => {
    const parsed = parseApiError({ response: { status: 503, data: {
      detail: { code: 'budget_exceeded', message: '预算不足，未发起分析' },
    } } });
    expect(parsed.category).toBe('http_error');
    expect(parsed.message).toBe('预算不足，未发起分析');
  });

  it('does not classify a business identifier containing 503 as a network fault', () => {
    const parsed = parseApiError({ response: { status: 409, data: { message: '任务 503 尚未完成' } } });
    expect(parsed.category).toBe('http_error');
  });

  it.each(['DNS resolution failed', 'proxy tunnel failed'])('preserves explicit network diagnostics: %s', (message) => {
    const parsed = parseApiError({ response: { status: 503, data: { message } } });
    expect(parsed.category).toBe('upstream_network');
    expect(parsed.rawMessage).toBe(message);
  });

  it('preserves the distinction between a local connection failure and an HTTP response', () => {
    expect(parseApiError({ code: 'ERR_NETWORK', message: 'Network Error' }).category).toBe('local_connection_failed');
  });
});
