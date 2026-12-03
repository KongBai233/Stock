import { useEffect, useRef, useState } from 'react';
import { ChevronDown, Sparkles } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
  sequoiaCandidatesApi, type CandidateStatus, type ImportResult, type SequoiaCandidate,
  type SequoiaCandidatePage, type SequoiaReview,
} from '../../api/sequoiaCandidates';
import { toApiErrorMessage } from '../../api/error';
import { systemConfigApi } from '../../api/systemConfig';
import { getSecurityWorkspacePath, includesStockCode } from '../../utils/stockCode';
import { Button } from '../common';

const PAGE_SIZE = 20;
const MAX_FILE_BYTES = 2 * 1024 * 1024;
const PENDING_REASONS: Record<string, string> = {
  calendar_unavailable: '交易日历不可用',
  window_not_closed: '对应交易日尚未收盘',
  missing_anchor: '缺少基准日日线',
  missing_daily_bars: '日线缺失或收盘价无效',
  mixed_daily_sources: '日线来源不一致',
};

function ReviewSummary({ review }: { review: SequoiaReview }) {
  const percentage = new Intl.NumberFormat('zh-CN', {
    style: 'percent', signDisplay: 'exceptZero', maximumFractionDigits: 2,
  });
  return <div className="mt-2 text-xs text-secondary-text">
    <p>基准收盘日 {review.anchorDate ?? '待确认'}</p>
    <dl className="mt-2 grid gap-2 sm:grid-cols-3">
      {review.outcomes.map((item) => <div className="rounded-lg border border-border/70 p-2" key={item.days}>
        <dt>第 {item.days} 个交易日 {item.targetDate ?? ''}</dt>
        <dd className="mt-1 font-medium text-foreground">{item.returnPct == null
          ? `待评估 · ${PENDING_REASONS[item.pendingReason ?? ''] ?? '数据不足'}`
          : percentage.format(item.returnPct / 100)}</dd>
      </div>)}
    </dl>
  </div>;
}

function CandidateList() {
  const [status, setStatus] = useState<CandidateStatus>('active');
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [page, setPage] = useState<SequoiaCandidatePage | null>();
  const [file, setFile] = useState<File>();
  const fileInput = useRef<HTMLInputElement>(null);
  const [notice, setNotice] = useState<ImportResult>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [watchlist, setWatchlist] = useState<string[]>();
  const [review, setReview] = useState<{ id: number; data: SequoiaReview }>();

  useEffect(() => {
    const controller = new AbortController();
    void sequoiaCandidatesApi.list(status, offset, controller.signal).then((result) => {
      if (!controller.signal.aborted) setPage(result);
    }).catch(() => {
      if (!controller.signal.aborted) setPage(null);
    });
    return () => controller.abort();
  }, [status, offset, revision]);

  useEffect(() => {
    let active = true;
    void systemConfigApi.getWatchlist().then((codes) => {
      if (active) setWatchlist(codes);
    }).catch(() => {
      if (active) setWatchlist([]);
    });
    return () => { active = false; };
  }, []);

  function reload() {
    setPage(undefined);
    setRevision((value) => value + 1);
  }

  function openPage(nextOffset: number, nextStatus = status) {
    if (nextOffset === offset && nextStatus === status) return;
    setOffset(nextOffset);
    setStatus(nextStatus);
    setReview(undefined);
    setError('');
    setPage(undefined);
  }

  async function run(action: () => Promise<void>, fallback: string) {
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (failure) {
      setError(toApiErrorMessage(failure, fallback));
    } finally {
      setBusy(false);
    }
  }

  async function uploadFile() {
    if (!file) return;
    setNotice(undefined);
    if (!file.name.toLowerCase().endsWith('.csv') || file.size > MAX_FILE_BYTES) {
      setError('请选择不超过 2 MB 的 CSV 文件。');
      return;
    }
    await run(async () => {
      setNotice(await sequoiaCandidatesApi.upload(file));
      setFile(undefined);
      if (fileInput.current) fileInput.current.value = '';
      setStatus('active');
      setOffset(0);
      setReview(undefined);
      reload();
    }, '导入候选失败。');
  }

  async function changeStatus(candidate: SequoiaCandidate) {
    await run(async () => {
      await sequoiaCandidatesApi.setIgnored(candidate.id, !candidate.ignored);
      setReview(undefined);
      if (page?.items.length === 1 && offset > 0) setOffset(offset - PAGE_SIZE);
      reload();
    }, '保存候选状态失败。');
  }

  return <div className="mt-4 space-y-3">
    <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); void uploadFile(); }}>
      <label className="grid min-w-0 gap-1 text-xs text-secondary-text">
        收盘后导出的 Sequoia-X CSV
        <input ref={fileInput} type="file" accept=".csv,text/csv" disabled={busy}
          onChange={(event) => { setFile(event.target.files?.[0]); setNotice(undefined); setError(''); }}
          className="max-w-full text-sm" />
      </label>
      <Button type="submit" size="sm" disabled={busy || !file}>导入 CSV</Button>
    </form>
    {notice && <p role="status" className="text-sm text-secondary-text">新增 {notice.imported} 条，跳过重复 {notice.duplicates} 条。</p>}
    {error && <p role="alert" className="break-words text-sm text-warning">{error}</p>}
    <div className="flex flex-wrap gap-2" role="group" aria-label="候选状态">
      {([['active', '待观察'], ['ignored', '已忽略']] as const).map(([value, label]) =>
        <Button key={value} size="sm" variant="secondary" aria-pressed={status === value}
          disabled={busy} onClick={() => openPage(0, value)}>{label}</Button>)}
    </div>
    {page === undefined && <p role="status" className="text-sm text-secondary-text">正在读取候选…</p>}
    {page === null && <p role="alert" className="text-sm text-warning">读取候选失败。 <button type="button"
      onClick={reload} className="text-primary hover:underline">重试</button></p>}
    {page?.items.length === 0 && <p className="text-sm text-secondary-text">{status === 'ignored' ? '暂无已忽略候选。' : '暂无待观察候选。'}</p>}
    <ul className="space-y-2">
      {page?.items.map((candidate) => {
        const path = getSecurityWorkspacePath(candidate.code);
        const inWatchlist = watchlist != null && includesStockCode(watchlist, candidate.code);
        const selected = review?.id === candidate.id;
        return <li key={candidate.id} className="min-w-0 rounded-lg border border-border/70 p-3">
          <div className="flex flex-wrap items-baseline gap-x-2">
            {path ? <Link to={path} className="break-all text-sm font-semibold text-primary hover:underline">{candidate.name}</Link> : candidate.name}
            <span className="text-xs text-secondary-text">{candidate.code} · {candidate.runDate}</span>
          </div>
          <p className="mt-1 break-words text-xs text-secondary-text">
            {candidate.strategy}{candidate.score != null && ` · 评分 ${candidate.score}`} · {candidate.source}
          </p>
          <p className="mt-1 whitespace-pre-line break-words text-sm">{candidate.reason || '未提供候选理由。'}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void changeStatus(candidate)}>
              {candidate.ignored ? '恢复候选' : '忽略候选'}
            </Button>
            <Button size="sm" variant="secondary" disabled={busy || watchlist == null || inWatchlist} onClick={() => void run(async () => {
              setWatchlist(await systemConfigApi.addToWatchlist(candidate.code));
            }, '加入自选失败。')}>{inWatchlist ? '已在自选' : '加入自选'}</Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void run(async () => {
              setReview({ id: candidate.id, data: await sequoiaCandidatesApi.review(candidate.id) });
            }, '复盘读取失败。')}>{selected ? '刷新复盘' : '查看复盘'}</Button>
          </div>
          {selected && <ReviewSummary review={review.data} />}
        </li>;
      })}
    </ul>
    {page && (offset > 0 || page.hasMore) && <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="secondary" disabled={busy || offset === 0} onClick={() => openPage(offset - PAGE_SIZE)}>上一页</Button>
      <Button size="sm" variant="secondary" disabled={busy || !page.hasMore} onClick={() => openPage(offset + PAGE_SIZE)}>下一页</Button>
    </div>}
  </div>;
}

export default function SequoiaCandidates() {
  const [open, setOpen] = useState(false);
  return (
    <section className="rounded-2xl border border-border/80 bg-card/95 p-4 shadow-soft-card">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-primary/10 text-primary shadow-[0_10px_30px_rgba(6,182,212,0.14)]">
            <Sparkles className="h-5 w-5" />
          </span>
          <div>
            <h2 className="text-lg font-bold tracking-normal text-foreground">Sequoia-X 策略候选</h2>
            <p className="text-xs text-secondary-text">导入收盘后导出的 CSV，管理待观察候选与 1/3/5 日复盘</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="secondary"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
          >
            {open ? '收起候选池' : '打开候选池'}
            <ChevronDown className={`h-4 w-4 transition-transform ${open ? 'rotate-180' : ''}`} />
          </Button>
        </div>
      </div>
      {open && <CandidateList />}
    </section>
  );
}
