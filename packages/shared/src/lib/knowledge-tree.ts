/**
 * 知识库目录树构建（Web + Desktop 共用，可单测）。
 *
 * 常规条目按 tags[0] 的层级标签（如 "work/coze/prd"）分组，与
 * filesystem/Obsidian/Notion 的多层级落点打平；无标签的条目落根目录。
 *
 * 名片（people）条目有两条识别依据：source 路径里的 `people/` 目录，或 tags
 * 命中 `people` 或带 scene 前缀的 `work/people` / `life/people`。people-kb
 * 插件启用时，这些条目统一收进顶层
 * 「名片知识库」目录（按 work/life 再分一层），避免同一批档案散落在
 * `people` 和 `work/people` 两个目录里；插件未启用时退回原来的 tags 分组，
 * 数据不会从树里消失。
 */

export interface KnowledgeTreeItem {
  source: string;
  title: string;
  tags?: string[];
}

export interface KnowledgeTreeNode<T extends KnowledgeTreeItem = KnowledgeTreeItem> {
  name: string;
  path: string; // 到该节点的完整路径（用于展开态 key）
  children: Map<string, KnowledgeTreeNode<T>>;
  items: T[]; // 直接挂在该目录下的条目
}

export const PEOPLE_FOLDER_LABEL = "名片知识库";

export function newNode<T extends KnowledgeTreeItem>(name: string, path: string): KnowledgeTreeNode<T> {
  return { name, path, children: new Map(), items: [] };
}

function pathSegments(source: string): string[] {
  return source
    .replace(/\\/g, "/")
    .split("/")
    .map(s => s.trim())
    .filter(Boolean);
}

/**
 * source 是否位于 people 目录下。只认文件的直接父目录，避免 vault 根或其上级
 * 恰好也叫 people 时把整个库都判成名片。
 */
function hasPeoplePathSegment(source: string): boolean {
  const segs = pathSegments(source);
  return segs.length >= 2 && segs[segs.length - 2].toLowerCase() === "people";
}

/** tags 只认 people-kb 规范里的 `people` / `work/people` / `life/people`。 */
function peopleTagScene(tag: string): { matched: boolean; scene: string } {
  const normalized = tag
    .trim()
    .split("/")
    .map(s => s.trim().toLowerCase())
    .filter(Boolean)
    .join("/");
  if (normalized === "people") return { matched: true, scene: "" };
  if (normalized === "work/people") return { matched: true, scene: "work" };
  if (normalized === "life/people") return { matched: true, scene: "life" };
  return { matched: false, scene: "" };
}

function hasPeopleTag(tags: string[] | undefined): boolean {
  return (tags ?? []).some((raw) => peopleTagScene(raw).matched);
}

export function isPeopleKnowledgeItem(item: KnowledgeTreeItem): boolean {
  return hasPeoplePathSegment(item.source) || hasPeopleTag(item.tags);
}

/** 名片条目所属场景（work / life），无法判断时返回空字符串。 */
export function peopleScene(item: KnowledgeTreeItem): string {
  const segs = pathSegments(item.source);
  if (hasPeoplePathSegment(item.source)) {
    const prev = segs[segs.length - 3]?.toLowerCase();
    if (prev === "work" || prev === "life") return prev;
  }
  for (const raw of item.tags ?? []) {
    const tag = peopleTagScene(raw);
    if (tag.matched && tag.scene) return tag.scene;
  }
  return "";
}

export function groupSegments(item: KnowledgeTreeItem, peopleKbEnabled = false): string[] {
  if (peopleKbEnabled && isPeopleKnowledgeItem(item)) {
    const scene = peopleScene(item);
    return scene ? [PEOPLE_FOLDER_LABEL, scene] : [PEOPLE_FOLDER_LABEL];
  }
  const tag = item.tags?.[0]?.trim();
  if (!tag) return [];
  return tag.split("/").map(s => s.trim()).filter(Boolean);
}

export function buildKnowledgeTree<T extends KnowledgeTreeItem>(
  items: T[],
  options: { peopleKbEnabled?: boolean } = {},
): KnowledgeTreeNode<T> {
  const root = newNode<T>("", "");
  for (const item of items) {
    const segs = groupSegments(item, options.peopleKbEnabled);
    let node = root;
    let acc = "";
    for (const seg of segs) {
      acc = acc ? `${acc}/${seg}` : seg;
      let child = node.children.get(seg);
      if (!child) {
        child = newNode<T>(seg, acc);
        node.children.set(seg, child);
      }
      node = child;
    }
    node.items.push(item);
  }
  return root;
}

/** 收集所有 folder path，用于「默认全部展开」。 */
export function collectFolderPaths(node: KnowledgeTreeNode, acc: Set<string>): void {
  for (const child of node.children.values()) {
    acc.add(child.path);
    collectFolderPaths(child, acc);
  }
}

/** 一次性算出每个目录（含子目录）的条目总数，供渲染计数使用。 */
export function countFolderItems(node: KnowledgeTreeNode, acc: Map<string, number> = new Map()): Map<string, number> {
  function count(current: KnowledgeTreeNode): number {
    let n = current.items.length;
    for (const child of current.children.values()) n += count(child);
    if (current.path) acc.set(current.path, n);
    return n;
  }
  count(node);
  return acc;
}

/** 按 folder path 找到对应目录节点；路径不存在时返回 undefined。 */
export function findKnowledgeFolder<T extends KnowledgeTreeItem>(
  root: KnowledgeTreeNode<T>,
  path: string,
): KnowledgeTreeNode<T> | undefined {
  if (!path) return root;
  let node: KnowledgeTreeNode<T> | undefined = root;
  for (const seg of path.split("/")) {
    node = node.children.get(seg);
    if (!node) return undefined;
  }
  return node;
}

/**
 * 取目录里用于卡片封面的第一个条目：优先直接挂在该目录下的条目，否则按
 * 目录名递归取第一个子目录的条目。条目按标题排序，保证排序结果稳定。
 */
export function firstFolderItem<T extends KnowledgeTreeItem>(
  node: KnowledgeTreeNode<T>,
): T | undefined {
  const direct = [...node.items].sort((a, b) => a.title.localeCompare(b.title));
  if (direct.length > 0) return direct[0];
  const folders = Array.from(node.children.values()).sort((a, b) => a.name.localeCompare(b.name));
  for (const child of folders) {
    const found = firstFolderItem(child);
    if (found) return found;
  }
  return undefined;
}
