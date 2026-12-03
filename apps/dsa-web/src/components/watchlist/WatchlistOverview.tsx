import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { stocksApi, type StockQuote, type WatchlistDetailsItem } from '../../api/stocks';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { getSecurityWorkspacePath } from '../../utils/stockCode';
import { Card } from '../common';

const PAGE_SIZE = 20;
const QUOTE_CONCURRENCY = 4;

export default function WatchlistOverview({ refresh }: { refresh: number }) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [list, setList] = useState<WatchlistDetailsItem[]>();
  const [listError, setListError] = useState(false);
  const [group, setGroup] = useState<string | undefined>();
  const [page, setPage] = useState(0);
  const [draft, setDraft] = useState<WatchlistDetailsItem>();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const savedVersion = useRef(0);
  const [quoteResult, setQuoteResult] = useState<{
    codes: string; refresh: number; rows: Record<string, StockQuote | null>;
  }>();

  useEffect(() => {
    const controller = new AbortController();
    const version = savedVersion.current;
    void stocksApi.watchlistDetails(controller.signal).then((rows) => {
      if (controller.signal.aborted || version !== savedVersion.current) return;
      setList(rows);
      setListError(false);
    }).catch(() => {
      if (!controller.signal.aborted && version === savedVersion.current) setListError(true);
    });
    return () => controller.abort();
  }, [refresh]);

  const groups = [...new Set(list?.flatMap((row) => row.groupName ? [row.groupName] : []))];
  const selectedGroup = group && !groups.includes(group) ? undefined : group;
  const filtered = list?.filter((row) => selectedGroup === undefined || (row.groupName ?? '') === selectedGroup) ?? [];
  const lastPage = Math.max(Math.ceil(filtered.length / PAGE_SIZE) - 1, 0);
  const currentPage = Math.min(lastPage, page);
  const visible = filtered.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);
  const codes = visible.filter((row) => getSecurityWorkspacePath(row.stockCode)).map((row) => row.stockCode).join(',');

  useEffect(() => {
    if (!codes) return;
    const controller = new AbortController();
    const pending = codes.split(',');
    const run = async () => {
      for (let code = pending.shift(); code && !controller.signal.aborted; code = pending.shift()) {
        const quote = await stocksApi.quote(code, controller.signal).catch(() => null);
        const stockCode = code;
        if (controller.signal.aborted) return;
        setQuoteResult((previous) => ({
          codes, refresh,
          rows: {
            ...(previous?.codes === codes && previous.refresh === refresh ? previous.rows : {}),
            [stockCode]: quote && Number.isFinite(quote.price) && quote.price > 0 ? quote : null,
          },
        }));
      }
    };
    for (let index = 0; index < Math.min(QUOTE_CONCURRENCY, pending.length); index += 1) {
      void run();
    }
    return () => controller.abort();
  }, [codes, refresh]);

  const quotes = quoteResult?.codes === codes && quoteResult.refresh === refresh ? quoteResult.rows : undefined;
  const groupsLabel = tr('自选分组', 'Watchlist group');
  const defaultGroup = tr('默认', 'Default');
  const empty = '—';
  const format = new Intl.NumberFormat(language, { maximumFractionDigits: 3 });

  async function saveDetails(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft || saving) return;
    setSaving(true);
    setSaveError(false);
    try {
      const saved = await stocksApi.saveWatchlistDetails(draft);
      savedVersion.current += 1;
      setList((rows) => rows?.map((row) => row.stockCode === saved.stockCode ? saved : row));
      setDraft(undefined);
    } catch {
      setSaveError(true);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card title={tr('自选看盘', 'Watchlist')} className="min-w-0">
      {listError && <p role="alert" className="mb-3 text-sm text-secondary-text">{tr('自选列表加载失败，请刷新重试。', 'Could not load the watchlist. Refresh to retry.')}</p>}
      {!list && !listError && <p role="status" className="text-sm">{tr('正在加载自选', 'Loading watchlist')}</p>}
      {list?.length === 0 && <Link to="/" className="text-sm text-primary">{tr('去分析首页添加自选', 'Add a stock from the analysis home')}</Link>}
      {Boolean(list?.length) && <>
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <label htmlFor="overview-watchlist-group" className="text-sm">{groupsLabel}</label>
          <select id="overview-watchlist-group" className="input-surface rounded-lg px-2 py-1 text-sm"
            value={selectedGroup === undefined ? '-1' : selectedGroup === '' ? '0' : String(groups.indexOf(selectedGroup) + 1)}
            onChange={(event) => {
              const index = Number(event.target.value);
              setGroup(index === 0 ? '' : groups[index - 1]);
              setPage(0);
            }}>
            <option value="-1">{tr('全部', 'All')}</option>
            <option value="0">{defaultGroup}</option>
            {groups.map((name, index) => <option key={name} value={index + 1}>{name}</option>)}
          </select>
        </div>
        {draft && <form onSubmit={(event) => void saveDetails(event)}
          className="mb-4 flex flex-wrap items-end gap-3 rounded-lg border border-border p-3">
          <span className="py-2 text-sm font-medium">{draft.stockCode}</span>
          <label className="grid gap-1 text-sm">{tr('分组名称', 'Group name')}
            <input className="input-surface rounded-lg px-2 py-1" maxLength={40} placeholder={defaultGroup}
              list="overview-watchlist-groups" disabled={saving}
              value={draft.groupName ?? ''} onChange={(event) => setDraft({ ...draft, groupName: event.target.value })} />
            <datalist id="overview-watchlist-groups">{groups.map((name) => <option key={name} value={name} />)}</datalist>
          </label>
          <label className="grid min-w-0 grow gap-1 text-sm">{tr('备注', 'Note')}
            <input className="input-surface rounded-lg px-2 py-1" maxLength={240} disabled={saving}
              value={draft.note} onChange={(event) => setDraft({ ...draft, note: event.target.value })} />
          </label>
          <button type="submit" className="btn-primary" disabled={saving}>{tr('保存', 'Save')}</button>
          <button type="button" className="btn-secondary" disabled={saving} onClick={() => setDraft(undefined)}>{tr('取消', 'Cancel')}</button>
          {saveError && <p role="alert" className="w-full text-sm">{tr('保存失败，请刷新自选后重试。', 'Could not save. Refresh the watchlist and retry.')}</p>}
        </form>}
        {visible.length ? <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-secondary-text">
              <tr>{[
                tr('标的', 'Symbol'), tr('分组', 'Group'), tr('最新价', 'Price'), tr('涨跌幅', 'Change'),
                tr('行情时间（东八区）', 'Quote time (UTC+8)'), tr('备注', 'Note'), tr('操作', 'Actions'),
              ].map((label) => <th key={label} scope="col" className="whitespace-nowrap px-2 py-2 font-medium">{label}</th>)}</tr>
            </thead>
            <tbody>
              {visible.map((row) => {
                const path = getSecurityWorkspacePath(row.stockCode);
                const quote = quotes?.[row.stockCode];
                const label = [row.stockCode, quote?.stockName].filter(Boolean).join(' · ');
                const rawTime = quote?.providerTimestamp;
                const date = rawTime ? new Date(rawTime) : undefined;
                const quoteTime = date && Number.isFinite(date.getTime())
                  ? new Intl.DateTimeFormat(language, { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' }).format(date)
                  : null;
                const change = quote?.changePercent;
                return <tr className="border-t border-border align-top" key={row.stockCode}>
                  <th scope="row" className="min-w-28 px-2 py-2 font-medium">
                    {path ? <Link className="text-primary hover:underline" to={path}>{label}</Link> : label}
                  </th>
                  <td className="min-w-20 break-words px-2 py-2">{row.groupName ?? defaultGroup}</td>
                  <td className="whitespace-nowrap px-2 py-2 tabular-nums">{quote ? format.format(quote.price) : empty}</td>
                  <td className="whitespace-nowrap px-2 py-2 tabular-nums">
                    {change != null && Number.isFinite(change) ? `${change > 0 ? '+' : ''}${format.format(change)}%` : empty}
                  </td>
                  <td className="min-w-32 whitespace-nowrap px-2 py-2 text-secondary-text" title={quote?.source ?? undefined}>
                    {!path ? tr('暂不覆盖', 'Outside coverage')
                      : quote === undefined ? tr('读取中', 'Loading')
                      : quote === null ? tr('行情不可用', 'Quote unavailable')
                      : <>{quoteTime ?? empty}
                        {quote.isStale && <span className="ml-2 text-amber-500">{tr('已过期', 'Stale')}</span>}
                        {(!quoteTime || quote.isStale == null) && <span className="ml-2">{tr('时效未知', 'Freshness unknown')}</span>}</>}
                  </td>
                  <td className="min-w-24 max-w-64 break-words px-2 py-2">{row.note || empty}</td>
                  <td className="whitespace-nowrap px-2 py-2">
                    <button type="button" className="text-primary hover:underline" disabled={saving}
                      aria-label={tr(`编辑 ${row.stockCode}`, `Edit ${row.stockCode}`)}
                      onClick={() => { setDraft(row); setSaveError(false); }}>{tr('编辑', 'Edit')}</button>
                  </td>
                </tr>;
              })}
            </tbody>
          </table>
        </div> : <p className="text-sm text-secondary-text">{tr('该分组暂无自选。', 'No stocks in this group.')}</p>}
        {lastPage > 0 && <div className="mt-3 flex items-center gap-3 text-sm">
          <button type="button" className="btn-secondary" disabled={currentPage === 0}
            onClick={() => setPage(currentPage - 1)}>{tr('上一页', 'Previous')}</button>
          <span>{currentPage + 1} / {lastPage + 1}</span>
          <button type="button" className="btn-secondary" disabled={currentPage === lastPage}
            onClick={() => setPage(currentPage + 1)}>{tr('下一页', 'Next')}</button>
        </div>}
      </>}
    </Card>
  );
}
