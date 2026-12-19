"use client";

export interface ScheduleCostLike {
  window_days: number;
  run_count: number;
  input_tokens: number;
  cache_tokens: number;
  cache_hit_rate: number | null;
  average_steps: number | null;
  usage_run_count: number;
  attribution: string;
  unattributed_runs: number;
}

// Preserve the API number's shortest round-trip representation for fractions.
// Locale's default fraction limit would round tiny positive cache usage to zero.
const formatTokens = (value: number) => Number.isInteger(value) ? value.toLocaleString("en-US") : String(value);

/** Exact numbers, not compact estimates: directly comparable to SQL fixtures. */
export function ScheduleCostSummary({ cost }: { cost?: ScheduleCostLike | null }) {
  if (!cost) return <p className="text-[11px] text-muted-foreground">近7天成本暂不可用</p>;
  return (
    <div aria-label="近7天运行成本" className="space-y-2">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Metric label={`近${cost.window_days}天运行`} value={`${cost.run_count} 次`} />
        <Metric label="平均步数" value={cost.average_steps ?? "—"} />
        <Metric label="输入 token" value={formatTokens(cost.input_tokens)} />
        <Metric label="缓存 token" value={formatTokens(cost.cache_tokens)} />
      </div>
      <p className="text-[11px] text-muted-foreground">命中率 {cost.cache_hit_rate === null ? "—" : `${cost.cache_hit_rate.toFixed(1)}%`}</p>
      <p className="text-[11px] text-muted-foreground" title="一条最终落库 assistant 消息代表一次运行，含失败；不计运行中的占位消息。">最终 assistant 行计运行（含失败）</p>
      {cost.usage_run_count < cost.run_count && <p className="text-[11px] text-muted-foreground">有效 usage：{cost.usage_run_count}/{cost.run_count} 次（缺失不估算）</p>}
      {cost.unattributed_runs > 0 && <p className="text-[11px] text-muted-foreground">本用户另有 {cost.unattributed_runs} 次历史运行未归因，不计入此任务</p>}
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="rounded-md border border-border/40 bg-background/60 px-2.5 py-2">
      <div className="text-[10px] text-muted-foreground">{label}</div>
      <div className="mt-0.5 truncate text-sm font-semibold text-foreground tabular-nums" title={String(value)}>{value}</div>
    </div>
  );
}
