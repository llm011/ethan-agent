import { describe, it, expect, vi } from "vitest";
import { render, screen, act, fireEvent } from "@testing-library/react";
import { createRef } from "react";
import { ChatInput, type ChatInputHandle } from "@/components/chat/chat-input";

// Minimal props to render ChatInput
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

describe("ChatInput restoreInput", () => {
  it("restoreInput sets textarea value via imperative handle", async () => {
    const ref = createRef<ChatInputHandle>();

    render(<ChatInput ref={ref} {...defaultProps()} />);

    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(textarea.value).toBe("");

    act(() => {
      ref.current!.restoreInput("恢复的文本");
    });

    expect(textarea.value).toBe("恢复的文本");
  });

  it("restoreInput can be called multiple times", async () => {
    const ref = createRef<ChatInputHandle>();

    render(<ChatInput ref={ref} {...defaultProps()} />);

    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;

    act(() => {
      ref.current!.restoreInput("first");
    });
    expect(textarea.value).toBe("first");

    act(() => {
      ref.current!.restoreInput("second");
    });
    expect(textarea.value).toBe("second");
  });

  it("ref.current is available after mount", () => {
    const ref = createRef<ChatInputHandle>();

    render(<ChatInput ref={ref} {...defaultProps()} />);

    expect(ref.current).not.toBeNull();
    expect(typeof ref.current!.restoreInput).toBe("function");
  });
});

describe("ChatInput 停止按钮（跨端任务）", () => {
  it("本端无 SSE 但服务端该会话在跑时，也显示停止按钮并回调 onStop", async () => {
    const onStop = vi.fn();
    const ref = createRef<ChatInputHandle>();
    render(<ChatInput ref={ref} {...defaultProps()} streaming={false} serverRunning onStop={onStop} />);
    const btn = screen.getByTitle("停止生成");
    act(() => { btn.click(); });
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("本地流式与服务端运行都为假时不显示停止按钮", () => {
    const ref = createRef<ChatInputHandle>();
    render(<ChatInput ref={ref} {...defaultProps()} streaming={false} serverRunning={false} />);
    expect(screen.queryByTitle("停止生成")).toBeNull();
  });

  it("服务端该会话在跑时发送消息走排队回调而非直接发送", () => {
    const onSend = vi.fn();
    const onQueueSend = vi.fn();
    const ref = createRef<ChatInputHandle>();
    render(
      <ChatInput
        ref={ref}
        {...defaultProps()}
        streaming={false}
        serverRunning
        onSend={onSend}
        onQueueSend={onQueueSend}
      />,
    );
    const textarea = screen.getByRole("textbox");
    act(() => {
      fireEvent.change(textarea, { target: { value: "queued message" } });
    });
    const sendBtn = screen.getByTitle("排队发送");
    act(() => {
      sendBtn.click();
    });
    expect(onQueueSend).toHaveBeenCalledWith("queued message", undefined);
    expect(onSend).not.toHaveBeenCalled();
  });
});
