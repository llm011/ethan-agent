import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ServerSwitcher } from "@ethan/shared/components/server-switcher";
import { saveServerProfile } from "@ethan/shared/lib/server-profiles";

// ServerSwitcher 的编辑能力契约：
// - 每个连接条目都有「编辑」入口，点开后表单预填该连接的 name/url/token；
// - 编辑非当前连接并通过校验后只保存，不触发 onSwitched；
// - 编辑当前连接保存后会重新应用并触发 onSwitched。
// verifyServerConnection 走 fetch，这里 mock 成成功。
vi.stubGlobal(
  "fetch",
  vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 200 })),
);

describe("ServerSwitcher 编辑连接", () => {
  beforeEach(() => {
    localStorage.clear();
    saveServerProfile({
      id: "default",
      name: "本机",
      url: "http://127.0.0.1:8900",
      token: "tok-default",
    });
    saveServerProfile({
      id: "srv_remote",
      name: "远程",
      url: "https://remote.example.com",
      token: "tok-remote",
    });
    localStorage.setItem("ethan_active_server_id", "default");
    vi.mocked(fetch).mockClear();
  });

  it("编辑非当前连接：预填并保存，不触发切换回调", async () => {
    const onSwitched = vi.fn();
    render(
      <ServerSwitcher
        fallbackUrl="http://127.0.0.1:8900"
        fallbackToken="tok-default"
        onSwitched={onSwitched}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /切换 Server/ }));
    fireEvent.click(screen.getByRole("button", { name: "编辑 远程" }));

    const nameInput = screen.getByDisplayValue("远程");
    expect(screen.getByDisplayValue("https://remote.example.com")).toBeTruthy();
    expect(screen.getByDisplayValue("tok-remote")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "编辑 Server 连接" })).toBeTruthy();

    fireEvent.change(nameInput, { target: { value: "远程改名" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const stored = JSON.parse(localStorage.getItem("ethan_server_profiles") || "[]");
    const remote = stored.find((p: { id: string }) => p.id === "srv_remote");
    expect(remote.name).toBe("远程改名");
    expect(remote.url).toBe("https://remote.example.com");
    // 编辑非当前连接不应触发重启/切换
    expect(onSwitched).not.toHaveBeenCalled();
  });

  it("编辑当前连接的 url/token：保存后重新应用并触发 onSwitched", async () => {
    const onSwitched = vi.fn();
    render(
      <ServerSwitcher
        fallbackUrl="http://127.0.0.1:8900"
        fallbackToken="tok-default"
        onSwitched={onSwitched}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /切换 Server/ }));
    fireEvent.click(screen.getByRole("button", { name: "编辑 本机" }));
    const tokenInput = screen.getByDisplayValue("tok-default");
    fireEvent.change(tokenInput, { target: { value: "tok-rotated" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(onSwitched).toHaveBeenCalledTimes(1));
    expect(localStorage.getItem("ethan_token")).toBe("tok-rotated");
  });

  it("验证中关闭弹窗：验证回来后不再保存/切换", async () => {
    // 让 verify 的 fetch 挂住，直到测试放行
    let resolveFetch: (r: Response) => void = () => {};
    vi.mocked(fetch).mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const onSwitched = vi.fn();
    render(
      <ServerSwitcher
        fallbackUrl="http://127.0.0.1:8900"
        fallbackToken="tok-default"
        onSwitched={onSwitched}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /切换 Server/ }));
    fireEvent.click(screen.getByRole("button", { name: "编辑 本机" }));
    fireEvent.change(screen.getByDisplayValue("tok-default"), {
      target: { value: "tok-rotated" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(screen.getByText("验证中...")).toBeTruthy();

    // 验证途中通过 X 关闭弹窗
    fireEvent.click(screen.getByRole("button", { name: /close/i }));
    expect(screen.queryByRole("dialog")).toBeNull();

    // 验证此时才返回成功
    resolveFetch(
      new Response(JSON.stringify({ ok: true }), { status: 200 }),
    );
    await new Promise((r) => setTimeout(r, 50));

    expect(onSwitched).not.toHaveBeenCalled();
    expect(localStorage.getItem("ethan_token")).not.toBe("tok-rotated");
  });

  it("只改当前连接的名称：不触发 onSwitched（连接参数未变）", async () => {
    const onSwitched = vi.fn();
    render(
      <ServerSwitcher
        fallbackUrl="http://127.0.0.1:8900"
        fallbackToken="tok-default"
        onSwitched={onSwitched}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /切换 Server/ }));
    fireEvent.click(screen.getByRole("button", { name: "编辑 本机" }));
    fireEvent.change(screen.getByDisplayValue("本机"), {
      target: { value: "家里的" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(onSwitched).not.toHaveBeenCalled();
    const stored = JSON.parse(localStorage.getItem("ethan_server_profiles") || "[]");
    expect(stored[0].name).toBe("家里的");
  });
});
