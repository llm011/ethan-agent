import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ChatInput } from "@/components/chat/chat-input";

Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

const MAC_PLACEHOLDER = "输入消息… (Enter 换行，Cmd+Enter 发送，可直接粘贴图片)";
const WIN_PLACEHOLDER = "输入消息… (Enter 换行，Ctrl+Enter 发送，可直接粘贴图片)";

function defaultProps() {
  return {
    streaming: false,
    models: [{ id: "gpt-4", description: "GPT-4" }],
    selectedModel: "gpt-4",
    pendingFiles: [],
    quote: null,
    inputRef: { current: null },
    onModelChange: vi.fn(),
    onSend: vi.fn(),
    onFilesChange: vi.fn(),
    onQuoteCancel: vi.fn(),
  };
}

function mockNavigatorPlatform(value: string) {
  Object.defineProperty(window.navigator, "platform", { value, configurable: true });
}

async function renderExpanded(extraProps: Record<string, unknown> = {}) {
  const props = { ...defaultProps(), ...extraProps };
  render(<ChatInput {...props} />);
  fireEvent.click(screen.getByTitle("展开为 Markdown 编辑器"));
  await screen.findByRole("textbox", { name: "编辑消息" });
  return props;
}

beforeEach(() => mockNavigatorPlatform("MacIntel"));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ChatInput 展开态发送快捷键", () => {
  it("macOS 占位提示显示 Cmd+Enter，单独回车不发送", async () => {
    const props = await renderExpanded();
    expect(screen.getByText(MAC_PLACEHOLDER)).toBeInTheDocument();
    const editor = screen.getByRole("textbox", { name: "编辑消息" });
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(props.onSend).not.toHaveBeenCalled();
  });

  it("macOS 按 Cmd+Enter 触发发送", async () => {
    const props = await renderExpanded({ draft: "hello" });
    const editor = screen.getByRole("textbox", { name: "编辑消息" });
    fireEvent.keyDown(editor, { key: "Enter", metaKey: true });
    await waitFor(() => expect(props.onSend).toHaveBeenCalledTimes(1));
  });

  it("Windows 占位提示显示 Ctrl+Enter，Ctrl+Enter 触发发送", async () => {
    mockNavigatorPlatform("Win32");
    const props = await renderExpanded();
    expect(screen.getByText(WIN_PLACEHOLDER)).toBeInTheDocument();
    cleanup();
    render(<ChatInput {...props} draft="hello" />);
    fireEvent.click(screen.getByTitle("展开为 Markdown 编辑器"));
    const editor = await screen.findByRole("textbox", { name: "编辑消息" });
    fireEvent.keyDown(editor, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(props.onSend).toHaveBeenCalledTimes(1));
  });

  it("占位提示在输入内容后消失", async () => {
    const props = await renderExpanded();
    expect(screen.getByText(MAC_PLACEHOLDER)).toBeInTheDocument();
    // 受控 draft 有值时编辑器不再显示占位提示
    cleanup();
    render(<ChatInput {...props} draft="hello" />);
    fireEvent.click(screen.getByTitle("展开为 Markdown 编辑器"));
    await screen.findByRole("textbox", { name: "编辑消息" });
    await waitFor(() => expect(screen.queryByText(MAC_PLACEHOLDER)).toBeNull());
  });
});
