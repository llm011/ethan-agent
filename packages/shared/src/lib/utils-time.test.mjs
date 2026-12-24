import assert from "node:assert/strict";
import { test } from "node:test";
import { formatEpochDateTime } from "./utils.ts";

// 后端契约：created_at / updated_at 是 epoch 秒（float）。
test("epoch 秒按本地时区格式化为 YYYY-MM-DD HH:mm", () => {
  // 1798074720 = 2026-12-24 09:12:00 +08:00（CI 若为其他时区只比对日期结构）
  const out = formatEpochDateTime(1798074720);
  assert.match(out, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.ok(out.includes("2026-12-24"));
});

test("字符串数字也按 epoch 秒处理", () => {
  assert.match(formatEpochDateTime("1798074720"), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
});

test("ISO 字符串按日期解析（兼容旧 mock / 外部数据）", () => {
  const out = formatEpochDateTime("2026-12-24T01:12:00Z");
  assert.ok(out.startsWith("2026-12-24 "));
});

test("缺失 / null / 空串返回空串而不是 NaN", () => {
  assert.equal(formatEpochDateTime(undefined), "");
  assert.equal(formatEpochDateTime(null), "");
  assert.equal(formatEpochDateTime(""), "");
  assert.equal(formatEpochDateTime("   "), "");
});

test("0 与负数按无时间处理，不回退到 1970", () => {
  assert.equal(formatEpochDateTime(0), "");
  assert.equal(formatEpochDateTime(-1), "");
  assert.equal(formatEpochDateTime("0"), "");
});

test("非法脏值返回空串而不是 NaN-NaN", () => {
  assert.equal(formatEpochDateTime("not-a-timestamp"), "");
  assert.equal(formatEpochDateTime(Number.NaN), "");
  assert.equal(formatEpochDateTime({}), "");
});
