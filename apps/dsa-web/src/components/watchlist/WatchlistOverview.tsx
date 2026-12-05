import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown, Plus, Search, Sparkles, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { analysisApi, DuplicateTaskError } from '../../api/analysis';
import { toApiErrorMessage } from '../../api/error';
import { stocksApi, type StockQuote, type WatchlistDetailsItem } from '../../api/stocks';
import { systemConfigApi } from '../../api/systemConfig';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { getSecurityWorkspacePath, includesStockCode, normalizeHoldingKey, type WatchlistHoldingInfo } from '../../utils/stockCode';
import { Card } from '../common';

const PAGE_SIZE = 20;
const QUOTE_CONCURRENCY = 4;

type SortField = 'price' | 'change' | 'group';
type SortDirection = 'asc' | 'desc';

export type { WatchlistHoldingInfo };

function normalizeQuickAddCode(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (/^\d{6}$/.test(trimmed)) return trimmed;
  const hkMatch = trimmed.match(/^(?:hk)?(\d{1,5})$/i);
  if (hkMatch) {
    return `hk${hkMatch[1].padStart(5, '0')}`;
  }
  const prefixMatch = trimmed.match(/^(sh|sz)(\d{6})$/i);
  if (prefixMatch) {
    return `${prefixMatch[1].toUpperCase()}${prefixMatch[2]}`;
  }
  return null;
}

export default function WatchlistOverview({
  refresh,
  quoteRefresh = 0,
  holdingsByCode,
}: {
  refresh: number;
  quoteRefresh?: number;
  holdingsByCode?: Record<string, WatchlistHoldingInfo>;
}) {
  const { language } = useUiLanguage();
  const tr = (zh: string, en: string) => language === 'zh' ? zh : en;
  const [list, setList] = useState<WatchlistDetailsItem[]>();
  const [listError, setListError] = useState(false);
  const [localRefresh, setLocalRefresh] = useState(0);
  const [group, setGroup] = useState<string | undefined>();
  const [holdingsOnly, setHoldingsOnly] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [sortState, setSortState] = useState<{ field: SortField; direction: SortDirection } | null>(null);
  const [page, setPage] = useState(0);
  const [draft, setDraft] = useState<WatchlistDetailsItem>();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const savedVersion = useRef(0);
  const [quoteResult, setQuoteResult] = useState<{
    codes: string; refresh: number; rows: Record<string, StockQuote | null>;
  }>();

  // Quick add state
  const [addOpen, setAddOpen] = useState(false);
  const [addCode, setAddCode] = useState('');
  const [addGroup, setAddGroup] = useState('');
  const [addNote, setAddNote] = useState('');
  const [adding, setAdding] = useState(false);
  const [addFeedback, setAddFeedback] = useState<{ tone: 'success' | 'error'; message: string } | null>(null);

  // Batch analyze state
  const [analyzeConfirmOpen, setAnalyzeConfirmOpen] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [analyzeFeedback, setAnalyzeFeedback] = useState<{
    tone: 'success' | 'error';
    message: string;
    showHomeLink?: boolean;
  } | null>(null);

  const effectiveRefresh = refresh + localRefresh;
  const effectiveQuoteRefresh = effectiveRefresh + quoteRefresh;

  const loadWatchlist = useCallback(async (signal?: AbortSignal) => {
    const version = savedVersion.current;
    try {
      const rows = await stocksApi.watchlistDetails(signal);
      if (signal?.aborted || version !== savedVersion.current) return;
      setList(rows);
      setListError(false);
    } catch {
      if (!signal?.aborted && version === savedVersion.current) setListError(true);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadWatchlist(controller.signal);
    return () => controller.abort();
  }, [effectiveRefresh, loadWatchlist]);

  const groups = useMemo(
    () => [...new Set(list?.flatMap((row) => row.groupName ? [row.groupName] : []) ?? [])],
    [list],
  );
  const selectedGroup = group && !groups.includes(group) ? undefined : group;

  const getHolding = useCallback(
    (stockCode: string): WatchlistHoldingInfo | undefined => {
      if (!holdingsByCode) return undefined;
      return holdingsByCode[normalizeHoldingKey(stockCode)];
    },
    [holdingsByCode],
  );

  const groupCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    let defaultCount = 0;
    let holdingsCount = 0;
    for (const row of list ?? []) {
      if (row.groupName) {
        counts[row.groupName] = (counts[row.groupName] ?? 0) + 1;
      } else {
        defaultCount += 1;
      }
      const h = getHolding(row.stockCode);
      if (h && (h.realQuantity > 0 || h.paperQuantity > 0)) {
        holdingsCount += 1;
      }
    }
    return { total: list?.length ?? 0, defaultCount, holdingsCount, byGroup: counts };
  }, [getHolding, list]);

  // Keep loaded quotes indexed by code across filter/sort/silent-refresh changes
  const allLoadedQuotes = useMemo(() => quoteResult?.rows ?? {}, [quoteResult]);

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const filtered = useMemo(() => {
    const base = list?.filter((row) => {
      if (selectedGroup !== undefined && (row.groupName ?? '') !== selectedGroup) {
        return false;
      }
      if (holdingsOnly) {
        const h = getHolding(row.stockCode);
        if (!h || (h.realQuantity <= 0 && h.paperQuantity <= 0)) return false;
      }
      return true;
    }) ?? [];
    if (!normalizedQuery) return base;
    return base.filter((row) => {
      const quote = allLoadedQuotes[row.stockCode];
      return (
        row.stockCode.toLowerCase().includes(normalizedQuery)
        || (quote?.stockName?.toLowerCase().includes(normalizedQuery) ?? false)
        || (row.note?.toLowerCase().includes(normalizedQuery) ?? false)
        || (row.groupName?.toLowerCase().includes(normalizedQuery) ?? false)
      );
    });
  }, [allLoadedQuotes, getHolding, holdingsOnly, list, normalizedQuery, selectedGroup]);

  const defaultGroup = tr('默认', 'Default');

  const sorted = useMemo(() => {
    if (!sortState) return filtered;
    const { field, direction } = sortState;
    const factor = direction === 'asc' ? 1 : -1;
    return [...filtered].sort((a, b) => {
      if (field === 'group') {
        const ga = a.groupName ?? defaultGroup;
        const gb = b.groupName ?? defaultGroup;
        return ga.localeCompare(gb, language) * factor;
      }
      const qa = allLoadedQuotes[a.stockCode];
      const qb = allLoadedQuotes[b.stockCode];
      const va = field === 'price' ? qa?.price : qa?.changePercent;
      const vb = field === 'price' ? qb?.price : qb?.changePercent;
      const validA = va != null && Number.isFinite(va);
      const validB = vb != null && Number.isFinite(vb);
      if (!validA && !validB) return 0;
      if (!validA) return 1;
      if (!validB) return -1;
      return ((va as number) - (vb as number)) * factor;
    });
  }, [allLoadedQuotes, defaultGroup, filtered, language, sortState]);

  const lastPage = Math.max(Math.ceil(sorted.length / PAGE_SIZE) - 1, 0);
  const currentPage = Math.min(lastPage, page);
  const visible = sorted.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);
  const codes = visible.filter((row) => getSecurityWorkspacePath(row.stockCode)).map((row) => row.stockCode).join(',');

  useEffect(() => {
    if (!codes) return;
    const controller = new AbortController();
    const pending = codes.split(',');

    const fetchWithFallback = async () => {
      if (typeof stocksApi.quotesBatch === 'function') {
        try {
          const batch = await stocksApi.quotesBatch(pending, {
            forceRefresh: quoteRefresh > 0,
            signal: controller.signal,
          });
          if (controller.signal.aborted) return;
          if (batch && typeof batch.quotes === 'object') {
            const nextRows: Record<string, StockQuote | null> = {};
            for (const code of pending) {
              const quote = batch.quotes[code];
              nextRows[code] = quote && Number.isFinite(quote.price) && quote.price > 0 ? quote : null;
            }
            setQuoteResult((previous) => ({
              codes,
              refresh: effectiveQuoteRefresh,
              rows: {
                ...(previous?.rows ?? {}),
                ...nextRows,
              },
            }));
            return;
          }
        } catch {
          if (controller.signal.aborted) return;
          // Fall back to per-symbol quote requests if batch endpoint is unavailable or unmocked
        }
      }

      const queue = [...pending];
      const run = async () => {
        for (let code = queue.shift(); code && !controller.signal.aborted; code = queue.shift()) {
          const quote = await stocksApi.quote(code, controller.signal).catch(() => null);
          const stockCode = code;
          if (controller.signal.aborted) return;
          setQuoteResult((previous) => ({
            codes,
            refresh: effectiveQuoteRefresh,
            rows: {
              ...(previous?.rows ?? {}),
              [stockCode]: quote && Number.isFinite(quote.price) && quote.price > 0 ? quote : null,
            },
          }));
        }
      };
      for (let index = 0; index < Math.min(QUOTE_CONCURRENCY, queue.length); index += 1) {
        void run();
      }
    };

    void fetchWithFallback();
    return () => controller.abort();
  }, [codes, effectiveQuoteRefresh, quoteRefresh]);

  const quotes = quoteResult?.rows;
  const groupsLabel = tr('自选分组', 'Watchlist group');
  const empty = '—';

  const formatPrice = (price: number) => {
    const decimals = price < 10 ? 3 : 2;
    return new Intl.NumberFormat(language, {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(price);
  };

  const formatChange = (change: number) => {
    const formatted = new Intl.NumberFormat(language, {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(change);
    return `${change > 0 ? '+' : ''}${formatted}%`;
  };

  const marketBreadth = useMemo(() => {
    let up = 0;
    let flat = 0;
    let down = 0;
    let topGainer: { code: string; name?: string; change: number } | null = null;
    let topLoser: { code: string; name?: string; change: number } | null = null;

    for (const row of filtered) {
      const quote = allLoadedQuotes[row.stockCode];
      if (!quote || quote.changePercent == null || !Number.isFinite(quote.changePercent)) continue;
      const change = quote.changePercent;
      if (change > 0) up += 1;
      else if (change < 0) down += 1;
      else flat += 1;

      if (!topGainer || change > topGainer.change) {
        topGainer = { code: row.stockCode, name: quote.stockName ?? undefined, change };
      }
      if (!topLoser || change < topLoser.change) {
        topLoser = { code: row.stockCode, name: quote.stockName ?? undefined, change };
      }
    }

    const loaded = up + flat + down;
    return { total: filtered.length, loaded, up, flat, down, topGainer, topLoser };
  }, [allLoadedQuotes, filtered]);

  function toggleSort(field: SortField) {
    setPage(0);
    setSortState((prev) => {
      if (!prev || prev.field !== field) return { field, direction: 'asc' };
      if (prev.direction === 'asc') return { field, direction: 'desc' };
      return null;
    });
  }

  function renderSortIcon(field: SortField) {
    if (!sortState || sortState.field !== field) {
      return <ArrowUpDown className="h-3.5 w-3.5 opacity-45" aria-hidden="true" />;
    }
    return sortState.direction === 'asc'
      ? <ArrowUp className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
      : <ArrowDown className="h-3.5 w-3.5 text-primary" aria-hidden="true" />;
  }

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

  async function handleQuickAdd(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (adding) return;
    const normalized = normalizeQuickAddCode(addCode);
    if (!normalized) {
      setAddFeedback({
        tone: 'error',
        message: tr('请输入有效的 6 位 A 股/ETF 代码或 5 位港股代码（可带 hk 前缀）。', 'Enter a valid 6-digit A-share/ETF or 5-digit HK code.'),
      });
      return;
    }

    if (list && includesStockCode(list.map((row) => row.stockCode), normalized)) {
      setAddFeedback({
        tone: 'error',
        message: tr(`${normalized} 已在自选列表中。`, `${normalized} is already in your watchlist.`),
      });
      return;
    }

    setAdding(true);
    setAddFeedback(null);
    try {
      const updatedCodes = await systemConfigApi.addToWatchlist(normalized);
      const savedCode = updatedCodes.find((code) => includesStockCode([code], normalized)) ?? normalized;
      const trimmedGroup = addGroup.trim();
      const trimmedNote = addNote.trim();
      if (trimmedGroup || trimmedNote) {
        await stocksApi.saveWatchlistDetails({
          stockCode: savedCode,
          groupName: trimmedGroup || null,
          note: trimmedNote,
        });
      }
      savedVersion.current += 1;
      setLocalRefresh((prev) => prev + 1);
      setAddCode('');
      setAddGroup('');
      setAddNote('');
      setAddOpen(false);
      setAddFeedback({
        tone: 'success',
        message: tr(`已将 ${savedCode} 加入自选。`, `Added ${savedCode} to watchlist.`),
      });
    } catch (error) {
      setAddFeedback({
        tone: 'error',
        message: toApiErrorMessage(error, tr('添加自选失败，请检查代码后重试。', 'Failed to add to watchlist.')),
      });
    } finally {
      setAdding(false);
    }
  }

  async function handleBatchAnalyze() {
    if (analyzing || filtered.length === 0) return;
    setAnalyzing(true);
    setAnalyzeFeedback(null);
    try {
      const response = await analysisApi.analyzeAsync({
        stockCodes: filtered.map((row) => row.stockCode),
      });
      const acceptedCount = 'accepted' in response ? response.accepted.length : 1;
      const duplicateCount = 'duplicates' in response ? response.duplicates.length : 0;
      const summary = duplicateCount > 0
        ? tr(
            `已提交 ${acceptedCount} 只分析任务，跳过 ${duplicateCount} 只重复任务。`,
            `Submitted ${acceptedCount} analysis tasks (${duplicateCount} duplicate skipped).`,
          )
        : tr(
            `已提交 ${acceptedCount} 只分析任务。`,
            `Submitted ${acceptedCount} analysis tasks.`,
          );
      setAnalyzeConfirmOpen(false);
      setAnalyzeFeedback({
        tone: 'success',
        message: summary,
        showHomeLink: true,
      });
    } catch (error) {
      if (error instanceof DuplicateTaskError) {
        setAnalyzeFeedback({
          tone: 'error',
          message: tr('所选标的存在进行中的分析任务，请稍后再试。', 'Analysis task already in progress for selected symbols.'),
        });
      } else {
        setAnalyzeFeedback({
          tone: 'error',
          message: toApiErrorMessage(error, tr('提交批量分析失败，请稍后重试。', 'Failed to submit batch analysis.')),
        });
      }
    } finally {
      setAnalyzing(false);
    }
  }

  return (
    <Card className="min-w-0">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-lg font-semibold text-foreground">{tr('自选看盘', 'Watchlist')}</h3>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => { setAddOpen((prev) => !prev); setAddFeedback(null); }}
            className="btn-secondary inline-flex items-center gap-1.5 px-2.5 py-1 text-xs"
            aria-expanded={addOpen}
          >
            <Plus className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{tr('添加自选', 'Add stock')}</span>
          </button>
          <button
            type="button"
            disabled={filtered.length === 0 || analyzing}
            onClick={() => { setAnalyzeConfirmOpen((prev) => !prev); setAnalyzeFeedback(null); }}
            className="btn-secondary inline-flex items-center gap-1.5 px-2.5 py-1 text-xs"
            aria-expanded={analyzeConfirmOpen}
          >
            <Sparkles className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
            <span>{tr(`分析当前组 (${filtered.length})`, `Analyze group (${filtered.length})`)}</span>
          </button>
        </div>
      </div>

      {addOpen ? (
        <form
          onSubmit={(event) => void handleQuickAdd(event)}
          className="mb-3 flex flex-wrap items-end gap-2.5 rounded-xl border border-border/80 bg-muted/30 p-3"
        >
          <label className="grid gap-1 text-xs font-medium text-secondary-text">
            {tr('股票代码', 'Stock code')}
            <input
              type="text"
              required
              disabled={adding}
              value={addCode}
              onChange={(event) => setAddCode(event.target.value)}
              placeholder={tr('如 600519 / 512480 / hk00700', 'e.g. 600519 / hk00700')}
              className="input-surface w-44 rounded-lg px-2.5 py-1.5 text-sm text-foreground"
            />
          </label>
          <label className="grid gap-1 text-xs font-medium text-secondary-text">
            {tr('分组名称（可选）', 'Group (optional)')}
            <input
              type="text"
              maxLength={40}
              disabled={adding}
              list="overview-watchlist-groups"
              value={addGroup}
              onChange={(event) => setAddGroup(event.target.value)}
              placeholder={defaultGroup}
              className="input-surface w-36 rounded-lg px-2.5 py-1.5 text-sm text-foreground"
            />
          </label>
          <label className="grid min-w-0 grow gap-1 text-xs font-medium text-secondary-text">
            {tr('备注（可选）', 'Note (optional)')}
            <input
              type="text"
              maxLength={240}
              disabled={adding}
              value={addNote}
              onChange={(event) => setAddNote(event.target.value)}
              placeholder={tr('观察理由或关注点', 'Watch reason')}
              className="input-surface rounded-lg px-2.5 py-1.5 text-sm text-foreground"
            />
          </label>
          <div className="flex items-center gap-2">
            <button type="submit" className="btn-primary text-xs" disabled={adding}>
              {adding ? tr('添加中…', 'Adding...') : tr('确认添加', 'Confirm add')}
            </button>
            <button type="button" className="btn-secondary text-xs" disabled={adding} onClick={() => setAddOpen(false)}>
              {tr('取消', 'Cancel')}
            </button>
          </div>
        </form>
      ) : null}

      {addFeedback ? (
        <p
          role={addFeedback.tone === 'error' ? 'alert' : 'status'}
          className={`mb-3 rounded-lg border px-3 py-2 text-xs ${
            addFeedback.tone === 'error'
              ? 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300'
              : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
          }`}
        >
          {addFeedback.message}
        </p>
      ) : null}

      {analyzeConfirmOpen ? (
        <div
          role="region"
          aria-label={tr('确认批量分析', 'Confirm batch analysis')}
          className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/30 bg-primary/5 px-3 py-2.5 text-xs"
        >
          <span className="text-foreground">
            {tr(
              `将为当前筛选的 ${filtered.length} 只标的提交异步 AI 分析任务，确认继续吗？`,
              `Submit async AI analysis for ${filtered.length} filtered symbols?`,
            )}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="btn-primary text-xs"
              disabled={analyzing || filtered.length === 0}
              onClick={() => void handleBatchAnalyze()}
            >
              {analyzing ? tr('提交中…', 'Submitting...') : tr('确认提交', 'Confirm submit')}
            </button>
            <button
              type="button"
              className="btn-secondary text-xs"
              disabled={analyzing}
              onClick={() => setAnalyzeConfirmOpen(false)}
            >
              {tr('取消', 'Cancel')}
            </button>
          </div>
        </div>
      ) : null}

      {analyzeFeedback ? (
        <p
          role={analyzeFeedback.tone === 'error' ? 'alert' : 'status'}
          className={`mb-3 rounded-lg border px-3 py-2 text-xs ${
            analyzeFeedback.tone === 'error'
              ? 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300'
              : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
          }`}
        >
          <span>{analyzeFeedback.message}</span>
          {analyzeFeedback.showHomeLink ? (
            <Link to="/" className="ml-2 font-medium text-primary underline">
              {tr('前往首页查看进度', 'View progress on Home')}
            </Link>
          ) : null}
        </p>
      ) : null}

      {listError && <p role="alert" className="mb-3 text-sm text-secondary-text">{tr('自选列表加载失败，请刷新重试。', 'Could not load the watchlist. Refresh to retry.')}</p>}
      {!list && !listError && <p role="status" className="text-sm">{tr('正在加载自选', 'Loading watchlist')}</p>}
      {list?.length === 0 && <Link to="/" className="text-sm text-primary">{tr('去分析首页添加自选', 'Add a stock from the analysis home')}</Link>}
      {Boolean(list?.length) && <>
        <div className="mb-3 flex flex-col gap-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor="overview-watchlist-group" className="text-xs font-medium text-secondary-text">{groupsLabel}</label>
              <select id="overview-watchlist-group" className="input-surface h-8 rounded-xl px-2.5 text-xs"
                value={selectedGroup === undefined ? '-1' : selectedGroup === '' ? '0' : String(groups.indexOf(selectedGroup) + 1)}
                onChange={(event) => {
                  const index = Number(event.target.value);
                  setGroup(index === -1 ? undefined : index === 0 ? '' : groups[index - 1]);
                  setPage(0);
                }}>
                <option value="-1">{tr('全部', 'All')}</option>
                <option value="0">{defaultGroup}</option>
                {groups.map((name, index) => <option key={name} value={index + 1}>{name}</option>)}
              </select>
            </div>

            <div className="relative min-w-[180px] flex-1 sm:max-w-xs">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-secondary-text" aria-hidden="true" />
              <input
                type="search"
                value={searchQuery}
                onChange={(event) => { setSearchQuery(event.target.value); setPage(0); }}
                placeholder={tr('搜索代码 / 名称 / 备注…', 'Search code / name / note...')}
                aria-label={tr('筛选自选标的', 'Filter watchlist')}
                className="input-surface h-8 w-full rounded-xl pl-8 pr-7 text-xs"
              />
              {searchQuery ? (
                <button
                  type="button"
                  onClick={() => { setSearchQuery(''); setPage(0); }}
                  aria-label={tr('清空搜索', 'Clear search')}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-secondary-text hover:text-foreground"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              ) : null}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={tr('分组快速切换', 'Quick group filter')}>
            <button
              type="button"
              onClick={() => { setGroup(undefined); setPage(0); }}
              className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                selectedGroup === undefined
                  ? 'bg-primary text-primary-foreground shadow-sm'
                  : 'border border-border/50 bg-transparent text-secondary-text hover:border-border hover:bg-hover hover:text-foreground'
              }`}
            >
              {tr('全部', 'All')} <span className="ml-0.5 tabular-nums opacity-80">{groupCounts.total}</span>
            </button>
            {groupCounts.defaultCount > 0 ? (
              <button
                type="button"
                onClick={() => { setGroup(''); setPage(0); }}
                className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  selectedGroup === ''
                    ? 'bg-primary text-primary-foreground shadow-sm'
                    : 'border border-border/50 bg-transparent text-secondary-text hover:border-border hover:bg-hover hover:text-foreground'
                }`}
              >
                {defaultGroup} <span className="ml-0.5 tabular-nums opacity-80">{groupCounts.defaultCount}</span>
              </button>
            ) : null}
            {groups.map((name) => (
              <button
                key={name}
                type="button"
                onClick={() => { setGroup(name); setPage(0); }}
                className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  selectedGroup === name
                    ? 'bg-primary text-primary-foreground shadow-sm'
                    : 'border border-border/50 bg-transparent text-secondary-text hover:border-border hover:bg-hover hover:text-foreground'
                }`}
              >
                {name} <span className="ml-0.5 tabular-nums opacity-80">{groupCounts.byGroup[name] ?? 0}</span>
              </button>
            ))}
            {holdingsByCode ? (
              <button
                type="button"
                aria-pressed={holdingsOnly}
                onClick={() => { setHoldingsOnly((prev) => !prev); setPage(0); }}
                className={`ml-auto rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  holdingsOnly
                    ? 'bg-amber-500/20 text-amber-800 ring-1 ring-amber-500/40 dark:text-amber-300'
                    : 'border border-border/50 bg-transparent text-secondary-text hover:border-border hover:bg-hover hover:text-foreground'
                }`}
              >
                {tr('仅看持仓', 'Holdings only')} <span className="ml-0.5 tabular-nums opacity-80">{groupCounts.holdingsCount}</span>
              </button>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/50 bg-elevated/40 px-3.5 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-3">
              <span className="font-medium text-foreground tabular-nums">
                {tr(`标的 ${marketBreadth.total}`, `${marketBreadth.total} symbols`)}
              </span>
              {marketBreadth.loaded > 0 ? (
                <>
                  <div className="flex items-center gap-2 tabular-nums">
                    <span className="text-rose-700 dark:text-rose-300">{tr(`涨 ${marketBreadth.up}`, `Up ${marketBreadth.up}`)}</span>
                    <span className="text-secondary-text">{tr(`平 ${marketBreadth.flat}`, `Flat ${marketBreadth.flat}`)}</span>
                    <span className="text-emerald-700 dark:text-emerald-300">{tr(`跌 ${marketBreadth.down}`, `Down ${marketBreadth.down}`)}</span>
                  </div>
                  <div className="flex h-1.5 w-20 overflow-hidden rounded-full bg-muted" aria-hidden="true">
                    <div
                      className="bg-rose-500 transition-all"
                      style={{ width: `${(marketBreadth.up / marketBreadth.loaded) * 100}%` }}
                    />
                    <div
                      className="bg-slate-400/70 transition-all"
                      style={{ width: `${(marketBreadth.flat / marketBreadth.loaded) * 100}%` }}
                    />
                    <div
                      className="bg-emerald-500 transition-all"
                      style={{ width: `${(marketBreadth.down / marketBreadth.loaded) * 100}%` }}
                    />
                  </div>
                </>
              ) : (
                <span className="text-secondary-text">{tr('行情统计加载中…', 'Loading breadth...')}</span>
              )}
            </div>
            {marketBreadth.loaded > 0 && (marketBreadth.topGainer || marketBreadth.topLoser) ? (
              <div className="flex flex-wrap items-center gap-3 tabular-nums">
                {marketBreadth.topGainer && marketBreadth.topGainer.change > 0 ? (
                  <span className="text-secondary-text">
                    {tr('领涨', 'Top')}:{' '}
                    <span className="font-medium text-rose-700 dark:text-rose-300">
                      {marketBreadth.topGainer.name || marketBreadth.topGainer.code} {formatChange(marketBreadth.topGainer.change)}
                    </span>
                  </span>
                ) : null}
                {marketBreadth.topLoser && marketBreadth.topLoser.change < 0 ? (
                  <span className="text-secondary-text">
                    {tr('领跌', 'Lag')}:{' '}
                    <span className="font-medium text-emerald-700 dark:text-emerald-300">
                      {marketBreadth.topLoser.name || marketBreadth.topLoser.code} {formatChange(marketBreadth.topLoser.change)}
                    </span>
                  </span>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>

        <datalist id="overview-watchlist-groups">{groups.map((name) => <option key={name} value={name} />)}</datalist>

        {draft && <form onSubmit={(event) => void saveDetails(event)}
          className="mb-4 flex flex-wrap items-end gap-2.5 rounded-xl border border-border/80 bg-muted/30 p-3">
          <span className="rounded-md bg-card px-2 py-1.5 font-mono text-xs font-semibold text-foreground">{draft.stockCode}</span>
          <label className="grid gap-1 text-xs font-medium text-secondary-text">{tr('分组名称', 'Group name')}
            <input className="input-surface rounded-lg px-2.5 py-1.5 text-sm text-foreground" maxLength={40} placeholder={defaultGroup}
              list="overview-watchlist-groups" disabled={saving}
              value={draft.groupName ?? ''} onChange={(event) => setDraft({ ...draft, groupName: event.target.value })} />
          </label>
          <label className="grid min-w-0 grow gap-1 text-xs font-medium text-secondary-text">{tr('备注', 'Note')}
            <input className="input-surface rounded-lg px-2.5 py-1.5 text-sm text-foreground" maxLength={240} disabled={saving}
              value={draft.note} onChange={(event) => setDraft({ ...draft, note: event.target.value })} />
          </label>
          <div className="flex items-center gap-2">
            <button type="submit" className="btn-primary text-xs" disabled={saving}>{tr('保存', 'Save')}</button>
            <button type="button" className="btn-secondary text-xs" disabled={saving} onClick={() => setDraft(undefined)}>{tr('取消', 'Cancel')}</button>
          </div>
          {saveError && <p role="alert" className="w-full text-xs text-rose-700 dark:text-rose-300">{tr('保存失败，请刷新自选后重试。', 'Could not save. Refresh the watchlist and retry.')}</p>}
        </form>}

        {visible.length ? <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-border/60 bg-elevated/30 text-xs text-secondary-text">
              <tr>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 font-medium">{tr('标的', 'Symbol')}</th>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 font-medium">
                  <button type="button" onClick={() => toggleSort('group')} className="inline-flex items-center gap-1 hover:text-foreground">
                    <span>{tr('分组', 'Group')}</span>
                    {renderSortIcon('group')}
                  </button>
                </th>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 text-right font-medium">
                  <button type="button" onClick={() => toggleSort('price')} className="inline-flex items-center justify-end gap-1 hover:text-foreground">
                    <span>{tr('最新价', 'Price')}</span>
                    {renderSortIcon('price')}
                  </button>
                </th>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 text-right font-medium">
                  <button type="button" onClick={() => toggleSort('change')} className="inline-flex items-center justify-end gap-1 hover:text-foreground">
                    <span>{tr('涨跌幅', 'Change')}</span>
                    {renderSortIcon('change')}
                  </button>
                </th>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 font-medium">{tr('行情时间（东八区）', 'Quote time (UTC+8)')}</th>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 font-medium">{tr('备注', 'Note')}</th>
                <th scope="col" className="whitespace-nowrap px-2 py-2.5 text-right font-medium">{tr('操作', 'Actions')}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => {
                const path = getSecurityWorkspacePath(row.stockCode);
                const quote = quotes?.[row.stockCode];
                const holding = getHolding(row.stockCode);
                const rawTime = quote?.providerTimestamp;
                const date = rawTime ? new Date(rawTime) : undefined;
                const quoteTime = date && Number.isFinite(date.getTime())
                  ? new Intl.DateTimeFormat(language, { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' }).format(date)
                  : null;
                const change = quote?.changePercent;
                const hasValidChange = change != null && Number.isFinite(change);
                const changeTone = !hasValidChange
                  ? ''
                  : change > 0
                    ? 'bg-rose-500/10 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300'
                    : change < 0
                      ? 'bg-emerald-500/10 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
                      : 'bg-muted/70 text-secondary-text';

                const renderHoldingBadges = () => {
                  if (!holding) return null;
                  const badges = [];
                  if (holding.realQuantity > 0) {
                    const pnl = holding.realPnlPct;
                    const pnlClass = pnl == null ? '' : pnl > 0 ? 'text-rose-700 dark:text-rose-300' : pnl < 0 ? 'text-emerald-700 dark:text-emerald-300' : '';
                    badges.push(
                      <span
                        key="real"
                        aria-label={tr(`实盘持仓 ${holding.realQuantity} 股`, `Real position: ${holding.realQuantity}`)}
                        className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary tabular-nums"
                      >
                        <span>{tr('持仓', 'Held')}</span>
                        {pnl != null && Number.isFinite(pnl) ? (
                          <span className={pnlClass}>{formatChange(pnl)}</span>
                        ) : null}
                      </span>,
                    );
                  }
                  if (holding.paperQuantity > 0) {
                    const pnl = holding.paperPnlPct;
                    const pnlClass = pnl == null ? '' : pnl > 0 ? 'text-rose-700 dark:text-rose-300' : pnl < 0 ? 'text-emerald-700 dark:text-emerald-300' : '';
                    badges.push(
                      <span
                        key="paper"
                        aria-label={tr(`模拟持仓 ${holding.paperQuantity} 股`, `Paper position: ${holding.paperQuantity}`)}
                        className="inline-flex items-center gap-1 rounded-full bg-amber-500/12 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 dark:text-amber-300 tabular-nums"
                      >
                        <span>{tr('模拟仓', 'Paper')}</span>
                        {pnl != null && Number.isFinite(pnl) ? (
                          <span className={pnlClass}>{formatChange(pnl)}</span>
                        ) : null}
                      </span>,
                    );
                  }
                  return badges.length > 0 ? <span className="mt-0.5 flex flex-wrap items-center gap-1">{badges}</span> : null;
                };

                return <tr className="border-t border-border/40 align-middle transition-colors hover:bg-primary/5" key={row.stockCode}>
                  <th scope="row" className="min-w-28 px-2 py-2.5 font-medium">
                    <div className="flex flex-col items-start">
                      {path ? (
                        <Link className="group inline-flex flex-col gap-0.5 text-primary hover:underline" to={path}>
                          {quote?.stockName ? (
                            <>
                              <span className="font-medium text-foreground group-hover:text-primary">{quote.stockName}</span>
                              <span className="font-mono text-[11px] font-normal text-secondary-text">{row.stockCode}</span>
                            </>
                          ) : (
                            <span>{row.stockCode}</span>
                          )}
                        </Link>
                      ) : (
                        <span className="inline-flex flex-col gap-0.5">
                          {quote?.stockName ? (
                            <>
                              <span className="font-medium text-foreground">{quote.stockName}</span>
                              <span className="font-mono text-[11px] font-normal text-secondary-text">{row.stockCode}</span>
                            </>
                          ) : row.stockCode}
                        </span>
                      )}
                      {renderHoldingBadges()}
                    </div>
                  </th>
                  <td className="min-w-20 break-words px-2 py-2.5 text-xs text-secondary-text">{row.groupName ?? defaultGroup}</td>
                  <td className="whitespace-nowrap px-2 py-2.5 text-right text-[15px] font-semibold tabular-nums">
                    {quote ? formatPrice(quote.price) : empty}
                  </td>
                  <td className="whitespace-nowrap px-2 py-2.5 text-right tabular-nums">
                    {hasValidChange ? (
                      <span className={`inline-flex min-w-[4.75rem] items-center justify-center rounded-full px-2.5 py-0.5 font-mono text-xs font-semibold tabular-nums ${changeTone}`}>
                        {formatChange(change)}
                      </span>
                    ) : empty}
                  </td>
                  <td className="min-w-32 whitespace-nowrap px-2 py-2.5 text-xs text-secondary-text" title={quote?.source ?? undefined}>
                    {!path ? tr('暂不覆盖', 'Outside coverage')
                      : quote === undefined ? tr('读取中', 'Loading')
                      : quote === null ? tr('行情不可用', 'Quote unavailable')
                      : <>{quoteTime ?? empty}
                        {quote.isStale && <span className="ml-2 rounded-full border border-warning/25 bg-warning/10 px-1.5 py-px text-[10px] font-medium text-warning">{tr('已过期', 'Stale')}</span>}
                        {(!quoteTime || quote.isStale == null) && <span className="ml-2">{tr('时效未知', 'Freshness unknown')}</span>}</>}
                  </td>
                  <td className="min-w-24 max-w-64 break-words px-2 py-2.5 text-xs text-secondary-text">{row.note || empty}</td>
                  <td className="whitespace-nowrap px-2 py-2.5 text-right">
                    <button type="button" className="text-xs font-medium text-primary hover:underline" disabled={saving}
                      aria-label={tr(`编辑 ${row.stockCode}`, `Edit ${row.stockCode}`)}
                      onClick={() => { setDraft(row); setSaveError(false); }}>{tr('编辑', 'Edit')}</button>
                  </td>
                </tr>;
              })}
            </tbody>
          </table>
        </div> : <p className="text-sm text-secondary-text">{holdingsOnly ? tr('当前筛选下暂无持仓自选。', 'No held stocks in this filter.') : tr('该分组暂无自选。', 'No stocks in this group.')}</p>}
        {lastPage > 0 && <div className="mt-3 flex items-center gap-3 text-sm">
          <button type="button" className="btn-secondary" disabled={currentPage === 0}
            onClick={() => setPage(currentPage - 1)}>{tr('上一页', 'Previous')}</button>
          <span className="tabular-nums">{currentPage + 1} / {lastPage + 1}</span>
          <button type="button" className="btn-secondary" disabled={currentPage === lastPage}
            onClick={() => setPage(currentPage + 1)}>{tr('下一页', 'Next')}</button>
        </div>}
      </>}
    </Card>
  );
}
