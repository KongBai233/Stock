import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { consensusApi } from '../../../api/consensus';
import type { ConsensusRunDetail } from '../../../types/consensus';
import { ConsensusPanel } from '../ConsensusPanel';

vi.mock('../../../api/consensus', () => ({
  consensusApi: {
    listRuns: vi.fn(),
    getRun: vi.fn(),
  },
}));

const detail: ConsensusRunDetail = {
  id: 9,
  evidencePackHash: 'a'.repeat(64),
  subjectMarket: 'cn',
  subjectSymbol: '600519',
  analysisMode: 'event',
  status: 'complete',
  requiredCount: 3,
  opinionCount: 3,
  estimatedCostCny: '0.0068',
  actualCostCny: '0.0061',
  startedAt: '2026-09-10T02:00:00+00:00',
  evidence: {
    evidencePackHash: 'a'.repeat(64),
    asOf: '2026-09-10T02:00:00+00:00',
    qualityStatus: 'usable',
    overallScore: 76,
    level: 'usable',
    limitations: ['换手率陈旧'],
    warnings: [],
    staleFields: ['/blocks/quote/items/turnover'],
    fallbackFields: ['/blocks/quote'],
    conflicts: ['行情源冲突'],
  },
  opinions: ['A', 'B', 'C'].map((label) => ({
    anonymousLabel: label as 'A' | 'B' | 'C',
    status: 'succeeded',
    stance: label === 'C' ? 'neutral' : 'bullish',
    confidence: 0.7,
    horizon: 'swing',
    thesis: [`观点 ${label}`],
    evidenceRefs: ['/blocks/quote/items/price/value'],
    risks: ['财报风险'],
    invalidationConditions: ['跌破支撑'],
    nextChecks: ['成交量'],
    usage: { promptTokens: 100, completionTokens: 20, totalTokens: 120 },
    estimatedCostCny: '0.001',
    actualCostCny: '0.0009',
    latencyMs: 50,
  })),
  result: {
    runId: 9,
    status: 'complete',
    direction: 'bullish',
    confidence: 0.68,
    agreement: ['A 与 B 同意趋势向上'],
    dissent: ['C 质疑估值'],
    strongestDissent: 'C 质疑估值',
    invalidationConditions: ['跌破支撑'],
    nextChecks: ['成交量'],
    evidencePackHash: 'a'.repeat(64),
  },
  decisionAudit: {
    guardrailState: 'passed',
    guardrailReasons: [],
    judgeStatus: 'succeeded',
    usage: { promptTokens: 80, completionTokens: 16, cachedTokens: 10, totalTokens: 96 },
    estimatedCostCny: '0.002',
    actualCostCny: '0.0018',
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(consensusApi.listRuns).mockResolvedValue({
    items: [detail],
    total: 1,
    page: 1,
    pageSize: 20,
  });
  vi.mocked(consensusApi.getRun).mockImplementation(async (_runId, reveal) => ({
    ...detail,
    opinions: detail.opinions.map((item) => ({
      ...item,
      providerId: reveal ? `provider-${item.anonymousLabel}` : null,
      modelName: reveal ? `model-${item.anonymousLabel}` : null,
    })),
  }));
});

describe('ConsensusPanel', () => {
  it('renders evidence quality, anonymous opinions, guarded result, and cost', async () => {
    render(<ConsensusPanel />);

    expect(await screen.findByText('证据质量')).toBeInTheDocument();
    expect(screen.getByText('匿名观点 A')).toBeInTheDocument();
    expect(screen.getByText('匿名观点 B')).toBeInTheDocument();
    expect(screen.getByText('匿名观点 C')).toBeInTheDocument();
    expect(screen.getByText(/A 与 B 同意趋势向上/)).toBeInTheDocument();
    expect(screen.getByText(/C 质疑估值/)).toBeInTheDocument();
    expect(screen.getByText(/总成本 ¥0.0061/)).toBeInTheDocument();
    expect(screen.queryByText(/provider-A/)).not.toBeInTheDocument();
  });

  it('reveals provider and model audit only after local opt-in', async () => {
    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    fireEvent.click(screen.getByRole('checkbox', { name: '显示本地模型审计身份' }));

    await waitFor(() => expect(consensusApi.getRun).toHaveBeenLastCalledWith(9, true));
    expect(await screen.findByText('provider-A / model-A')).toBeInTheDocument();
  });

  it('renders incomplete and blocked statuses explicitly', async () => {
    vi.mocked(consensusApi.listRuns).mockResolvedValueOnce({
      items: [
        { ...detail, id: 10, status: 'incomplete' },
        { ...detail, id: 11, status: 'blocked' },
      ],
      total: 2,
      page: 1,
      pageSize: 20,
    });
    vi.mocked(consensusApi.getRun).mockResolvedValueOnce({
      ...detail,
      id: 10,
      status: 'incomplete',
      opinions: [],
      result: {
        runId: 10,
        status: 'incomplete',
        direction: null,
        confidence: null,
        agreement: [],
        dissent: [],
        invalidationConditions: [],
        nextChecks: [],
        evidencePackHash: 'a'.repeat(64),
      },
      decisionAudit: null,
    });

    render(<ConsensusPanel />);

    expect((await screen.findAllByText('不完整')).length).toBeGreaterThan(0);
    expect(screen.getByText('已拦截')).toBeInTheDocument();
    expect(screen.getByText(/无方向 · 置信度 --/)).toBeInTheDocument();
  });

  it('renders evidence warnings, strongestDissent, errorCode, and judge audit identity when revealed', async () => {
    const richDetail: ConsensusRunDetail = {
      ...detail,
      id: 12,
      status: 'judge_failed',
      evidence: {
        ...detail.evidence,
        qualityStatus: 'poor',
        warnings: ['material_evidence_conflict'],
      },
      opinions: [
        ...detail.opinions.slice(0, 2),
        {
          anonymousLabel: null,
          status: 'timeout',
          stance: null,
          confidence: null,
          horizon: null,
          thesis: [],
          evidenceRefs: [],
          risks: [],
          invalidationConditions: [],
          nextChecks: [],
          usage: {},
          estimatedCostCny: '0',
          errorCode: 'timeout',
        },
      ],
      result: {
        ...detail.result!,
        runId: 12,
        status: 'judge_failed',
        direction: null,
        confidence: null,
        dissent: [],
        strongestDissent: 'C 强调估值高于行业均值',
      },
      decisionAudit: {
        ...detail.decisionAudit!,
        guardrailState: 'blocked',
        guardrailReasons: ['quote_stale'],
        judgeStatus: 'failed',
        errorCode: 'judge_timeout',
      },
    };
    vi.mocked(consensusApi.listRuns).mockResolvedValueOnce({
      items: [richDetail],
      total: 1,
      page: 1,
      pageSize: 20,
    });
    vi.mocked(consensusApi.getRun).mockImplementation(async (_runId, reveal) => ({
      ...richDetail,
      opinions: richDetail.opinions.map((item, idx) => ({
        ...item,
        providerId: reveal ? `provider-${idx}` : null,
        modelName: reveal && idx < 2 ? `model-${idx}` : null,
      })),
      decisionAudit: {
        ...richDetail.decisionAudit!,
        judgeProviderId: reveal ? 'claude' : null,
        judgeModel: reveal ? 'claude-sonnet' : null,
      },
    }));

    render(<ConsensusPanel />);

    expect(await screen.findByText(/material_evidence_conflict/)).toBeInTheDocument();
    expect(screen.getByText(/C 强调估值高于行业均值/)).toBeInTheDocument();
    expect(screen.getByText(/错误码：timeout/)).toBeInTheDocument();
    expect(screen.getByText(/裁决错误：judge_timeout/)).toBeInTheDocument();
    expect(screen.queryByText(/claude \/ claude-sonnet/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: '显示本地模型审计身份' }));

    await waitFor(() => expect(consensusApi.getRun).toHaveBeenLastCalledWith(12, true));
    expect(await screen.findByText(/claude \/ claude-sonnet/)).toBeInTheDocument();
  });

  it('ignores stale out-of-order responses when toggling revealAudit off', async () => {
    let resolveRevealTrue!: (value: ConsensusRunDetail) => void;
    const deferredRevealTrue = new Promise<ConsensusRunDetail>((resolve) => {
      resolveRevealTrue = resolve;
    });
    const safeHidden: ConsensusRunDetail = {
      ...detail,
      opinions: detail.opinions.map((item) => ({ ...item, providerId: null, modelName: null })),
      decisionAudit: { ...detail.decisionAudit!, judgeProviderId: null, judgeModel: null },
    };
    vi.mocked(consensusApi.getRun)
      .mockResolvedValueOnce(safeHidden)
      .mockReturnValueOnce(deferredRevealTrue)
      .mockResolvedValueOnce(safeHidden);

    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    const checkbox = screen.getByRole('checkbox', { name: '显示本地模型审计身份' });
    fireEvent.click(checkbox); // reveal = true (in-flight)
    await waitFor(() => expect(consensusApi.getRun).toHaveBeenCalledWith(9, true));
    fireEvent.click(checkbox); // reveal = false (resolves first)

    await waitFor(() => expect(consensusApi.getRun).toHaveBeenLastCalledWith(9, false));

    resolveRevealTrue({
      ...detail,
      opinions: detail.opinions.map((item) => ({
        ...item,
        providerId: `provider-${item.anonymousLabel}`,
        modelName: `model-${item.anonymousLabel}`,
      })),
      decisionAudit: {
        ...detail.decisionAudit!,
        judgeProviderId: 'claude-judge',
        judgeModel: 'claude-sonnet',
      },
    });
    await deferredRevealTrue;
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText(/provider-A/)).not.toBeInTheDocument();
    expect(screen.queryByText(/claude-judge/)).not.toBeInTheDocument();
  });

  it('immediately clears revealed identities on toggle off even if refetch rejects, and clears detail when switching runs fails', async () => {
    vi.mocked(consensusApi.listRuns).mockResolvedValue({
      items: [
        { ...detail, id: 9, subjectSymbol: '600519' },
        { ...detail, id: 10, subjectSymbol: '000001' },
      ],
      total: 2,
      page: 1,
      pageSize: 20,
    });
    vi.mocked(consensusApi.getRun).mockImplementation(async (runId, reveal) => ({
      ...detail,
      id: runId,
      subjectSymbol: runId === 9 ? '600519' : '000001',
      opinions: detail.opinions.map((item) => ({
        ...item,
        providerId: reveal ? `provider-${item.anonymousLabel}` : null,
        modelName: reveal ? `model-${item.anonymousLabel}` : null,
        backendName: reveal ? 'litellm' : null,
      })),
      decisionAudit: {
        ...detail.decisionAudit!,
        judgeProviderId: reveal ? 'claude-judge' : null,
        judgeModel: reveal ? 'claude-sonnet' : null,
        judgeBackend: reveal ? 'litellm' : null,
      },
    }));

    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    const checkbox = screen.getByRole('checkbox', { name: '显示本地模型审计身份' }) as HTMLInputElement;
    fireEvent.click(checkbox);
    expect(await screen.findByText('provider-A / model-A')).toBeInTheDocument();
    expect(screen.getByText(/裁决模型：claude-judge \/ claude-sonnet/)).toBeInTheDocument();

    vi.mocked(consensusApi.getRun).mockRejectedValueOnce(new Error('network down'));
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(false);
    expect(screen.queryByText(/provider-A/)).not.toBeInTheDocument();
    expect(screen.queryByText(/claude-judge/)).not.toBeInTheDocument();
    await waitFor(() => expect(consensusApi.getRun).toHaveBeenLastCalledWith(9, false));

    vi.mocked(consensusApi.getRun).mockRejectedValueOnce(new Error('run 10 failed'));
    fireEvent.click(screen.getByText('000001').closest('button')!);
    expect(screen.queryByText(/CN · 600519 · event/)).not.toBeInTheDocument();
    await waitFor(() => expect(consensusApi.getRun).toHaveBeenLastCalledWith(10, false));
    expect(screen.queryByText(/CN · 600519 · event/)).not.toBeInTheDocument();
  });

  it('computes token totals consistently without double-counting and renders -- for empty or unknown-only usage', async () => {
    const customDetail: ConsensusRunDetail = {
      ...detail,
      opinions: [
        { ...detail.opinions[0], usage: { promptTokens: 100, completionTokens: 50 } },
        { ...detail.opinions[1], usage: { cachedTokens: 25 } },
        { ...detail.opinions[2], usage: {} },
      ],
      decisionAudit: {
        ...detail.decisionAudit!,
        usage: { promptTokens: 200, completionTokens: 100, cachedTokens: 40, totalTokens: 300 },
      },
    };
    vi.mocked(consensusApi.listRuns).mockResolvedValueOnce({
      items: [customDetail],
      total: 1,
      page: 1,
      pageSize: 20,
    });
    vi.mocked(consensusApi.getRun).mockResolvedValueOnce(customDetail);

    render(<ConsensusPanel />);
    await screen.findByText('匿名观点 A');

    expect(screen.getByText(/裁决 300 tokens/)).toBeInTheDocument();
    expect(screen.getByText(/150 tokens · ¥0\.0009/)).toBeInTheDocument();
    expect(screen.getAllByText(/-- · ¥0\.0009/)).toHaveLength(2);
  });
});
