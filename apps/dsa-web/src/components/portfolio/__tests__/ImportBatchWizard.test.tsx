import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PortfolioImportBatchDetail } from '../../../types/portfolio';
import { ImportBatchWizard } from '../ImportBatchWizard';

function makeBatch(overrides: Partial<PortfolioImportBatchDetail> = {}): PortfolioImportBatchDetail {
  return {
    id: 11,
    accountId: 7,
    broker: 'citic',
    originalFilename: 'citic.csv',
    fileSha256: 'a'.repeat(64),
    status: 'staged',
    recordCount: 2,
    acceptedCount: 1,
    duplicateCount: 1,
    failedCount: 0,
    needsReviewCount: 0,
    createdAt: '2026-08-14T09:00:00',
    updatedAt: '2026-08-14T09:00:00',
    committedAt: null,
    rows: [
      {
        id: 101,
        sourceLineNumber: 2,
        eventType: 'trade',
        normalized: { symbol: '600519', side: 'buy' },
        dedupKey: 'trade-1',
        validationStatus: 'accepted',
        validationError: null,
      },
      {
        id: 102,
        sourceLineNumber: 3,
        eventType: 'trade',
        normalized: { symbol: '600519', side: 'buy' },
        dedupKey: 'trade-1',
        validationStatus: 'duplicate',
        validationError: null,
      },
    ],
    ...overrides,
  };
}

describe('ImportBatchWizard', () => {
  const onCreateBatch = vi.fn();
  const onCommitBatch = vi.fn();
  const onCommitted = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    onCreateBatch.mockResolvedValue(makeBatch());
    onCommitBatch.mockResolvedValue({ ...makeBatch({ status: 'committed' }), insertedCount: 1 });
  });

  it('requires a persisted preview before enabling atomic commit', async () => {
    render(
      <ImportBatchWizard
        accountId={7}
        brokers={[{ broker: 'citic', aliases: ['zhongxin'], displayName: '中信' }]}
        onCreateBatch={onCreateBatch}
        onCommitBatch={onCommitBatch}
        onCommitted={onCommitted}
      />,
    );

    const commitButton = screen.getByRole('button', { name: '提交批次' });
    expect(commitButton).toBeDisabled();

    const file = new File(['trade data'], 'citic.csv', { type: 'text/csv' });
    fireEvent.change(screen.getByLabelText('选择券商文件'), { target: { files: [file] } });
    expect(commitButton).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '上传并预览' }));

    await waitFor(() => {
      expect(onCreateBatch).toHaveBeenCalledWith({ accountId: 7, broker: 'citic', file });
    });
    expect(screen.getByText('可提交 1 条')).toBeInTheDocument();
    expect(screen.getByText('重复 1 条')).toBeInTheDocument();
    expect(commitButton).toBeEnabled();

    fireEvent.click(commitButton);
    await waitFor(() => expect(onCommitBatch).toHaveBeenCalledWith(11));
    expect(await screen.findByText('批次已提交，可以开始券商对账。')).toBeInTheDocument();
    expect(onCommitted).toHaveBeenCalled();
  });

  it('keeps ambiguous HK channel, currency, and fee evidence visible and blocks commit', async () => {
    onCreateBatch.mockResolvedValueOnce(makeBatch({
      status: 'needs_review',
      acceptedCount: 0,
      duplicateCount: 0,
      needsReviewCount: 1,
      rows: [
        {
          id: 103,
          sourceLineNumber: 2,
          eventType: null,
          normalized: {
            hkChannel: 'unknown',
            currency: 'unknown',
            feeEvidence: 'unknown',
          },
          dedupKey: null,
          validationStatus: 'needs_review',
          validationError: 'HK channel unknown; currency unknown; fee semantics unknown',
        },
      ],
    }));

    render(
      <ImportBatchWizard
        accountId={7}
        brokers={[{ broker: 'citic', aliases: [], displayName: '中信' }]}
        onCreateBatch={onCreateBatch}
        onCommitBatch={onCommitBatch}
      />,
    );

    const file = new File(['ambiguous'], 'citic.csv', { type: 'text/csv' });
    fireEvent.change(screen.getByLabelText('选择券商文件'), { target: { files: [file] } });
    fireEvent.click(screen.getByRole('button', { name: '上传并预览' }));

    expect(await screen.findByText('需要复核 1 条')).toBeInTheDocument();
    expect(screen.getByText(/HK channel unknown/)).toBeInTheDocument();
    expect(screen.getByText(/currency unknown/)).toBeInTheDocument();
    expect(screen.getByText(/fee semantics unknown/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '提交批次' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('复核完成前不能过账或进入模拟交易');
  });

  it('blocks a valid batch until broker channel and fee evidence are confirmed', async () => {
    render(
      <ImportBatchWizard
        accountId={7}
        brokers={[{ broker: 'citic', aliases: [], displayName: '中信' }]}
        postingEligible={false}
        postingBlockedReason="券商资料需要复核，确认前不能过账或进入模拟交易。"
        onCreateBatch={onCreateBatch}
        onCommitBatch={onCommitBatch}
      />,
    );

    const file = new File(['valid'], 'citic.csv', { type: 'text/csv' });
    fireEvent.change(screen.getByLabelText('选择券商文件'), { target: { files: [file] } });
    fireEvent.click(screen.getByRole('button', { name: '上传并预览' }));

    expect(await screen.findByText('可提交 1 条')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '提交批次' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('券商资料需要复核');
    expect(onCommitBatch).not.toHaveBeenCalled();
  });

  it('excludes raw broker bytes from the client batch contract', () => {
    const safeBatch = makeBatch();
    expect(safeBatch).not.toHaveProperty('rawContent');

    // @ts-expect-error Raw broker bytes are intentionally excluded from browser contracts.
    const unsafeBatch: PortfolioImportBatchDetail = { ...safeBatch, rawContent: 'sensitive' };
    expect(unsafeBatch.id).toBe(11);
  });
});
