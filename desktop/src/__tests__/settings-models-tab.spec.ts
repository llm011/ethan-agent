import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

// 「模型」页的结构契约。这几条挡住的是最容易悄悄退化的三件事：
// 1) 模型列表又跑回「通用」页（用户当初抱怨的就是这个入口错位）；
// 2) 模型块跑到 Provider 段下面（要求是模型在上、Provider 在下）；
// 3) 行内「测试」按钮被顺手删掉或接错接口。
const SRC = readFileSync(
  resolve(__dirname, "../components/settings-view.tsx"),
  "utf8",
);

function panel(tab: string): string {
  const start = SRC.indexOf(`{activeTab === "${tab}" && (`);
  expect(start).toBeGreaterThan(-1);
  // 下一个 activeTab 分支之前都算这个面板
  const next = SRC.indexOf("{activeTab === ", start + 10);
  return SRC.slice(start, next === -1 ? SRC.length : next);
}

describe("设置页「模型」页结构", () => {
  it("通用页不再包含模型列表管理", () => {
    expect(panel("general")).not.toContain("模型列表管理");
  });

  it("通用页仍保留默认模型选择，并指引到「模型」页", () => {
    const general = panel("general");
    expect(general).toContain("默认模型");
    expect(general).toContain("「模型」页");
  });

  it("模型页里模型列表排在 Provider 段之前", () => {
    const providers = panel("providers");
    const modelIdx = providers.indexOf("模型列表管理");
    const providerIdx = providers.indexOf("模型提供商配置") + providers.indexOf(">Provider<");
    expect(modelIdx).toBeGreaterThan(-1);
    // 模型段标题在前，Provider 分隔线在后
    const dividerIdx = providers.indexOf("border-t border-border/40 pt-6");
    expect(dividerIdx).toBeGreaterThan(modelIdx);
    expect(providers.lastIndexOf(">Provider<")).toBeGreaterThan(dividerIdx);
  });

  it("模型行有「测试」按钮且调的是 testModel", () => {
    const providers = panel("providers");
    expect(providers).toContain("testModel(m.provider, m.id)");
    expect(providers).toContain("测试中…");
    expect(providers).toContain("modelTestResult");
  });

  it("测试结果按 provider/id 常驻，不是 toast", () => {
    const providers = panel("providers");
    expect(providers).toContain("setModelTestResult((prev) => ({ ...prev, [key]: r }))");
    // 失败要能区分配置问题和上游问题
    expect(providers).toContain('error_kind === "config"');
  });
});
