import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import apiClient from '../../../api/index';
import { ConsensusPanel } from '../ConsensusPanel';

const H = 'a'.repeat(64);
const defaultAdapter = apiClient.defaults.adapter;

const makeSummary = (id: number, symbol: string) => ({
  id,
  evidence_pack_hash: H,
  subject_market: 'cn',
  subject_symbol: symbol,
  analysis_mode: 'light',
  status: 'complete',
  required_count: 3,
  opinion_count: 3,
  estimated_cost_cny: '0.0068',
  actual_cost_cny: '0.0061',
  error_summary: null,
  started_at: '2026-11-16T02:00:00+00:00',
  finished_at: '2026-11-16T02:01:00+00:00',
});

const makeDetail = (id: number, symbol: string, reveal: boolean) => ({
  ...makeSummary(id, symbol),
  evidence: {
    evidence_pack_hash: H,
    as_of: '2026-11-16T02:00:00+00:00',
    quality_status: 'usable',
    overall_score: 76,
    level: 'usable',
    limitations: [],
    warnings: [],
    stale_fields: [],
    fallback_fields: [],
    conflicts: [],
  },
  opinions: ['A', 'B', 'C'].map((label) => ({
    anonymous_label: label,
    status: label === 'C' ? 'failed' : 'succeeded',
    stance: label === 'C' ? null : 'bullish',
    confidence: label === 'C' ? null : 0.6,
    horizon: 'swing',
    thesis: [`${symbol} 观点 ${label}`],
    evidence_refs: [],
    risks: [],
    invalidation_conditions: [],
    next_checks: [],
    provider_id: reveal ? `prov-${label}` : null,
    model_name: reveal ? `model-${label}` : null,
    backend_name: reveal ? 'litellm' : null,
    usage:
      label === 'A'
        ? { prompt_tokens: 100, completion_tokens: 50, cached_tokens: 25, total_tokens: 150 }
        : label === 'B'
          ? { prompt_tokens: 100, completion_tokens: 50 }
          : {},
    estimated_cost_cny: '0.001',
    actual_cost_cny: null,
    latency_ms: 50,
    error_code: label === 'C' ? 'timeout' : null,
  })),
  result: {
    run_id: id,
    status: 'complete',
    direction: 'bullish',
    confidence: 0.6,
    agreement: [`${symbol} 同意`],
    dissent: [],
    strongest_dissent: null,
    invalidation_conditions: [],
    next_checks: [],
    evidence_pack_hash: H,
  },
  decision_audit: {
    guardrail_state: 'passed',
    guardrail_reasons: [],
    judge_status: 'succeeded',
    judge_provider_id: reveal ? 'judge-prov' : null,
    judge_model: reveal ? 'judge-model' : null,
    judge_backend: reveal ? 'litellm' : null,
    usage: { prompt_tokens: 200, completion_tokens: 100, cached_tokens: 40, total_tokens: 300 },
    estimated_cost_cny: '0.002',
    actual_cost_cny: null,
    latency_ms: 10,
    error_code: null,
  },
});

const symbolsById: Record<number, string> = { 9: '600519', 10: '000001', 11: '000002' };
let runIds: number[] = [9, 10];
let failDetail: (id: number, reveal: boolean) => boolean = () => false;
let failList = false;
let detailDelayMs: (id: number) => number = () => 0;
const calls: string[] = [];

beforeEach(() => {
  runIds = [9, 10];
  failDetail = () => false;
  failList = false;
  detailDelayMs = () => 0;
  calls.length = 0;
  apiClient.defaults.adapter = async (config) => {
    const url = String(config.url ?? '');
    const reveal = Boolean(config.params?.reveal_audit);
    calls.push(`${url}?reveal=${reveal}`);
    const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
    if (url === '/api/v1/consensus/runs') {
      if (failList) throw new Error('simulated list failure');
      return ok({
        items: runIds.map((id) => makeSummary(id, symbolsById[id] ?? String(id))),
        total: runIds.length,
        page: 1,
        page_size: 20,
      });
    }
    const match = url.match(/\/api\/v1\/consensus\/runs\/(\d+)$/);
    if (match) {
      const id = Number(match[1]);
      const delay = detailDelayMs(id);
      if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
      if (failDetail(id, reveal)) throw new Error('simulated detail failure');
      return ok(makeDetail(id, symbolsById[id] ?? String(id), reveal));
    }
    throw new Error(`unexpected request: ${url}`);
  };
});

afterEach(() => {
  apiClient.defaults.adapter = defaultAdapter;
});

describe('ConsensusPanel real-client contract', () => {
  it('M1: immediately hides all revealed identities when toggling audit off even if anonymous refetch fails', async () => {
    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    const checkbox = screen.getByRole('checkbox', { name: '显示本地模型审计身份' }) as HTMLInputElement;
    fireEvent.click(checkbox);
    expect(await screen.findByText('prov-A / model-A')).toBeInTheDocument();
    expect(screen.getByText(/裁决模型：judge-prov \/ judge-model/)).toBeInTheDocument();

    failDetail = (_id, reveal) => reveal === false;
    fireEvent.click(checkbox);

    expect(checkbox.checked).toBe(false);
    expect(screen.queryByText(/prov-A/)).not.toBeInTheDocument();
    expect(screen.queryByText(/model-A/)).not.toBeInTheDocument();
    expect(screen.queryByText(/judge-prov/)).not.toBeInTheDocument();
    expect(screen.queryByText(/judge-model/)).not.toBeInTheDocument();

    await waitFor(() => expect(calls.at(-1)).toBe('/api/v1/consensus/runs/9?reveal=false'));
    await waitFor(() => expect(screen.getByText('simulated detail failure')).toBeInTheDocument());
    expect(screen.queryByText(/prov-A/)).not.toBeInTheDocument();
    expect(screen.queryByText(/judge-prov/)).not.toBeInTheDocument();
  });

  it('M2a: clears previous run detail when switching to another run whose detail request fails', async () => {
    render(<ConsensusPanel />);
    await screen.findByText(/CN · 600519 · light/);
    expect(screen.getByText(/600519 同意/)).toBeInTheDocument();

    failDetail = (id) => id === 10;
    const btn10 = screen.getByText('000001').closest('button') as HTMLButtonElement;
    fireEvent.click(btn10);

    expect(btn10.className).toContain('border-cyan/60');
    expect(screen.queryByText(/CN · 600519 · light/)).not.toBeInTheDocument();
    expect(screen.queryByText(/600519 同意/)).not.toBeInTheDocument();

    await waitFor(() => expect(calls.at(-1)).toBe('/api/v1/consensus/runs/10?reveal=false'));
    await waitFor(() => expect(screen.getByText('simulated detail failure')).toBeInTheDocument());
    expect(btn10.className).toContain('border-cyan/60');
    expect(screen.queryByText(/CN · 600519 · light/)).not.toBeInTheDocument();
    expect(screen.queryByText(/600519 同意/)).not.toBeInTheDocument();
  });

  it('M2b: clears previous run detail when switching to another run and listRuns fails', async () => {
    render(<ConsensusPanel />);
    await screen.findByText(/CN · 600519 · light/);

    failList = true;
    const btn10 = screen.getByText('000001').closest('button') as HTMLButtonElement;
    fireEvent.click(btn10);

    await waitFor(() => expect(screen.getByText('simulated list failure')).toBeInTheDocument());
    expect(btn10.className).toContain('border-cyan/60');
    expect(screen.queryByText(/CN · 600519 · light/)).not.toBeInTheDocument();
    expect(screen.queryByText(/600519 同意/)).not.toBeInTheDocument();
  });

  it('M2c: ignores out-of-order detail responses when rapidly switching runs', async () => {
    runIds = [9, 10, 11];
    render(<ConsensusPanel />);
    await screen.findByText(/CN · 600519 · light/);

    detailDelayMs = (id) => (id === 10 ? 60 : 5);
    const btn10 = screen.getByText('000001').closest('button') as HTMLButtonElement;
    const btn11 = screen.getByText('000002').closest('button') as HTMLButtonElement;
    fireEvent.click(btn10);
    fireEvent.click(btn11);

    expect(await screen.findByText(/CN · 000002 · light/)).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 90));
    expect(btn11.className).toContain('border-cyan/60');
    expect(screen.getByText(/CN · 000002 · light/)).toBeInTheDocument();
    expect(screen.queryByText(/CN · 000001 · light/)).not.toBeInTheDocument();
  });

  it('L1: maps snake_case usage consistently for judge and opinions without double-counting or fabricating zero', async () => {
    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    expect(screen.getByText(/裁决 300 tokens/)).toBeInTheDocument();
    expect(screen.queryByText(/裁决 640 tokens/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/150 tokens · ¥0\.001 · 50ms/)).toHaveLength(2);
    expect(screen.getByText(/-- · ¥0\.001 · 50ms/)).toBeInTheDocument();
    expect(screen.getByText('守护状态：passed')).toBeInTheDocument();
    expect(screen.getByText('错误码：timeout')).toBeInTheDocument();
  });

  it('L1b: computes judge usage when only prompt/completion/cached tokens exist and shows -- for empty or unknown-only usage', async () => {
    const baseAdapter = apiClient.defaults.adapter;
    if (typeof baseAdapter !== 'function') {
      throw new Error('Expected function adapter');
    }
    apiClient.defaults.adapter = async (config) => {
      const res = await baseAdapter(config);
      if (String(config.url).endsWith('/runs/9')) {
        const raw = res.data as Record<string, unknown>;
        return {
          ...res,
          data: {
            ...raw,
            opinions: [
              { ...(raw.opinions as Record<string, unknown>[])[0], usage: { cached_tokens: 30 } },
              { ...(raw.opinions as Record<string, unknown>[])[1], usage: { total_tokens: 0 } },
              { ...(raw.opinions as Record<string, unknown>[])[2], usage: {} },
            ],
            decision_audit: {
              ...(raw.decision_audit as Record<string, unknown>),
              guardrail_state: 'adjusted',
              usage: { prompt_tokens: 80, completion_tokens: 40, cached_tokens: 15, reasoning_tokens: 20 },
            },
          },
        };
      }
      return res;
    };

    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    expect(screen.getByText(/裁决 120 tokens/)).toBeInTheDocument();
    expect(screen.getByText('守护状态：adjusted')).toBeInTheDocument();
    expect(screen.getAllByText(/-- · ¥0\.001 · 50ms/)).toHaveLength(2);
    expect(screen.getByText(/0 tokens · ¥0\.001 · 50ms/)).toBeInTheDocument();
  });
});
