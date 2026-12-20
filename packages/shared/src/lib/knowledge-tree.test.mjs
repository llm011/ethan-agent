import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PEOPLE_FOLDER_LABEL, buildKnowledgeTree, collectFolderPaths, countFolderItems,
  findKnowledgeFolder, firstFolderItem,
  groupSegments, isPeopleKnowledgeItem, peopleScene,
} from "./knowledge-tree.ts";

const item = (source, title, tags) => ({ source, title, tags });

test("people items are recognized by people path segment or tags", () => {
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people", "张三"])), true);
  assert.equal(isPeopleKnowledgeItem(item("/vault/life/people/人物-李四.md", "人物 - 李四", [])), true);
  assert.equal(isPeopleKnowledgeItem(item("C:\\vault\\work\\people\\人物-王五.md", "人物 - 王五", [])), true);
  assert.equal(isPeopleKnowledgeItem(item("/vault/notes/a.md", "A", ["people"])), true);
  assert.equal(isPeopleKnowledgeItem(item("/vault/notes/a.md", "A", ["work/people"])), true);
  assert.equal(isPeopleKnowledgeItem(item("/vault/notes/a.md", "A", ["life/people"])), true);
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/群消息/群消息-飞书people.md", "群消息", ["work/群消息"])), false);
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/people-archive/a.md", "A", ["work"])), false);
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/a.md", "A", ["people/团队"])), false);
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/a.md", "A", ["team/people"])), false);
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/a.md", "A", [])), false);
  // 只有直接父目录是 people 才算，避免上级路径同名把整库误判
  assert.equal(isPeopleKnowledgeItem(item("/Users/people/vault/work/a.md", "A", [])), false);
  assert.equal(isPeopleKnowledgeItem(item("/vault/work/people/sub/人物-张三.md", "人物 - 张三", [])), false);
});

test("people scene is derived from path first, then tags", () => {
  assert.equal(peopleScene(item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people"])), "work");
  assert.equal(peopleScene(item("/vault/life/people/人物-李四.md", "人物 - 李四", [])), "life");
  assert.equal(peopleScene(item("/vault/people/人物-王五.md", "人物 - 王五", ["work/people"])), "work");
  assert.equal(peopleScene(item("/vault/notes/a.md", "A", ["people"])), "");
  assert.equal(peopleScene(item("/vault/notes/a.md", "A", ["life/people"])), "life");
});

test("knowledge tree uses tag hierarchy when people-kb is disabled", () => {
  const items = [
    item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people", "张三"]),
    item("/vault/work/people/人物-李四.md", "人物 - 李四", ["work/people", "李四"]),
    item("/vault/work/coze/doc.md", "文档", ["work/coze"]),
    item("/vault/root.md", "根目录条目", []),
  ];
  const tree = buildKnowledgeTree(items, { peopleKbEnabled: false });
  assert.equal(tree.children.has(PEOPLE_FOLDER_LABEL), false);
  assert.equal(tree.children.has("people"), true);
  assert.deepEqual(tree.children.get("people").items.map(i => i.title), ["人物 - 张三"]);
  assert.deepEqual(tree.children.get("work").children.get("people").items.map(i => i.title), ["人物 - 李四"]);
  assert.deepEqual(tree.children.get("work").children.get("coze").items.map(i => i.title), ["文档"]);
  assert.deepEqual(tree.items.map(i => i.title), ["根目录条目"]);
});

test("knowledge tree groups all people items under 名片知识库 when people-kb is enabled", () => {
  const items = [
    item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people", "张三"]),
    item("/vault/work/people/人物-李四.md", "人物 - 李四", ["work/people", "李四"]),
    item("/vault/life/people/人物-王五.md", "人物 - 王五", []),
    item("/vault/people/人物-赵六.md", "人物 - 赵六", ["people", "赵六"]),
    item("/vault/work/coze/doc.md", "文档", ["work/coze"]),
  ];
  const tree = buildKnowledgeTree(items, { peopleKbEnabled: true });
  assert.equal(tree.children.has("people"), false);
  const work = tree.children.get("work");
  assert.equal(work.children.has("people"), false);
  assert.deepEqual(work.children.get("coze").items.map(i => i.title), ["文档"]);

  const people = tree.children.get(PEOPLE_FOLDER_LABEL);
  assert.equal(people.path, PEOPLE_FOLDER_LABEL);
  assert.deepEqual(people.items.map(i => i.title), ["人物 - 赵六"]);
  assert.deepEqual(people.children.get("work").items.map(i => i.title), ["人物 - 张三", "人物 - 李四"]);
  assert.deepEqual(people.children.get("life").items.map(i => i.title), ["人物 - 王五"]);
});

test("search path hints follow the same people grouping", () => {
  const zhang = item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people", "张三"]);
  const doc = item("/vault/work/coze/doc.md", "文档", ["work/coze"]);
  assert.deepEqual(groupSegments(zhang, true), [PEOPLE_FOLDER_LABEL, "work"]);
  assert.deepEqual(groupSegments(doc, true), ["work", "coze"]);
  assert.deepEqual(groupSegments(zhang, false), ["people"]);
});

test("folder helper functions count and collect nodes consistently", () => {
  const items = [
    item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people"]),
    item("/vault/work/people/人物-李四.md", "人物 - 李四", ["people"]),
    item("/vault/work/coze/doc.md", "文档", ["work/coze"]),
  ];
  const tree = buildKnowledgeTree(items, { peopleKbEnabled: true });
  const paths = new Set();
  collectFolderPaths(tree, paths);
  assert.deepEqual([...paths].sort(), ["work", "work/coze", PEOPLE_FOLDER_LABEL, `${PEOPLE_FOLDER_LABEL}/work`].sort());
  const counts = countFolderItems(tree);
  assert.equal(counts.get(PEOPLE_FOLDER_LABEL), 2);
  assert.equal(counts.get(`${PEOPLE_FOLDER_LABEL}/work`), 2);
  assert.equal(counts.get("work"), 1);
  assert.equal(counts.get("work/coze"), 1);
});

test("findKnowledgeFolder resolves nested paths and rejects missing ones", () => {
  const tree = buildKnowledgeTree([
    item("/vault/work/people/人物-张三.md", "人物 - 张三", ["people"]),
    item("/vault/work/coze/doc.md", "文档", ["work/coze"]),
  ], { peopleKbEnabled: true });
  assert.equal(findKnowledgeFolder(tree, ""), tree);
  assert.equal(findKnowledgeFolder(tree, PEOPLE_FOLDER_LABEL)?.name, PEOPLE_FOLDER_LABEL);
  assert.equal(findKnowledgeFolder(tree, `${PEOPLE_FOLDER_LABEL}/work`)?.items.length, 1);
  assert.equal(findKnowledgeFolder(tree, "work/coze")?.items[0].title, "文档");
  assert.equal(findKnowledgeFolder(tree, "missing"), undefined);
  assert.equal(findKnowledgeFolder(tree, "work/missing"), undefined);
});

test("firstFolderItem prefers direct items, then walks sorted children", () => {
  const direct = buildKnowledgeTree([
    item("/vault/work/b.md", "B 文档", ["work"]),
    item("/vault/work/a.md", "A 文档", ["work"]),
  ]);
  assert.equal(firstFolderItem(direct.children.get("work"))?.title, "A 文档");

  const nested = buildKnowledgeTree([
    item("/vault/work/z/doc.md", "子目录 Z", ["work/z"]),
    item("/vault/work/a/doc.md", "子目录 A", ["work/a"]),
    item("/vault/work/a/b.md", "子目录 A 第二篇", ["work/a"]),
  ]);
  assert.equal(firstFolderItem(nested.children.get("work"))?.title, "子目录 A");
  assert.equal(firstFolderItem(buildKnowledgeTree([])), undefined);
});
