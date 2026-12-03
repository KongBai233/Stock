import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { sequoiaCandidatesApi } from '../../../api/sequoiaCandidates';
import { systemConfigApi } from '../../../api/systemConfig';
import SequoiaCandidates from '../SequoiaCandidates';

vi.mock('../../../api/sequoiaCandidates', () => ({
  sequoiaCandidatesApi: { list: vi.fn(), upload: vi.fn(), setIgnored: vi.fn(), review: vi.fn() },
}));
vi.mock('../../../api/systemConfig', () => ({
  systemConfigApi: { getWatchlist: vi.fn(), addToWatchlist: vi.fn() },
}));

it('imports CSV, reviews timed outcomes, and keeps watchlist and ignored state independent', async () => {
  const row = {
    id: 1, runDate: '2026-11-28', code: '000001', name: '样例候选',
    strategy: 'MaVolume', reason: '均线放量', source: '示例 CSV', score: 80, ignored: false,
  };
  let candidate = row;
  let imported = false;
  vi.mocked(sequoiaCandidatesApi.list).mockImplementation(async (status) => ({
    items: imported && candidate.ignored === (status === 'ignored') ? [candidate] : [], hasMore: false,
  }));
  vi.mocked(sequoiaCandidatesApi.upload).mockImplementation(async () => {
    imported = true;
    return { imported: 1, duplicates: 1 };
  });
  vi.mocked(sequoiaCandidatesApi.setIgnored).mockImplementation(async (_, ignored) => {
    candidate = { ...candidate, ignored };
  });
  vi.mocked(sequoiaCandidatesApi.review).mockResolvedValue({
    anchorDate: '2026-11-27',
    outcomes: [
      { days: 1, targetDate: '2026-11-30', returnPct: 2.5, pendingReason: null },
      { days: 3, targetDate: '2026-12-02', returnPct: null, pendingReason: 'missing_daily_bars' },
    ],
  });
  vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue([]);
  vi.mocked(systemConfigApi.addToWatchlist).mockResolvedValue(['SZ000001']);

  render(<MemoryRouter><SequoiaCandidates /></MemoryRouter>);
  expect(sequoiaCandidatesApi.list).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '打开候选池' }));
  await screen.findByText('暂无待观察候选。');
  const csv = new File(['example'], 'sequoia.csv', { type: 'text/csv' });
  fireEvent.change(screen.getByLabelText('收盘后导出的 Sequoia-X CSV'), { target: { files: [csv] } });
  fireEvent.click(screen.getByRole('button', { name: '导入 CSV' }));
  expect(await screen.findByText('新增 1 条，跳过重复 1 条。')).toBeInTheDocument();
  expect(await screen.findByRole('link', { name: '样例候选' })).toHaveAttribute('href', '/securities/cn/000001');
  expect(screen.getByText('均线放量')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '查看复盘' }));
  expect(await screen.findByText('+2.5%')).toBeInTheDocument();
  expect(screen.getByText('待评估 · 日线缺失或收盘价无效')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '加入自选' }));
  expect(await screen.findByRole('button', { name: '已在自选' })).toBeDisabled();
  expect(systemConfigApi.addToWatchlist).toHaveBeenCalledWith('000001');

  fireEvent.click(screen.getByRole('button', { name: '忽略候选' }));
  await screen.findByText('暂无待观察候选。');
  fireEvent.click(screen.getByRole('button', { name: '已忽略' }));
  fireEvent.click(await screen.findByRole('button', { name: '恢复候选' }));
  await screen.findByText('暂无已忽略候选。');
  fireEvent.click(screen.getByRole('button', { name: '待观察' }));
  expect(await screen.findByRole('button', { name: '已在自选' })).toBeDisabled();
});
