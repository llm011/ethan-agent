"use client";

import { useEffect, useRef, useState } from "react";
import { EditorContent, useEditor, useEditorState } from "@tiptap/react";
import {
  Bold, Italic, Strikethrough, Heading1, Heading2, Heading3,
  List, ListOrdered, ListTodo, Quote, Code, Link2, Undo2, Redo2,
} from "lucide-react";
import { isSafeMarkdownLink, markdownSourceReason, shareMarkdownExtensions } from "./share-markdown-format";
import { Textarea } from "../ui/textarea";
import { Input } from "../ui/input";

export interface WysiwygMarkdownEditorProps {
  value: string;
  onChange: (markdown: string) => void;
  className?: string;
  placeholder?: string;
  disabled?: boolean;
  ariaLabel?: string;
  minHeight?: number;
  maxHeight?: string;
  toolbarClassName?: string;
}

/**
 * 应用内使用的所见即所得 Markdown 编辑器（Tiptap）。
 * 支持工具栏按钮与 Markdown 快捷输入（如 `## ` 自动变二级标题），
 * 内容以 Markdown 字符串形式受控同步。
 */
export function WysiwygMarkdownEditor({
  value,
  onChange,
  className = "",
  placeholder = "输入 Markdown 内容...",
  disabled = false,
  ariaLabel = "编辑 Markdown 内容",
  minHeight = 160,
  maxHeight,
  toolbarClassName = "",
}: WysiwygMarkdownEditorProps) {
  const [linkOpen, setLinkOpen] = useState(false);
  const [link, setLink] = useState("");
  const [sourceMode, setSourceMode] = useState(false);
  const [reason, setReason] = useState<string | null>(null);
  const latest = useRef({ value, onChange, disabled });
  latest.current = { value, onChange, disabled };
  const lastEmitted = useRef<string | null>(null);
  const editor = useEditor({
    immediatelyRender: false,
    extensions: shareMarkdownExtensions(),
    content: "",
    contentType: "markdown",
    editable: !disabled,
    editorProps: {
      attributes: {
        role: "textbox",
        "aria-label": ariaLabel,
        "aria-multiline": "true",
        class: "wysiwyg-md-content",
        style: `min-height: ${minHeight}px`,
      },
    },
    onUpdate({ editor: instance }) {
      const next = instance.getMarkdown();
      lastEmitted.current = next;
      latest.current.onChange(next);
    },
  });

  const toolbar = useEditorState({
    editor,
    selector: ({ editor: instance }) => instance ? {
      bold: instance.isActive("bold"),
      italic: instance.isActive("italic"),
      strike: instance.isActive("strike"),
      h1: instance.isActive("heading", { level: 1 }),
      h2: instance.isActive("heading", { level: 2 }),
      h3: instance.isActive("heading", { level: 3 }),
      bullet: instance.isActive("bulletList"),
      ordered: instance.isActive("orderedList"),
      task: instance.isActive("taskList"),
      quote: instance.isActive("blockquote"),
      code: instance.isActive("codeBlock"),
      link: instance.isActive("link"),
      undo: instance.can().undo(),
      redo: instance.can().redo(),
    } : null,
  });

  useEffect(() => {
    if (!editor) return;
    editor.setEditable(!disabled, false);
  }, [editor, disabled]);

  useEffect(() => {
    if (!editor || value === lastEmitted.current) return;
    const warning = markdownSourceReason(editor, value);
    setReason(warning);
    if (warning) {
      setSourceMode(true);
      lastEmitted.current = value;
      return;
    }
    editor.chain().setContent(value, { contentType: "markdown", emitUpdate: false }).setMeta("addToHistory", false).run();
    lastEmitted.current = value;
  }, [editor, value]);

  const action = (
    label: string,
    icon: React.ReactNode,
    run: () => void,
    active = false,
    unavailable = false,
  ) => (
    <button
      type="button"
      title={label}
      aria-label={label}
      aria-pressed={active}
      disabled={disabled || !editor || unavailable}
      onMouseDown={(event) => event.preventDefault()}
      onClick={run}
      className={`inline-flex h-7 w-7 items-center justify-center rounded-md transition-colors ${
        active
          ? "bg-background text-foreground shadow-sm"
          : "text-muted-foreground hover:bg-background/80 hover:text-foreground"
      } disabled:opacity-40`}
    >
      {icon}
    </button>
  );

  return (
    <div
      className={`flex flex-col rounded-lg border border-border bg-background ${className}`}
      style={{ maxHeight }}
    >
      <div
        role="toolbar"
        aria-label="Markdown 格式"
        className={`flex shrink-0 flex-wrap items-center gap-0.5 border-b border-border bg-muted/40 p-1 ${toolbarClassName}`}
      >
        {action("粗体", <Bold className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleBold().run(), toolbar?.bold)}
        {action("斜体", <Italic className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleItalic().run(), toolbar?.italic)}
        {action("删除线", <Strikethrough className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleStrike().run(), toolbar?.strike)}
        <span className="mx-1 h-4 w-px bg-border" />
        {action("一级标题", <Heading1 className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleHeading({ level: 1 }).run(), toolbar?.h1)}
        {action("二级标题", <Heading2 className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleHeading({ level: 2 }).run(), toolbar?.h2)}
        {action("三级标题", <Heading3 className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleHeading({ level: 3 }).run(), toolbar?.h3)}
        <span className="mx-1 h-4 w-px bg-border" />
        {action("无序列表", <List className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleBulletList().run(), toolbar?.bullet)}
        {action("有序列表", <ListOrdered className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleOrderedList().run(), toolbar?.ordered)}
        {action("任务列表", <ListTodo className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleTaskList().run(), toolbar?.task)}
        {action("引用", <Quote className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleBlockquote().run(), toolbar?.quote)}
        {action("代码块", <Code className="h-3.5 w-3.5" />, () => editor?.chain().focus().toggleCodeBlock().run(), toolbar?.code)}
        {action("链接", <Link2 className="h-3.5 w-3.5" />, () => {
          setLink(editor?.getAttributes("link").href ?? "");
          setLinkOpen((open) => !open);
        }, toolbar?.link)}
        <span className="mx-1 h-4 w-px bg-border" />
        {action("撤销", <Undo2 className="h-3.5 w-3.5" />, () => editor?.chain().focus().undo().run(), false, !toolbar?.undo)}
        {action("重做", <Redo2 className="h-3.5 w-3.5" />, () => editor?.chain().focus().redo().run(), false, !toolbar?.redo)}
        <span className="mx-1 h-4 w-px bg-border" />
        <button
          type="button"
          aria-pressed={sourceMode}
          disabled={disabled || !editor}
          onClick={() => {
            if (!editor) return;
            if (!sourceMode) { setSourceMode(true); setLinkOpen(false); return; }
            const warning = markdownSourceReason(editor, value);
            setReason(warning);
            if (warning) return;
            editor.chain().setContent(value, { contentType: "markdown", emitUpdate: false }).setMeta("addToHistory", false).run();
            setSourceMode(false);
            lastEmitted.current = value;
          }}
          className={`rounded-md px-2 py-1 text-xs transition-colors ${
            sourceMode ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:bg-background/80 hover:text-foreground"
          } disabled:opacity-40`}
        >
          {sourceMode ? "所见即所得" : "源码"}
        </button>
      </div>
      {reason && <p role="status" className="shrink-0 border-b border-border bg-muted/40 px-3 py-1.5 text-xs text-muted-foreground">{reason}</p>}
      {linkOpen && !sourceMode && (
        <form
          className="flex shrink-0 items-center gap-2 border-b border-border bg-muted/20 px-2 py-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (disabled || !editor) return;
            const href = link.trim();
            if (href && !isSafeMarkdownLink(href)) return;
            if (href) editor.chain().focus().extendMarkRange("link").setLink({ href }).run();
            else editor.chain().focus().extendMarkRange("link").unsetLink().run();
            setLinkOpen(false);
          }}
        >
          <Input
            value={link}
            disabled={disabled}
            aria-label="链接地址"
            autoFocus
            onChange={(event) => setLink(event.target.value)}
            placeholder="https://…"
            className="h-7 flex-1 rounded-md border border-border bg-background px-2 text-xs outline-none focus-visible:border-ring"
          />
          <button type="submit" disabled={disabled} className="rounded-md bg-primary px-2 py-1 text-xs text-primary-foreground disabled:opacity-40">应用</button>
          <button type="button" onClick={() => setLinkOpen(false)} className="rounded-md px-2 py-1 text-xs text-muted-foreground hover:text-foreground">取消</button>
        </form>
      )}
      {sourceMode ? (
        <Textarea
          value={value}
          disabled={disabled}
          aria-label={`${ariaLabel}（Markdown 源码）`}
          placeholder={placeholder}
          onChange={(event) => {
            lastEmitted.current = event.target.value;
            onChange(event.target.value);
            if (editor) setReason(markdownSourceReason(editor, event.target.value));
          }}
          style={maxHeight ? { height: minHeight, minHeight: 0 } : { minHeight }}
          className={`w-full bg-transparent p-3 font-mono text-[13px] leading-relaxed outline-none field-sizing-fixed ${
            maxHeight
              ? "resize-none overflow-y-auto overscroll-contain border-0 rounded-none"
              : "resize-y"
          }`}
        />
      ) : (
        <div className={`relative ${maxHeight ? "min-h-0 overflow-y-auto overscroll-contain" : ""}`}>
          {!value && (
            <span className="pointer-events-none absolute left-4 top-3 text-sm text-muted-foreground">{placeholder}</span>
          )}
          <EditorContent editor={editor} />
        </div>
      )}
      <style>{`
        .wysiwyg-md-content { padding: 12px 16px; font-size: 14px; line-height: 1.65; outline: none; overflow-wrap: anywhere; }
        .wysiwyg-md-content > :first-child { margin-top: 0; }
        .wysiwyg-md-content > :last-child { margin-bottom: 0; }
        .wysiwyg-md-content p { margin: 0.4em 0; }
        .wysiwyg-md-content h1 { font-size: 1.45em; font-weight: 700; margin: 0.8em 0 0.4em; }
        .wysiwyg-md-content h2 { font-size: 1.25em; font-weight: 650; margin: 0.8em 0 0.4em; }
        .wysiwyg-md-content h3 { font-size: 1.1em; font-weight: 650; margin: 0.7em 0 0.35em; }
        .wysiwyg-md-content ul { list-style: disc; padding-left: 1.5em; margin: 0.4em 0; }
        .wysiwyg-md-content ol { list-style: decimal; padding-left: 1.5em; margin: 0.4em 0; }
        .wysiwyg-md-content li { margin: 0.2em 0; }
        .wysiwyg-md-content blockquote { border-left: 3px solid var(--border); padding-left: 12px; margin: 0.6em 0; color: var(--muted-foreground); }
        .wysiwyg-md-content pre { overflow-x: auto; white-space: pre; padding: 10px 12px; background: var(--muted); border-radius: 6px; margin: 0.6em 0; }
        .wysiwyg-md-content code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; background: var(--muted); border-radius: 3px; padding: 0.1em 0.3em; font-size: 0.9em; }
        .wysiwyg-md-content pre code { background: none; padding: 0; font-size: 0.9em; }
        .wysiwyg-md-content a { color: var(--primary); text-decoration: underline; }
        .wysiwyg-md-content hr { border: 0; border-top: 1px solid var(--border); margin: 0.8em 0; }
        .wysiwyg-md-content .ProseMirror-selectednode { outline: 2px solid var(--ring); }
        .wysiwyg-md-content [data-raw-html] { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.8em; color: var(--muted-foreground); background: var(--muted); border-radius: 4px; padding: 4px 8px; margin: 0.5em 0; white-space: pre-wrap; overflow-wrap: anywhere; }
      `}</style>
    </div>
  );
}
