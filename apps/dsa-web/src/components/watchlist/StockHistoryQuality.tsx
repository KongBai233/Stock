import { useId, useRef, useState } from 'react';
import { stocksApi, type DailyHistory } from '../../api/stocks';

const display = (value: string | number | null | undefined) => value == null || value === '' || value === 'unknown' ? '--' : String(value);
const fetchedTime = (value?: string | null) => !value || value === 'unknown' ? '--' : /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}（时区未提供）`;
const reasons: Record<string, string> = {
  empty_or_provider_error: '无数据或数据源出错，原因未确定',
  provider_error: '数据源出错',
  dependency_unavailable: '数据源依赖不可用',
  unsupported_security: '该证券不受支持',
};

export function StockHistoryQuality() {
  const contentId = useId();
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState('');
  const [result, setResult] = useState<DailyHistory | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const sequence = useRef(0);
  const selected = useRef('');

  const query = async () => {
    const target = code.trim();
    if (!/^(00|30|60)\d{4}$/.test(target)) { setError('请输入受支持的沪深普通 A 股代码（00、30、60 开头）'); return; }
    const id = ++sequence.current;
    if (selected.current !== target) setResult(null);
    selected.current = target;
    setError('');
    setLoading(true);
    try {
      const data = await stocksApi.dailyHistory(target);
      if (sequence.current !== id) return;
      if (data.stockCode !== target) { setResult(null); setError('返回的股票代码与查询不一致'); return; }
      setResult(data);
    } catch {
      if (sequence.current === id) setError('本次获取日线失败；如有上次结果，请以原时间为准。');
    } finally {
      if (sequence.current === id) setLoading(false);
    }
  };
  const m = result?.metadata;
  const quality = m?.quality === 'available' && result?.data.length ? '结构检查通过' : m?.quality === 'unavailable' || !result?.data.length ? '不可用' : '口径未确认';
  const freshness = m?.freshness === 'current' ? '当前' : m?.freshness === 'stale' ? '已过期' : '时效未知';
  const reason = m?.unavailableReason ? reasons[m.unavailableReason] ?? `原因未确认：${m.unavailableReason}` : '--';

  return <section className="home-subpanel min-w-0 p-3 text-sm">
    <button type="button" className="font-medium text-primary" aria-expanded={open} aria-controls={contentId} onClick={() => setOpen(!open)}>查看日线</button>
    <div id={contentId} hidden={!open} className="mt-2 space-y-2">{open && <>
      <p className="text-xs text-muted-text">独立行情查询；窗口为最近 30 天，不保证 30 个交易日。</p>
      <form className="flex flex-wrap gap-2" onSubmit={(event) => { event.preventDefault(); void query(); }}>
        <label className="min-w-0 flex-1">股票代码<input aria-label="股票代码" className="w-full rounded border border-subtle bg-base px-2 py-1" value={code} onChange={(event) => {
          const next = event.target.value;
          setCode(next);
          if (next.trim() !== selected.current) {
            sequence.current += 1;
            selected.current = '';
            setResult(null);
            setLoading(false);
            setError('');
          }
        }} /></label>
        <button className="rounded border border-subtle px-2" type="submit">查询日线</button>
      </form>
      <div aria-live="polite">{loading && <p>正在获取日线…</p>}{error && <p role="alert">{error}</p>}</div>
      {result && <div className="space-y-2">
        <h3 className="font-semibold">日线行情：{result.stockCode}{result.stockName ? ` ${result.stockName}` : ''}</h3>
        <dl className="grid grid-cols-2 gap-1 text-xs break-words">
          {Object.entries({ '来源': display(m?.source), '底层源': display(m?.upstreamSource), '版本': display(m?.providerVersion), '数据截至': display(m?.dataAsOf), '获取时间': fetchedTime(m?.fetchedAt), '复权': display(m?.adjustment), '成交量单位': display(m?.volumeUnit), '成交额单位': display(m?.amountUnit), '质量': quality, '时效': freshness, '不可用原因': reason, '降级原因': display(m?.fallbackReason) }).map(([label, value]) => <div key={label}><dt className="text-muted-text">{label}</dt><dd>{value}</dd></div>)}
        </dl>
        {m?.quality === 'unavailable' || !result.data.length ? <p>暂无可用日线</p> : <div className="max-w-full overflow-x-auto"><table className="text-xs whitespace-nowrap"><caption className="sr-only">{result.stockCode} 日线行情</caption><thead><tr>{['日期', '开盘', '最高', '最低', '收盘', '成交量', '成交额', '涨跌幅 %'].map((label) => <th className="px-2 py-1 text-left" key={label}>{label}</th>)}</tr></thead><tbody>{result.data.map((row, index) => <tr key={`${row.date}-${index}`}>{[row.date, row.open, row.high, row.low, row.close, row.volume, row.amount, row.changePercent].map((value, i) => <td className="px-2 py-1" key={i}>{display(value)}</td>)}</tr>)}</tbody></table></div>}
      </div>}
    </>}</div>
  </section>;
}
