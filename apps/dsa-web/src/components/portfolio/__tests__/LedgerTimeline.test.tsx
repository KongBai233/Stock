import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { LedgerTimeline } from '../LedgerTimeline';

describe('LedgerTimeline', () => {
  const onReverse = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    onReverse.mockResolvedValue({
      id: 91,
      accountId: 7,
      eventType: 'trade',
      eventId: 1,
      reason: '录入价格错误',
      physicallyDeleted: false,
      createdAt: '2026-08-14T10:00:00',
    });
  });

  it('requires a reason and marks an immutable event reversed without removing it', async () => {
    render(
      <LedgerTimeline
        events={[
          {
            key: 'trade:1',
            eventType: 'trade',
            eventId: 1,
            date: '2026-08-12',
            title: '买入 600519',
            detail: '数量 100 · 价格 1500',
          },
        ]}
        loading={false}
        writeEnabled
        page={1}
        totalPages={1}
        onPageChange={vi.fn()}
        onRefresh={vi.fn()}
        onReverse={onReverse}
      />,
    );

    expect(screen.getByText('有效事件')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '冲正' }));

    const confirmButton = screen.getByRole('button', { name: '确认冲正' });
    expect(confirmButton).toBeDisabled();
    fireEvent.change(screen.getByLabelText('冲正原因'), { target: { value: '录入价格错误' } });
    fireEvent.click(confirmButton);

    await waitFor(() => {
      expect(onReverse).toHaveBeenCalledWith({
        eventType: 'trade',
        eventId: 1,
        reason: '录入价格错误',
      });
    });
    expect(screen.getByText('买入 600519')).toBeInTheDocument();
    expect(screen.getByText('已冲正')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
  });
});
