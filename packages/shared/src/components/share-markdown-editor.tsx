"use client";

import { useEffect, useRef, useState } from "react";
import { EditorContent, useEditor, useEditorState } from "@tiptap/react";
import { isSafeMarkdownLink, markdownSourceReason, pasteMarkdownAtSelection, shareMarkdownExtensions } from "./share-markdown-format";
import { Textarea } from "../ui/textarea";
import { Input } from "../ui/input";

export interface ShareMarkdownEditorProps {
  value: string;
  onChange: (markdown: string) => void;
  className?: string;
  placeholder?: string;
  disabled?: boolean;
  ariaLabel?: string;
}

/** Controlled Markdown editor. Unsupported content stays byte-for-byte in source mode. */
export function ShareMarkdownEditor({
  value, onChange, className = "", placeholder = "编辑分享内容…", disabled = false,
  ariaLabel = "编辑分享内容",
}: ShareMarkdownEditorProps) {
  const [sourceMode, setSourceMode] = useState(false);
  const [reason, setReason] = useState<string | null>(null);
  const [linkOpen, setLinkOpen] = useState(false);
  const [link, setLink] = useState("");
  const [linkError, setLinkError] = useState(false);
  const latest = useRef({ value, onChange, sourceMode, disabled });
  latest.current = { value, onChange, sourceMode, disabled };
  const lastEmitted = useRef<string | null>(null);
  const sourceRef = useRef<HTMLTextAreaElement>(null);
  const editor = useEditor({
    immediatelyRender: false,
    extensions: shareMarkdownExtensions(),
    content: "",
    contentType: "markdown",
    editable: !disabled,
    editorProps: {
      attributes: { role: "textbox", "aria-label": ariaLabel, "aria-multiline": "true", class: "share-markdown-content" },
      handlePaste(view, event) {
        // Never accept clipboard HTML (including event handlers, styles or remote images).
        // Plain text is parsed solely as Markdown through our allowlisted schema.
        const text = event.clipboardData?.getData("text/plain");
        event.preventDefault();
        if (!text || latest.current.disabled) return true;
        const instance = view.dom && editorRef.current;
        if (!instance) return true;
        const warning = markdownSourceReason(instance, text);
        if (warning) {
          const next = pasteMarkdownAtSelection(instance, text);
          setReason(warning);
          setSourceMode(true);
          lastEmitted.current = next;
          latest.current.onChange(next);
        } else {
          instance.commands.insertContent(text, { contentType: "markdown" });
        }
        return true;
      },
      handleDrop(_view, event) { event.preventDefault(); return true; },
    },
    onUpdate({ editor: instance }) {
      if (latest.current.sourceMode) return;
      const next = instance.getMarkdown();
      lastEmitted.current = next;
      latest.current.onChange(next);
    },
  });
  const editorRef = useRef(editor);
  editorRef.current = editor;
  const toolbar = useEditorState({
    editor,
    selector: ({ editor: instance }) => instance ? {
      bold: instance.isActive("bold"), italic: instance.isActive("italic"),
      strike: instance.isActive("strike"), code: instance.isActive("codeBlock"),
      bullet: instance.isActive("bulletList"), ordered: instance.isActive("orderedList"),
      task: instance.isActive("taskList"), quote: instance.isActive("blockquote"),
      undo: instance.can().undo(), redo: instance.can().redo(),
    } : null,
  });

  useEffect(() => {
    if (!editor) return;
    editor.setEditable(!disabled, false);
    editor.setOptions({ editorProps: { ...editor.options.editorProps, attributes: {
      ...editor.options.editorProps.attributes, "aria-label": ariaLabel,
    } } });
  }, [editor, disabled, ariaLabel]);

  useEffect(() => {
    if (!editor || value === lastEmitted.current) return;
    const warning = markdownSourceReason(editor, value);
    setReason(warning);
    if (warning) setSourceMode(true);
    else editor.chain().setContent(value, { contentType: "markdown", emitUpdate: false }).setMeta("addToHistory", false).run();
  }, [editor, value]);

  useEffect(() => {
    const textarea = sourceRef.current;
    if (textarea) {
      textarea.style.height = "auto";
      textarea.style.height = `${Math.max(160, textarea.scrollHeight)}px`;
    }
  }, [value, sourceMode]);

  const switchMode = () => {
    if (!editor) return;
    if (!sourceMode) { setSourceMode(true); setLinkOpen(false); return; }
    const warning = markdownSourceReason(editor, value);
    setReason(warning);
    if (warning) return;
    editor.chain().setContent(value, { contentType: "markdown", emitUpdate: false }).setMeta("addToHistory", false).run();
    setSourceMode(false);
  };
  const action = (label: string, run: () => void, active = false, unavailable = false) => (
    <button type="button" title={label} aria-label={label} aria-pressed={active}
      disabled={disabled || !editor || sourceMode || unavailable}
      onMouseDown={(event) => event.preventDefault()} onClick={run}>{label}</button>
  );

  return (
    <div className={`share-markdown-editor ${className}`} data-share-control="true">
      <div className="share-markdown-toolbar" role="toolbar" aria-label="Markdown 格式">
        {action("粗体", () => editor?.chain().focus().toggleBold().run(), toolbar?.bold)}
        {action("斜体", () => editor?.chain().focus().toggleItalic().run(), toolbar?.italic)}
        {action("删除线", () => editor?.chain().focus().toggleStrike().run(), toolbar?.strike)}
        {action("标题", () => editor?.chain().focus().toggleHeading({ level: 2 }).run(), editor?.isActive("heading"))}
        {action("无序列表", () => editor?.chain().focus().toggleBulletList().run(), toolbar?.bullet)}
        {action("有序列表", () => editor?.chain().focus().toggleOrderedList().run(), toolbar?.ordered)}
        {action("任务列表", () => editor?.chain().focus().toggleTaskList().run(), toolbar?.task)}
        {action("引用", () => editor?.chain().focus().toggleBlockquote().run(), toolbar?.quote)}
        {action("代码块", () => editor?.chain().focus().toggleCodeBlock().run(), toolbar?.code)}
        {action("链接", () => { setLink(editor?.getAttributes("link").href ?? ""); setLinkError(false); setLinkOpen(true); })}
        {action("表格", () => editor?.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run())}
        {editor?.isActive("table") && <>
          {action("加行", () => editor.chain().focus().addRowAfter().run())}
          {action("加列", () => editor.chain().focus().addColumnAfter().run())}
          {action("删除表格", () => editor.chain().focus().deleteTable().run())}
        </>}
        {action("撤销", () => editor?.chain().focus().undo().run(), false, !toolbar?.undo)}
        {action("重做", () => editor?.chain().focus().redo().run(), false, !toolbar?.redo)}
        <button type="button" aria-pressed={sourceMode} disabled={disabled || !editor} onClick={switchMode}>
          {sourceMode ? "所见即所得" : "源码"}
        </button>
      </div>
      {reason && <p className="share-markdown-notice" role="status">{reason}</p>}
      {linkOpen && !sourceMode && <form className="share-markdown-link" onSubmit={(event) => {
        event.preventDefault();
        if (disabled || !editor) return;
        const href = link.trim();
        if (href && !isSafeMarkdownLink(href)) { setLinkError(true); return; }
        if (href) editor.chain().focus().extendMarkRange("link").setLink({ href }).run();
        else editor.chain().focus().extendMarkRange("link").unsetLink().run();
        setLinkOpen(false);
      }}>
        <label>链接地址<Input value={link} disabled={disabled} aria-label="链接地址" autoFocus
          onChange={(event) => { setLink(event.target.value); setLinkError(false); }} placeholder="https://…" /></label>
        <button type="submit" disabled={disabled}>应用</button>
        <button type="button" onClick={() => setLinkOpen(false)}>取消</button>
        {linkError && <span role="alert">请使用安全的 http、https、mailto 或相对链接。</span>}
      </form>}
      {sourceMode ? <Textarea ref={sourceRef} className="share-markdown-source field-sizing-fixed" value={value}
        disabled={disabled} aria-label={`${ariaLabel}（Markdown 源码）`} placeholder={placeholder}
        onChange={(event) => {
          lastEmitted.current = event.target.value;
          onChange(event.target.value);
          if (editor) setReason(markdownSourceReason(editor, event.target.value));
        }} /> : <div data-placeholder={placeholder}><EditorContent editor={editor} /></div>}
    </div>
  );
}
