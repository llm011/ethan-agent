import { ArrowLeft, FileText, Folder } from "lucide-react";
import { cn } from "../lib/utils";
import {
  countFolderItems,
  firstFolderItem,
  type KnowledgeTreeNode,
  type KnowledgeTreeItem,
} from "../lib/knowledge-tree";

export interface KnowledgePreviewItem extends KnowledgeTreeItem {
  content?: string;
}

export interface KnowledgeFolderGridProps<T extends KnowledgePreviewItem = KnowledgePreviewItem> {
  node: KnowledgeTreeNode<T>;
  /** 当前目录显示名，用于面包屑/返回按钮。 */
  folderName: string;
  selectedSource?: string | null;
  onBack?: () => void;
  onOpenFolder: (node: KnowledgeTreeNode<T>) => void;
  onOpenItem: (item: T) => void;
}

/** 卡片封面用的轻量纯文本预览：去掉常见 Markdown 标记并压成单行/短行。 */
export function knowledgePreviewText(item: KnowledgePreviewItem | undefined, maxChars = 160): string {
  if (!item) return "";
  const content = (item.content ?? "").trim();
  const plain = (content || item.title)
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s*/gm, "")
    .replace(/[*_`>~-]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return plain.length > maxChars ? `${plain.slice(0, maxChars)}…` : plain;
}

function FolderThumb({ item }: { item?: KnowledgePreviewItem }) {
  const title = item?.title ?? "";
  const preview = knowledgePreviewText(item, 90);
  return (
    <div
      aria-hidden="true"
      className="relative mx-3 h-32 overflow-hidden rounded-t-xl border border-border/60 bg-muted/60 px-3 pt-3 shadow-inner"
    >
      <div className="absolute left-4 right-4 top-6 h-28 rotate-[3deg] rounded-lg border border-border/50 bg-card/80 shadow-sm" />
      <div className="absolute left-3 right-5 top-4 h-28 -rotate-[2deg] rounded-lg border border-border/50 bg-card/90 shadow-sm" />
      <div className="relative h-24 overflow-hidden rounded-lg border border-border/60 bg-card px-3 py-2 shadow-sm">
        {item ? (
          <>
            <div className="truncate text-[11px] font-semibold leading-4 text-foreground/90">{title}</div>
            <div className="mt-1 text-[9px] leading-3 text-muted-foreground">
              {preview.split(/(?<=[。！？.!?\s])/).slice(0, 6).join("")}
            </div>
            <div className="pointer-events-none absolute inset-x-0 bottom-0 h-8 bg-gradient-to-t from-card to-transparent" />
          </>
        ) : (
          <div className="flex h-full items-center justify-center text-[10px] text-muted-foreground">
            空文件夹
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * 知识库目录的卡片视图：子目录显示为叠放文件的文件夹卡片，直接条目显示为
 * 带正文预览的笔记卡片。Web / Desktop 共用。
 */
export function KnowledgeFolderGrid<T extends KnowledgePreviewItem>({
  node,
  folderName,
  selectedSource,
  onBack,
  onOpenFolder,
  onOpenItem,
}: KnowledgeFolderGridProps<T>) {
  const folders = Array.from(node.children.values()).sort((a, b) => a.name.localeCompare(b.name));
  const items = [...node.items].sort((a, b) => a.title.localeCompare(b.title));
  const counts = countFolderItems(node);

  return (
    <div className="mx-auto w-full max-w-6xl pb-20">
      <div className="mb-4 flex items-center gap-2">
        {onBack && (
          <button
            type="button"
            onClick={onBack}
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            title="返回上一级"
            aria-label="返回上一级"
          >
            <ArrowLeft className="h-4 w-4" />
          </button>
        )}
        <h3 className="truncate text-sm font-semibold">{folderName}</h3>
        <span className="text-xs text-muted-foreground">
          {folders.length > 0 ? `${folders.length} 个文件夹 · ` : ""}
          {items.length} 项
        </span>
      </div>

      <div className="grid grid-cols-[repeat(auto-fill,minmax(190px,1fr))] gap-4">
        {folders.map((child) => {
          const count = counts.get(child.path) ?? 0;
          return (
            <button
              key={child.path}
              type="button"
              onClick={() => onOpenFolder(child)}
              className="group flex flex-col overflow-hidden rounded-2xl border border-border/60 bg-card text-left shadow-sm transition-all hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-md"
              title={`打开 ${child.name}`}
            >
              <FolderThumb item={firstFolderItem(child)} />
              <div className="flex items-center justify-between gap-2 px-3.5 py-3">
                <span className="flex min-w-0 items-center gap-2">
                  <Folder className="h-4 w-4 shrink-0 text-primary/70" />
                  <span className="truncate text-sm font-semibold">{child.name}</span>
                </span>
                <span className="shrink-0 text-[11px] text-muted-foreground">{count} 项</span>
              </div>
            </button>
          );
        })}

        {items.map((item) => (
          <button
            key={item.source}
            type="button"
            onClick={() => onOpenItem(item)}
            className={cn(
              "flex flex-col rounded-2xl border bg-card p-3.5 text-left shadow-sm transition-all hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-md",
              selectedSource === item.source
                ? "border-primary/60 ring-1 ring-primary/30"
                : "border-border/60",
            )}
            title={`打开 ${item.title}`}
          >
            <span className="mb-2 flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
              <FileText className="h-3.5 w-3.5 shrink-0" />
              <span className="truncate">{item.title}</span>
            </span>
            <span className="line-clamp-6 whitespace-pre-wrap break-words text-xs leading-5 text-foreground/80">
              {knowledgePreviewText(item, 260) || "（暂无内容）"}
            </span>
          </button>
        ))}
      </div>

      {folders.length === 0 && items.length === 0 && (
        <div className="py-16 text-center text-sm text-muted-foreground">这个目录还是空的</div>
      )}
    </div>
  );
}
