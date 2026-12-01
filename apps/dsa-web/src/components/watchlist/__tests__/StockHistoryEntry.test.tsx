import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent } from '@testing-library/react';
import { StockHistoryQuality } from '../StockHistoryQuality';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('../../../api/index', () => ({ default: { get } }));

describe('日线入口', () => {
  it('折叠按钮始终关联各自唯一的内容区域，并正确反映开合状态', () => {
    render(<><StockHistoryQuality /><StockHistoryQuality /></>);
    const [first, second] = screen.getAllByRole('button', { name: '查看日线' });
    const firstId = first.getAttribute('aria-controls');
    const secondId = second.getAttribute('aria-controls');
    expect(firstId).toBeTruthy();
    expect(secondId).toBeTruthy();
    expect(firstId).not.toBe(secondId);
    expect(document.getElementById(firstId!)).toHaveAttribute('hidden');
    expect(document.getElementById(secondId!)).toHaveAttribute('hidden');
    expect(first).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(first);
    expect(first).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById(firstId!)).not.toHaveAttribute('hidden');
    expect(document.getElementById(secondId!)).toHaveAttribute('hidden');
    fireEvent.click(first);
    expect(first).toHaveAttribute('aria-expanded', 'false');
    expect(first).toHaveAttribute('aria-controls', firstId);
    expect(document.getElementById(firstId!)).toHaveAttribute('hidden');
  });
  it('没有自选和报告时仍可输入代码查看日线', () => {
    render(<StockHistoryQuality />);
    fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
    expect(screen.getByLabelText('股票代码')).toBeInTheDocument();
  });
});

it('查询日线并显示实际数据和口径', async () => {
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: '2026-11-13', open: 10, high: 12, low: 9, close: 11, volume: 0, amount: null, change_percent: 1.5 }], metadata: { source: 'test-source', quality: 'available', freshness: 'unknown' } } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('2026-11-13')).toBeInTheDocument();
  expect(screen.getByText('test-source')).toBeInTheDocument();
  expect(screen.getByText('结构检查通过')).toBeInTheDocument();
  expect(screen.getByText('0')).toBeInTheDocument();
  expect(screen.getByText('1.5')).toBeInTheDocument();
  expect(get).toHaveBeenCalledWith('/api/v1/stocks/600519/history', { params: { period: 'daily', days: 30 } });
});

it('日线表以实际结果的证券代码命名，刷新失败仍保留该名称', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'old-day', open: 1, high: 1, low: 1, close: 1 }] } });
  get.mockRejectedValueOnce(new Error('HTTP 500'));
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByRole('table', { name: /600519.*日线/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('本次获取日线失败');
  expect(screen.getByRole('table', { name: /600519.*日线/ })).toHaveTextContent('old-day');
});

it('同股重复查询仅使用最后一次返回', async () => {
  let resolveFirst!: (value: unknown) => void;
  get.mockReset();
  get.mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }));
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'new-day', open: 1, high: 1, low: 1, close: 1 }] } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('new-day')).toBeInTheDocument();
  resolveFirst({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'obsolete-day', open: 1, high: 1, low: 1, close: 1 }] } });
  await Promise.resolve();
  expect(screen.queryByText('obsolete-day')).not.toBeInTheDocument();
});

it('切换输入时立即清除旧股票，慢响应不得覆盖新股票', async () => {
  let resolveA!: (value: unknown) => void;
  get.mockReset();
  get.mockImplementationOnce(() => new Promise((resolve) => { resolveA = resolve; }));
  get.mockResolvedValueOnce({ data: { stock_code: '600000', period: 'daily', data: [{ date: 'B-day', open: 1, high: 1, low: 1, close: 1 }], metadata: {} } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  const input = screen.getByLabelText('股票代码');
  fireEvent.change(input, { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  fireEvent.change(input, { target: { value: '600000' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('B-day')).toBeInTheDocument();
  resolveA({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'A-day', open: 1, high: 1, low: 1, close: 1 }] } });
  await Promise.resolve();
  expect(screen.queryByText('A-day')).not.toBeInTheDocument();
  fireEvent.change(input, { target: { value: '600519' } });
  expect(screen.queryByText('B-day')).not.toBeInTheDocument();
});

it('空数据不显示结构检查通过', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [], metadata: { quality: 'available', unavailable_reason: 'empty_or_provider_error' } } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('暂无可用日线')).toBeInTheDocument();
  expect(screen.queryByText('结构检查通过')).not.toBeInTheDocument();
  expect(screen.getByText('无数据或数据源出错，原因未确定')).toBeInTheDocument();
});

it('未带时区的采集时间须明确说明时区未知', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [], metadata: { fetched_at: '2026-11-13T15:00:00' } } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('2026-11-13T15:00:00（时区未提供）')).toBeInTheDocument();
});

it('不可用状态隐藏行情行并说明原因', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'should-hide', open: 0, high: 0, low: 0, close: 0 }], metadata: { quality: 'unavailable', unavailable_reason: 'dependency_unavailable' } } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('数据源依赖不可用')).toBeInTheDocument();
  expect(screen.queryByText('should-hide')).not.toBeInTheDocument();
});

it('同股刷新失败保留原结果并提示失败', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'old-day', open: 1, high: 1, low: 1, close: 1 }], metadata: { data_as_of: '2026-11-13' } } });
  get.mockRejectedValueOnce(new Error('HTTP 500'));
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('old-day')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('本次获取日线失败');
  expect(screen.getByText('old-day')).toBeInTheDocument();
  expect(screen.getByText('2026-11-13')).toBeInTheDocument();
});

it.each([
  ['unsupported_security', '该证券不受支持'],
  ['provider_error', '数据源出错'],
  ['empty_or_provider_error', '无数据或数据源出错，原因未确定'],
  ['dependency_unavailable', '数据源依赖不可用'],
  ['new_reason', '原因未确认：new_reason'],
])('不可用原因 %s 如实显示', async (reason, expected) => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [], metadata: { quality: 'unavailable', unavailable_reason: reason } } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText(expected)).toBeInTheDocument();
  expect(screen.queryByText(/停牌|实时|全源失败/)).not.toBeInTheDocument();
});

it.each([undefined, { quality: 'future', freshness: 'future' }])('元数据缺失或未知时保守显示', async (metadata) => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'fixture-date', open: 1, high: 1, low: 1, close: 1 }], metadata } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('fixture-date')).toBeInTheDocument();
  expect(screen.getByText('口径未确认')).toBeInTheDocument();
  expect(screen.getByText('时效未知')).toBeInTheDocument();
});

it('成功但降级时保留实际来源与降级原因', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600519', period: 'daily', data: [{ date: 'fixture-date', open: 1, high: 1, low: 1, close: 1 }], metadata: { source: 'backup', quality: 'available', fallback_reason: 'primary:provider_error' } } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByText('backup')).toBeInTheDocument();
  expect(screen.getByText('primary:provider_error')).toBeInTheDocument();
});

it('拒绝返回其他股票的数据', async () => {
  get.mockReset();
  get.mockResolvedValueOnce({ data: { stock_code: '600000', period: 'daily', data: [{ date: 'wrong-stock', open: 1, high: 1, low: 1, close: 1 }] } });
  render(<StockHistoryQuality />);
  fireEvent.click(screen.getByRole('button', { name: '查看日线' }));
  fireEvent.change(screen.getByLabelText('股票代码'), { target: { value: '600519' } });
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('返回的股票代码与查询不一致');
  expect(screen.queryByText('wrong-stock')).not.toBeInTheDocument();
});
