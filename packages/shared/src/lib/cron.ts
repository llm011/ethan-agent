/** 多时间段 cron 的纯函数工具（Web 与 Desktop 共用）。 */

/**
 * 把 cron 字符串或数组拆成去空白的段列表。
 * 支持旧字段的单段字符串、以换行（\n）或分号（;）分隔的多段字符串，以及字符串数组。
 */
export function splitCronInput(value: string | string[] | null | undefined): string[] {
  if (Array.isArray(value)) {
    return value.map((item) => String(item ?? "").trim()).filter(Boolean);
  }
  return String(value ?? "")
    .split(/[\n;]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/** 把多段 cron 合并成接口使用的字符串（换行分隔，单段时与原值一致）。 */
export function joinCronSegments(segments: string[]): string {
  return segments.map((item) => item.trim()).filter(Boolean).join("\n");
}

const CRON_WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
// APScheduler 星期数字：0=周一 … 6=周日（与 Date.getUTCDay 的 0=周日不同）。
const CRON_WEEKDAY_NAMES: Record<string, number> = {
  mon: 0, tue: 1, wed: 2, thu: 3, fri: 4, sat: 5, sun: 6,
};
const CRON_MONTH_NAMES: Record<string, number> = {
  jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6,
  jul: 7, aug: 8, sep: 9, oct: 10, nov: 11, dec: 12,
};

const FIELD_RANGES: Record<string, [number, number]> = {
  minute: [0, 59],
  hour: [0, 23],
  day: [1, 31],
  month: [1, 12],
  day_of_week: [0, 6],
};

const FIELD_LABELS: Record<string, string> = {
  minute: "分钟",
  hour: "小时",
  day: "日",
  month: "月",
  day_of_week: "星期",
};

/** 单个字段的表达式编译结果：返回匹配值集合或抛错。 */
type FieldMatcher = {
  matches: (value: number, date?: { year: number; month: number; day: number; weekday: number }) => boolean;
};

class CronFieldError extends Error {}

function parseFieldNumber(raw: string, field: keyof typeof FIELD_RANGES): number {
  const [min, max] = FIELD_RANGES[field];
  const n = Number.parseInt(raw, 10);
  if (Number.isNaN(n)) {
    throw new CronFieldError(`Unrecognized expression "${raw}"`);
  }
  if (n < min || n > max) {
    throw new CronFieldError(
      field === "day_of_week"
        ? `星期 ${raw} 超出范围（0=周一 … 6=周日，7 不支持）`
        : `${FIELD_LABELS[field]} ${raw} 超出范围 ${min}-${max}`,
    );
  }
  return n;
}

function parseFieldExpression(expr: string, field: keyof typeof FIELD_RANGES, source: string): FieldMatcher {
  const fieldLabel = FIELD_LABELS[field];
  const raw = expr.trim();
  if (!raw) throw new CronFieldError(`${fieldLabel}字段不能为空`);
  const describe = () => `${fieldLabel}字段 "${source}"`;

  // * 或 */step
  const all = raw.match(/^\*(?:\/(\d+))?$/);
  if (all) {
    const step = all[1] ? Number.parseInt(all[1], 10) : 1;
    if (step === 0) throw new CronFieldError(`${describe()}的步长必须大于 0`);
    const [min, max] = FIELD_RANGES[field];
    if (step > max - min) {
      throw new CronFieldError(`${describe()}的步长 ${step} 超过字段范围`);
    }
    return {
      matches: (value) => step === 1 || (value - min) % step === 0,
    };
  }

  // day 字段的 last
  if (field === "day" && /^last/i.test(raw)) {
    return { matches: (value, date) => !!date && value === lastDayOfMonth(date.year, date.month) };
  }

  // 月名 / 星期名（仅支持简单名称和名称范围，且不接受 /step，与 APScheduler 前缀匹配行为保持一致）
  const nameMatch = raw.match(/^([a-z]+)(?:-([a-z]+))?/i);
  if (nameMatch && (field === "month" || field === "day_of_week")) {
    const table = field === "month" ? CRON_MONTH_NAMES : CRON_WEEKDAY_NAMES;
    const first = nameMatch[1].toLowerCase();
    const last = nameMatch[2]?.toLowerCase();
    if (!(first in table)) throw new CronFieldError(`${describe()}包含无效名称 "${nameMatch[1]}"`);
    if (last !== undefined && !(last in table)) throw new CronFieldError(`${describe()}包含无效名称 "${nameMatch[2]}"`);
    const firstNum = table[first];
    const lastNum = last === undefined ? firstNum : table[last];
    if (firstNum > lastNum) {
      throw new CronFieldError(`${describe()}的范围起点不能大于终点`);
    }
    if (last !== undefined && lastNum - firstNum > (field === "month" ? 11 : 6)) {
      throw new CronFieldError(`${describe()}的范围超出字段范围`);
    }
    return { matches: (value) => value >= firstNum && value <= lastNum };
  }

  // 数字/步长：a、a-b、a-b/step、a/step、*/step
  const numeric = raw.match(/^(\d+)(?:-(\d+))?(?:\/(\d+))?$/);
  if (!numeric) throw new CronFieldError(`Unrecognized expression "${raw}"`);
  const [, firstRaw, lastRaw, stepRaw] = numeric;
  const first = parseFieldNumber(firstRaw, field);
  const hasRange = lastRaw !== undefined;
  const last = hasRange ? parseFieldNumber(lastRaw, field) : undefined;
  const step = stepRaw !== undefined ? Number.parseInt(stepRaw, 10) : undefined;
  if (step !== undefined && step === 0) throw new CronFieldError(`${describe()}的步长必须大于 0`);
  if (last !== undefined && first > last) {
    throw new CronFieldError(`${describe()}的范围起点不能大于终点`);
  }
  const [min, max] = FIELD_RANGES[field];
  if (step !== undefined) {
    const upper = last ?? max;
    if (step > upper - first) {
      throw new CronFieldError(`${describe()}的步长 ${step} 超过字段范围`);
    }
  }
  const lower = first;
  const upper = last ?? (step !== undefined ? max : first);
  return {
    matches: (value) => {
      if (value < lower || value > upper) return false;
      if (step === undefined) return true;
      return (value - lower) % step === 0;
    },
  };
}

function lastDayOfMonth(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

const fieldMatcherCache = new Map<string, FieldMatcher[]>();

function compileCronField(field: keyof typeof FIELD_RANGES, expr: string, source: string): FieldMatcher[] {
  const key = `${field}:${expr}`;
  const cached = fieldMatcherCache.get(key);
  if (cached) return cached;
  const parts = expr.split(",");
  const matchers = parts.map((part) => parseFieldExpression(part, field, source));
  fieldMatcherCache.set(key, matchers);
  return matchers;
}

function matchesField(matchers: FieldMatcher[], value: number, date?: { year: number; month: number; day: number; weekday: number }) {
  return matchers.some((matcher) => matcher.matches(value, date));
}

interface ParsedCron {
  minute: FieldMatcher[];
  hour: FieldMatcher[];
  day: FieldMatcher[];
  month: FieldMatcher[];
  dayOfWeek: FieldMatcher[];
}

const cronCache = new Map<string, ParsedCron | CronFieldError>();

/** 解析 5 段 cron 表达式；语法与 APScheduler from_crontab 对齐。抛错返回中文消息。 */
function parseCronExpr(expr: string): ParsedCron {
  const trimmed = expr.trim();
  const cached = cronCache.get(trimmed);
  if (cached) {
    if (cached instanceof CronFieldError) throw cached;
    return cached;
  }
  try {
    const fields = trimmed.split(/\s+/);
    if (fields.length !== 5) {
      throw new CronFieldError(`需要 5 段（分 时 日 月 周），当前 ${fields.length} 段`);
    }
    const [minute, hour, day, month, dayOfWeek] = fields;
    const parsed: ParsedCron = {
      minute: compileCronField("minute", minute, trimmed),
      hour: compileCronField("hour", hour, trimmed),
      day: compileCronField("day", day, trimmed),
      month: compileCronField("month", month, trimmed),
      dayOfWeek: compileCronField("day_of_week", dayOfWeek, trimmed),
    };
    cronCache.set(trimmed, parsed);
    return parsed;
  } catch (error) {
    const err = error instanceof CronFieldError ? error : new CronFieldError("cron 表达式无效");
    cronCache.set(trimmed, err);
    throw err;
  }
}

/** 校验单个 cron 表达式，合法返回 null，否则返回中文错误。 */
export function validateCronExpr(expr: string): string | null {
  try {
    parseCronExpr(expr);
    return null;
  } catch (error) {
    return error instanceof Error ? error.message : "cron 表达式无效";
  }
}

// 覆盖完整 28 年星期循环（含闰年），与后端 cron_overlap.py 的窗口一致。
const SCAN_START = Date.UTC(2000, 0, 1);
const SCAN_DAYS = Math.floor((Date.UTC(2028, 0, 1) - SCAN_START) / 86400000);
const SCAN_DATES: Array<{ year: number; month: number; day: number; weekday: number }> = [];
for (let i = 0; i < SCAN_DAYS; i++) {
  const d = new Date(SCAN_START + i * 86400000);
  SCAN_DATES.push({
    year: d.getUTCFullYear(),
    month: d.getUTCMonth() + 1,
    day: d.getUTCDate(),
    weekday: (d.getUTCDay() + 6) % 7,
  });
}

interface CronSignature {
  dates: Set<number>;
  hours: Set<number>;
  minutes: Set<number>;
}

const signatureCache = new Map<string, CronSignature>();

function cronSignature(expr: string): CronSignature {
  const key = expr.trim();
  const cached = signatureCache.get(key);
  if (cached) return cached;
  const parsed = parseCronExpr(key);
  const dates = new Set<number>();
  SCAN_DATES.forEach((date, index) => {
    if (
      matchesField(parsed.month, date.month, date)
      && matchesField(parsed.day, date.day, date)
      && matchesField(parsed.dayOfWeek, date.weekday, date)
    ) {
      dates.add(index);
    }
  });
  const hours = new Set<number>();
  for (let hour = 0; hour < 24; hour++) {
    if (matchesField(parsed.hour, hour)) hours.add(hour);
  }
  const minutes = new Set<number>();
  for (let minute = 0; minute < 60; minute++) {
    if (matchesField(parsed.minute, minute)) minutes.add(minute);
  }
  const signature = { dates, hours, minutes };
  signatureCache.set(key, signature);
  return signature;
}

export interface CronOverlap {
  /** 重叠时间段在原数组中的下标（从 0 开始）。 */
  a: number;
  b: number;
  message: string;
}

export interface CronValidation {
  /** 与传入数组等长；空段为 null。 */
  errors: (string | null)[];
  overlaps: CronOverlap[];
  hasErrors: boolean;
}

/**
 * 校验多段 cron：每段语法 + 两两是否会在同一时刻触发。
 * 空字符串段视为未填写（不算错误），重叠下标对应传入数组。
 */
export function validateCronSegments(segments: string[]): CronValidation {
  const errors: (string | null)[] = segments.map((segment) => {
    const trimmed = segment.trim();
    return trimmed ? validateCronExpr(trimmed) : null;
  });
  const nonEmpty: Array<{ index: number; expr: string }> = [];
  segments.forEach((segment, index) => {
    const trimmed = segment.trim();
    if (trimmed) nonEmpty.push({ index, expr: trimmed });
  });

  const overlaps: CronOverlap[] = [];
  const valid = nonEmpty.filter((item) => errors[item.index] === null);
  for (let i = 0; i < valid.length; i++) {
    const sigA = cronSignature(valid[i].expr);
    for (let j = i + 1; j < valid.length; j++) {
      const sigB = cronSignature(valid[j].expr);
      if (setsIntersect(sigA.dates, sigB.dates)
        && setsIntersect(sigA.hours, sigB.hours)
        && setsIntersect(sigA.minutes, sigB.minutes)) {
        overlaps.push({
          a: valid[i].index,
          b: valid[j].index,
          message: `时间段 ${valid[i].index + 1} 与时间段 ${valid[j].index + 1} 重叠：会在同一时刻触发，请调整其中一个`,
        });
      }
    }
  }
  return {
    errors,
    overlaps,
    hasErrors: errors.some(Boolean) || overlaps.length > 0,
  };
}

function setsIntersect(a: Set<number>, b: Set<number>): boolean {
  if (a.size > b.size) {
    for (const value of b) if (a.has(value)) return true;
    return false;
  }
  for (const value of a) if (b.has(value)) return true;
  return false;
}
