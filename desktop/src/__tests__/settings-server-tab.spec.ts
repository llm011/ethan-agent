/**
 * 设置页结构与多 Server 切换契约。
 *
 * Server 连接已从设置页抽离到侧栏底部的 ServerSwitcher 悬浮菜单，
 * 本测试验证：
 * 1) 设置页不再包含「连接 / Server」子菜单及渲染分支；
 * 2) 菜单分组顺序与合并符合规范；
 * 3) 侧栏已接入 ServerSwitcher 与紧凑设置图标。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const settingsSrc = readFileSync(resolve(__dirname, "../components/settings-view.tsx"), "utf-8");
const sidebarSrc = readFileSync(resolve(__dirname, "../components/Sidebar.tsx"), "utf-8");

describe("设置页菜单结构与 Server 切换入口", () => {
  it("设置页不再包含 Server 连接子菜单", () => {
    expect(settingsSrc).not.toContain('id: "server"');
    expect(settingsSrc).not.toContain('activeTab === "server"');
  });

  it("基础配置按新顺序排列，且我的画像并入系统提示词、开放接口和调试合并", () => {
    const baseIdx = settingsSrc.indexOf('group: "基础配置"');
    const promptIdx = settingsSrc.indexOf('group: "系统提示词"');
    const apiDebugIdx = settingsSrc.indexOf('group: "开放接口和调试"');

    expect(baseIdx).toBeGreaterThan(-1);
    expect(promptIdx).toBeGreaterThan(baseIdx);
    expect(apiDebugIdx).toBeGreaterThan(promptIdx);

    const baseSection = settingsSrc.slice(baseIdx, promptIdx);
    const orderedIds = ["general", "providers", "plugins", "channels", "kernel", "voice", "fast-rules", "data"];
    let lastPos = -1;
    for (const id of orderedIds) {
      const pos = baseSection.indexOf(`id: "${id}"`);
      expect(pos, `缺少 ${id}`).toBeGreaterThan(lastPos);
      lastPos = pos;
    }

    expect(settingsSrc).not.toContain('group: "个人画像"');
    const promptSection = settingsSrc.slice(promptIdx, apiDebugIdx);
    expect(promptSection).toContain('id: "profile"');
  });

  it("侧栏底部接入 ServerSwitcher 与紧凑设置按钮", () => {
    expect(sidebarSrc).toContain("ServerSwitcher");
    expect(sidebarSrc).toContain('aria-label="设置 (Settings)"');
  });
});
