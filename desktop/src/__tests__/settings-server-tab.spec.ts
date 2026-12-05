/**
 * 桌面端「Server」设置页契约。
 *
 * 2026-12-06 用户要求：Server 连接从「通用」里抽出来单独成页，并在侧栏可直达；
 * 切换 server 后旧 token 属于另一台服务，必须踢回登录页而不是满屏 401。
 *
 * 这里对源码做结构性断言（该页面依赖大量 REST 调用，挂载整棵树的成本不成比例）。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const src = readFileSync(resolve(__dirname, "../components/settings-view.tsx"), "utf-8");

function slice(start: string, end: string): string {
  const from = src.indexOf(start);
  expect(from, `找不到起点：${start}`).toBeGreaterThan(-1);
  const to = src.indexOf(end, from);
  expect(to, `找不到终点：${end}`).toBeGreaterThan(-1);
  return src.slice(from, to);
}

describe("设置页 Server 连接", () => {
  it("侧栏有独立的 Server 入口（桌面端）", () => {
    expect(src).toContain('{ id: "server" as TabId, label: "Server" }');
    expect(src).toContain('"general" | "server" | "data"');
  });

  it("Server 页有独立渲染分支", () => {
    const block = slice('activeTab === "server"', 'activeTab === "general"');
    expect(block).toContain("Server 连接");
    expect(block).toContain("Server 地址");
    expect(block).toContain("Access Token");
  });

  it("Server 地址不再留在「通用」页里", () => {
    const general = slice('activeTab === "general" && (', 'activeTab === "countdown"');
    expect(general).not.toContain("Server 地址");
    expect(general).toContain("通用设置");
  });

  it("切换 server 时清掉旧 token 并回登录页", () => {
    const block = slice('activeTab === "server"', 'activeTab === "general"');
    // 地址没变不能误踢人：onBlur 在单纯失焦时也会触发
    expect(block).toContain("if (m.getServerUrl() === serverUrl) return;");
    expect(block).toContain("logout();");
  });

  it("切 server 时清空输入框里的旧 token", () => {
    const block = slice('activeTab === "server"', 'activeTab === "general"');
    // logout() 只清 localStorage；受控 state 不清的话，下次打开设置仍显示上一台的 token
    expect(block).toContain('setServerToken("");');
  });
});
