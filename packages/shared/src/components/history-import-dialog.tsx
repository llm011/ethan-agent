"use client";

import { useCallback, useEffect, useState } from "react";

import { Button } from "../ui/button";
import { Spinner } from "../ui/spinner";
import { Input } from "../ui/input";
import { Checkbox } from "../ui/checkbox";
import { Progress } from "../ui/progress";
import { ScrollArea } from "../ui/scroll-area";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "../ui/dialog";
import type {
  HistoryImportFilter,
  HistoryImportPreviewResult,
  HistoryImportResult,
  HistoryImportSession,
} from "../lib/knowledge-import-types";

const SOURCES = [
  { value: "", label: "全部来源" },
  { value: "web", label: "Web" },
  { value: "desktop", label: "Desktop" },
  { value: "lark", label: "飞书" },
  { value: "repl", label: "终端" },
  { value: "cli", label: "CLI" },
  { value: "acp", label: "ACP" },
];

const STATUS_LABEL: Record<HistoryImportSession["status"], string> = {
  new: "未导入",
  changed: "有更新",
  unchanged: "已导入",
  empty: "空会话",
};

function formatTime(ts: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function HistoryImportDialog({
  open,
  onClose,
  onPreview,
  onImport,
  onImported,
}: {
  open: boolean;
  onClose: () => void;
  onPreview: (filter: HistoryImportFilter) => Promise<HistoryImportPreviewResult>;
  onImport: (filter: HistoryImportFilter) => Promise<HistoryImportResult>;
  onImported: () => Promise<void> | void;
}) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [source, setSource] = useState("");
  const [mode, setMode] = useState("");
  const [limit, setLimit] = useState(20);
  const [overwrite, setOverwrite] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [importing, setImporting] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<HistoryImportPreviewResult | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [result, setResult] = useState<HistoryImportResult | null>(null);

  useEffect(() => {
    if (!open) return;
    setStart("");
    setEnd("");
    setSource("");
    setMode("");
    setLimit(20);
    setOverwrite(false);
    setPreviewing(false);
    setImporting(false);
    setProgress(null);
    setError("");
    setPreview(null);
    setSelected(new Set());
    setResult(null);
  }, [open]);

  const buildFilter = useCallback(
    (extra: Partial<HistoryImportFilter> = {}): HistoryImportFilter => ({
      start: start || undefined,
      end: end || undefined,
      source: source || undefined,
      mode: mode || undefined,
      limit,
      ...extra,
    }),
    [start, end, source, mode, limit],
  );

  async function handlePreview() {
    setPreviewing(true);
    setError("");
    setResult(null);
    try {
      const data = await onPreview(buildFilter());
      setPreview(data);
      // Only new sessions are selected by default: changed sessions are skipped
      // unless the user opts into overwriting them.
      setSelected(new Set(data.sessions.filter((s) => s.status === "new").map((s) => s.session_id)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "预览失败");
    } finally {
      setPreviewing(false);
    }
  }

  async function handleImport() {
    const ids = Array.from(selected);
    const batchSize = 50;
    setImporting(true);
    setProgress({ done: 0, total: ids.length });
    setError("");
    const total: HistoryImportResult = { imported: [], updated: [], skipped: [], errors: [], total: 0 };
    try {
      for (let i = 0; i < ids.length; i += batchSize) {
        const batch = ids.slice(i, i + batchSize);
        const data = await onImport(buildFilter({ session_ids: batch, overwrite }));
        total.imported.push(...data.imported);
        total.updated.push(...data.updated);
        total.skipped.push(...data.skipped);
        total.errors.push(...data.errors);
        total.total += data.total;
        setProgress({ done: Math.min(i + batch.length, ids.length), total: ids.length });
        setResult({ ...total });
      }
      if (total.imported.length || total.updated.length) {
        await onImported();
        const fresh = await onPreview(buildFilter({ session_ids: ids }));
        setPreview(fresh);
        const done = new Set([...total.imported, ...total.updated].map((r) => r.session_id));
        setSelected((prev) => new Set(Array.from(prev).filter((id) => !done.has(id))));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入失败");
    } finally {
      setImporting(false);
      setProgress(null);
    }
  }

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const selectable = preview?.sessions.filter((s) => s.status !== "empty") ?? [];
  const allSelected = selectable.length > 0 && selectable.every((s) => selected.has(s.session_id));

  return (
    <Dialog open={open} onOpenChange={(value) => !value && !importing && onClose()}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>导入历史对话</DialogTitle>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <label className="text-xs text-muted-foreground">
            开始日期
            <Input type="date" value={start} onChange={(e) => setStart(e.target.value)} className="mt-1 h-8" />
          </label>
          <label className="text-xs text-muted-foreground">
            结束日期
            <Input type="date" value={end} onChange={(e) => setEnd(e.target.value)} className="mt-1 h-8" />
          </label>
          <label className="text-xs text-muted-foreground">
            来源
            <select
              value={source}
              onChange={(e) => setSource(e.target.value)}
              className="mt-1 h-8 w-full rounded-lg border border-input bg-transparent px-2 text-sm"
            >
              {SOURCES.map((s) => (
                <option key={s.value} value={s.value}>{s.label}</option>
              ))}
            </select>
          </label>
          <label className="text-xs text-muted-foreground">
            模式
            <Input value={mode} onChange={(e) => setMode(e.target.value)} placeholder="如 legal（留空不限）" className="mt-1 h-8" />
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <label className="flex items-center gap-1.5">
            单次上限
            <Input
              type="number"
              min={1}
              max={200}
              value={limit}
              onChange={(e) => setLimit(Math.max(1, Math.min(200, Number(e.target.value) || 1)))}
              className="h-8 w-20"
            />
          </label>
          <Button variant="outline" size="sm" onClick={handlePreview} disabled={previewing || importing}>
            {previewing && <Spinner size="sm" label="预览中" aria-hidden className="h-3.5 w-3.5 text-current" />}
            预览
          </Button>
          {preview && (
            <button type="button" className="text-muted-foreground hover:text-foreground" onClick={() => {
              const next = new Set(selected);
              if (allSelected) selectable.forEach((s) => next.delete(s.session_id));
              else selectable.forEach((s) => next.add(s.session_id));
              setSelected(next);
            }}>
              {allSelected ? "取消全选" : "全选"}
            </button>
          )}
          <span className="text-muted-foreground">单条对话最多约 2 万字符，超出标记截断</span>
        </div>

        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}

        {preview && (
          <div className="rounded-lg border border-border/50">
            <div className="flex items-center justify-between border-b border-border/40 px-3 py-2 text-xs text-muted-foreground">
              <span>
                共 {preview.sessions.length} 条会话（单次上限 {preview.limit}
                {preview.has_more ? "，还有更多，请缩小时间范围或提高上限" : ""}）
              </span>
              <span>已选 {selected.size} 条</span>
            </div>
            {preview.sessions.length === 0 ? (
              <p className="p-4 text-center text-xs text-muted-foreground">没有匹配的会话</p>
            ) : (
              <ScrollArea className="max-h-72">
                <ul className="divide-y divide-border/40">
                  {preview.sessions.map((session) => (
                    <li key={session.session_id} className="flex items-start gap-2 px-3 py-2">
                      <Checkbox
                        className="mt-0.5 shrink-0"
                        disabled={session.status === "empty" || importing}
                        checked={selected.has(session.session_id)}
                        onCheckedChange={() => toggle(session.session_id)}
                        aria-label={`选择 ${session.title}`}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className="truncate text-sm font-medium">{session.title}</span>
                          <span className={
                            "shrink-0 rounded px-1.5 py-0.5 text-[10px] " +
                            (session.status === "new"
                              ? "bg-primary/10 text-primary"
                              : session.status === "changed"
                                ? "bg-amber-500/10 text-amber-600"
                                : "bg-muted text-muted-foreground")
                          }>
                            {STATUS_LABEL[session.status]}
                          </span>
                        </div>
                        {session.status === "changed" && (
                          <div className="mt-0.5 text-[11px] text-amber-600">对话有更新，勾选并启用「覆盖」后才会更新</div>
                        )}
                        <div className="mt-0.5 flex flex-wrap gap-x-3 text-[11px] text-muted-foreground">
                          <span>{session.source}</span>
                          {session.mode && <span>模式 {session.mode}</span>}
                          <span>{session.message_count} 条消息</span>
                          <span>{formatTime(session.created_at)}</span>
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
              </ScrollArea>
            )}
          </div>
        )}

        {progress && (
          <div className="space-y-1.5">
            <Progress
              value={progress.done}
              max={progress.total}
              aria-label={`正在导入历史对话 ${progress.done}/${progress.total} 条`}
              className="w-full"
              trackClassName="h-1.5"
            />
            <div className="text-xs text-muted-foreground">
              正在导入 {progress.done}/{progress.total} 条…
            </div>
          </div>
        )}

        {result && (
          <div className="rounded-lg bg-muted/40 p-2 text-xs">
            已导入 {result.imported.length} 条、更新 {result.updated.length} 条、跳过 {result.skipped.length} 条
            {result.errors.length > 0 && `、失败 ${result.errors.length} 条`}
            {result.imported.length > 0 && (
              <span className="text-muted-foreground">（写入 conversations/ 下，可在知识库中搜索）</span>
            )}
          </div>
        )}

        <DialogFooter>
          <label className="mr-auto flex items-center gap-1.5 text-xs text-muted-foreground">
            <Checkbox checked={overwrite} onCheckedChange={setOverwrite} />
            覆盖已导入且有更新的对话
          </label>
          <Button variant="outline" onClick={onClose} disabled={importing}>关闭</Button>
          <Button onClick={handleImport} disabled={preview === null || selected.size === 0 || importing || previewing}>
            {importing && <Spinner size="sm" label="导入中" aria-hidden className="h-3.5 w-3.5 text-current" />}
            {importing && progress ? `导入中 ${progress.done}/${progress.total}` : `导入所选（${selected.size}）`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
