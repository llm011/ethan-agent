import remarkGfm from "remark-gfm";
import remarkBreaks from "remark-breaks";
import type { Options } from "react-markdown";

// 中文文本里的区间/近似写法大量使用单波浪线（1~2、10~20），GFM 默认会把成对的
// 单个 `~` 也解析成删除线，导致正常内容被划掉。整个产品只把 `~~text~~` 当作
// 删除线，单波浪线一律按普通文本渲染。
type RemarkPlugins = NonNullable<Options["remarkPlugins"]>;
const remarkGfmNoSingleTilde = [[remarkGfm, { singleTilde: false }]] as unknown as RemarkPlugins;

/** 供 ReactMarkdown 使用的统一 GFM 配置（支持额外追加插件与单换行断行）。 */
export function markdownRemarkPlugins(
  extra: RemarkPlugins = [],
  options?: { breaks?: boolean },
): RemarkPlugins {
  return [
    ...remarkGfmNoSingleTilde,
    ...(options?.breaks ? [remarkBreaks] : []),
    ...extra,
  ];
}
