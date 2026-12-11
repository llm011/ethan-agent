import assert from "node:assert/strict";
import { test } from "node:test";
import { normalizeModelRef, isAmbiguousModelRef, fullModelId } from "./model-ref.ts";

const models = [
  { id: "ssd", provider: "buddy-proxy" },
  { id: "kimi-k3", provider: "buddy-proxy" },
  { id: "kimi-k3", provider: "cliproxy" },
  { id: "gpt-5.6-terra-max", provider: "buddy-proxy" },
];

test("fullModelId 拼接 provider/id", () => {
  assert.equal(fullModelId(models[0]), "buddy-proxy/ssd");
  assert.equal(fullModelId({ id: "x" }), "x");
});

test("已经是 provider/id 且存在时原样返回", () => {
  assert.equal(normalizeModelRef("buddy-proxy/ssd", models), "buddy-proxy/ssd");
});

test("裸 id 唯一命中时升级为 provider/id", () => {
  assert.equal(normalizeModelRef("ssd", models), "buddy-proxy/ssd");
  assert.equal(normalizeModelRef("gpt-5.6-terra-max", models), "buddy-proxy/gpt-5.6-terra-max");
});

test("裸 id 命中多个 provider 时保留歧义，不猜", () => {
  assert.equal(normalizeModelRef("kimi-k3", models), "kimi-k3");
  assert.equal(isAmbiguousModelRef("kimi-k3", models), true);
});

test("provider/id 形式不算歧义", () => {
  assert.equal(isAmbiguousModelRef("buddy-proxy/kimi-k3", models), false);
});

test("空值原样返回（跟随默认语义）", () => {
  assert.equal(normalizeModelRef("", models), "");
  assert.equal(normalizeModelRef(null, models), "");
  assert.equal(normalizeModelRef(undefined, models), "");
});

test("列表里找不到的值不改写", () => {
  assert.equal(normalizeModelRef("future-model-x", models), "future-model-x");
});
