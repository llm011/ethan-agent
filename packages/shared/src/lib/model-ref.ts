/**
 * 模型标识（model ref）归一化。
 *
 * 系统里模型有两种写法：
 *  - 裸 id：`ssd`、`kimi-k3`（历史配置 / 旧会话）
 *  - 全限定：`buddy-proxy/ssd`（provider/id，无歧义）
 *
 * 当同一个 id 被多个 provider 上报时，裸 id 有歧义，必须让用户显式选 provider；
 * 唯一命中时则可以安全升级成全限定。设置页落库 / 聊天初始化都应尽量存全限定，
 * 避免「默认模型是 ssd，新建会话却落到 models[0]」这类串号。
 */

export interface ModelRefLike {
  id: string;
  provider?: string;
}

/** 全限定标识：有 provider 就拼 `provider/id`，否则退回裸 id。 */
export function fullModelId(m: ModelRefLike): string {
  return m.provider ? `${m.provider}/${m.id}` : m.id;
}

/**
 * 把任意存储值（裸 id 或 provider/id）解析成无歧义的全限定值。
 *
 * - 空值原样返回（表示「跟随默认」）；
 * - 已经是 provider/id 且能在列表里找到 → 原样；
 * - 裸 id 唯一命中某个模型 → 升级为 provider/id；
 * - 裸 id 命中多个 provider → 原样返回（保留歧义，交给选择器/提示让用户指定）；
 * - 列表里找不到 → 原样返回（可能是尚未拉到的新模型，不要擅自改写）。
 */
export function normalizeModelRef(value: string | null | undefined, models: ModelRefLike[]): string {
  const v = (value ?? "").trim();
  if (!v) return "";
  if (models.some((m) => fullModelId(m) === v)) return v;
  const hits = models.filter((m) => m.id === v);
  if (hits.length === 1) return fullModelId(hits[0]);
  return v;
}

/**
 * 判断一个存储值是否指向多个 provider 下的同名模型（歧义）。
 * 已经是 provider/id 的值不会歧义。
 */
export function isAmbiguousModelRef(value: string | null | undefined, models: ModelRefLike[]): boolean {
  const v = (value ?? "").trim();
  if (!v || v.includes("/")) return false;
  return models.filter((m) => m.id === v).length > 1;
}
