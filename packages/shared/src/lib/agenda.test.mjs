import assert from "node:assert/strict";
import { test } from "node:test";
import {
  orderedTags, tagColorClass, matchesTagFilter, validateAgendaPayload,
  parseAgendaBatch, AgendaBatchParseError,
} from "./agenda.ts";

const valid = { when: "2030-01-02 12:30", title: "会议" };
const parseJson = value => parseAgendaBatch(JSON.stringify(value));

test("ordered tags preserve first occurrence, trim, deduplicate and do not mutate", () => {
  const input = [" 工作 ", "个人", "工作", "", " 项目 "];
  assert.deepEqual(orderedTags(input), ["工作", "个人", "项目"]);
  assert.equal(input[0], " 工作 ");
  assert.deepEqual(orderedTags(["z", "a", "z"]), ["z", "a"]);
});

test("tag colors are stable, trim-independent and include light/dark backgrounds", () => {
  for (const tag of ["工作", "home", "😀", "", "other"]) {
    const color = tagColorClass(tag);
    assert.equal(color, tagColorClass(` ${tag} `));
    assert.match(color, /\bbg-/);
    assert.match(color, /dark:bg-/);
    assert.match(color, /dark:text-/);
  }
});

test("tag palette offers twelve readable light/dark colors", () => {
  const colors = new Set(Array.from({ length: 1000 }, (_, i) => tagColorClass(`project-${i}`)));
  assert.equal(colors.size, 12);
  for (const color of colors) {
    assert.match(color, /bg-\w+-100/);
    assert.match(color, /text-\w+-800/);
    assert.match(color, /dark:bg-\w+-950/);
    assert.match(color, /dark:text-\w+-200/);
  }
});

test("discriminated filters do not collide with literal all/untagged tags", () => {
  assert.equal(matchesTagFilter({}, { kind: "all" }), true);
  assert.equal(matchesTagFilter({}, { kind: "untagged" }), true);
  assert.equal(matchesTagFilter({ tags: [" "] }, { kind: "untagged" }), true);
  assert.equal(matchesTagFilter({ tags: ["untagged"] }, { kind: "untagged" }), false);
  assert.equal(matchesTagFilter({ tags: ["all"] }, { kind: "tag", tag: "all" }), true);
  assert.equal(matchesTagFilter({}, { kind: "tag", tag: "all" }), false);
});

test("structured lines retain descriptions and explicit empty fields; defaults only fill omitted fields", () => {
  const defaults = { tags: ["默认"], notification_channels: ["desktop"], note: "默认备注" };
  const events = parseAgendaBatch("\n2030-01-02 12:30|会议|带备注|z,a,z|desktop，lark\n\n2030-01-03T09:00|第二项||\n2030-01-04 10:00|第三项", defaults);
  assert.equal(events.length, 3);
  assert.deepEqual(events[0].tags, ["z", "a"]);
  assert.deepEqual(events[0].notification_channels, ["desktop", "lark"]);
  assert.equal(events[0].note, "带备注");
  assert.deepEqual(events[1].tags, []);
  assert.deepEqual(events[1].notification_channels, ["desktop"]);
  assert.equal(events[1].when, "2030-01-03 09:00");
  assert.deepEqual(events[2].tags, ["默认"]);
  assert.equal(events[2].note, "默认备注");
});

test("JSON weekly payload preserves every supported field and deduplicates lists", () => {
  const event = { ...valid, short_title: "会", note: "hello\nworld", repeat: "weekly", weekdays: [7, 1, 7], tags: ["z", "a", "z"], notification_channels: ["desktop", "desktop"] };
  assert.deepEqual(parseJson([event]), [{ ...event, weekdays: [1, 7], tags: ["z", "a"], notification_channels: ["desktop"] }]);
});

test("empty channels fail while omitted fields inherit defaults", () => {
  assert.throws(() => parseAgendaBatch("2030-01-01 09:00|会议|||", { notification_channels: ["desktop"] }), /notification_channels/);
  assert.throws(() => parseJson([{ ...valid, notification_channels: [] }]), /notification_channels/);
  assert.deepEqual(parseAgendaBatch("2030-01-01 09:00|会议", { notification_channels: ["lark"] })[0].notification_channels, ["lark"]);
  assert.equal(validateAgendaPayload(valid), null);
});

test("strict calendar validation rejects rollovers, seconds, offsets and malformed times", () => {
  for (const when of ["2030-02-29 12:30", "2000-02-30 12:30", "1900-02-29 12:30", "2030-13-01 12:30", "2030-01-00 12:30", "2030-01-01 24:00", "2030-01-01 12:60", "2030-1-1 12:30", "0000-01-01 12:30", "2030-01-01T12:30:00Z"]) {
    assert.match(validateAgendaPayload({ ...valid, when }), /when/);
  }
  for (const when of ["2000-02-29 00:00", "2024-02-29T23:59", valid.when]) {
    assert.equal(validateAgendaPayload({ ...valid, when }), null);
  }
});

test("strict channels/repeat/weekdays/types and unknown fields never disappear", () => {
  for (const patch of [
    { notification_channels: [] }, { notification_channels: ["email"] }, { notification_channels: "desktop" },
    { notification_channels: null }, { repeat: "monthly" }, { repeat: null },
    { repeat: "weekly" }, { repeat: "weekly", weekdays: [] },
    { repeat: "weekly", weekdays: [0] }, { repeat: "weekly", weekdays: [1.5] },
    { repeat: "weekly", weekdays: ["1"] }, { weekdays: [1] }, { weekdays: null },
    { tags: [""] }, { tags: "work" }, { note: null }, { title: " " },
    { description: "do not lose me" },
  ]) {
    assert.ok(validateAgendaPayload({ ...valid, ...patch }), JSON.stringify(patch));
    assert.throws(() => parseJson([{ ...valid, ...patch }]), AgendaBatchParseError);
  }
  assert.equal(validateAgendaPayload({ ...valid, notification_channels: ["desktop"], tags: [] }), null);
});

test("all invalid lines are localized, including blank lines, with no partial success", () => {
  try {
    parseAgendaBatch("\n2030-01-01 09:00|valid\n\n2030-02-30 09:00|bad date\n2030-01-02 09:00|bad channel|||email\nmissing separator");
    assert.fail("must reject the whole batch");
  } catch (error) {
    assert.ok(error instanceof AgendaBatchParseError);
    assert.deepEqual(error.issues.map(issue => issue.line).sort(), [4, 5, 6]);
    assert.match(error.message, /when/);
    assert.match(error.message, /notification_channels/);
  }
});

test("strict list delimiters and column limits prevent silent dropped data", () => {
  for (const text of ["2030-01-01 09:00|title|note|a,,b", "2030-01-01 09:00|title|||desktop,", "2030-01-01 09:00|title|note|a|desktop|extra"]) {
    assert.throws(() => parseAgendaBatch(text), AgendaBatchParseError);
  }
});

test("batch count 1–100 is enforced for both formats", () => {
  assert.equal(parseJson(Array.from({ length: 100 }, () => valid)).length, 100);
  assert.equal(parseAgendaBatch(Array.from({ length: 100 }, () => `${valid.when}|title`).join("\n")).length, 100);
  for (const text of ["", "\n\t", "[]", JSON.stringify(Array.from({ length: 101 }, () => valid)), Array.from({ length: 101 }, () => `${valid.when}|title`).join("\n")]) {
    assert.throws(() => parseAgendaBatch(text), AgendaBatchParseError);
  }
});

test("invalid JSON, nonobjects and unknown fields have item-level errors", () => {
  assert.throws(() => parseAgendaBatch("[broken"), /JSON/);
  assert.throws(() => parseJson(valid), /数组/);
  for (const item of [null, false, 42, "text", []]) assert.throws(() => parseJson([valid, item]), /第 2/);
  assert.throws(() => parseJson([{ ...valid, unknown: "keep me" }]), /unknown/);
});
