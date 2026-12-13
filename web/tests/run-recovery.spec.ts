import { test, expect } from "@playwright/test";

// Only point this smoke at a disposable data directory; it cancels the seeded run.
const session = process.env.RECOVERY_E2E_SESSION;
const token = process.env.RECOVERY_E2E_TOKEN;
test.skip(!session || !token, "Provide an isolated recovery session and token");

test("persisted recovery requires confirmation and can be cancelled", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(({ token }) => {
    localStorage.setItem("ethan_token", token);
    document.cookie = `ethan_token=${encodeURIComponent(token)}; path=/`;
  }, { token: token! });
  await page.goto(`/chat/${session}/`);
  const panel = page.getByRole("region", { name: "持久恢复队列" });
  await expect(panel).toBeVisible();
  await expect(panel.getByText("需要确认", { exact: true })).toBeVisible();
  await expect(panel.getByText(/在途工具执行结果未知/)).toBeVisible();
  await expect(panel.getByRole("button", { name: "确认继续" })).toBeVisible();
  await panel.getByRole("button", { name: "取消自动恢复" }).click();
  await expect(panel.getByText("已取消自动恢复", { exact: true })).toBeVisible();
  await expect(panel.getByRole("button", { name: "取消自动恢复" })).toHaveCount(0);
  // 终态行只停留几秒（服务端永远返回终态行），之后必须自己消失；
  // 面板收起的条件是「没有行且在线」，所以整个区域都不该再出现。
  await expect(panel).toHaveCount(0, { timeout: 15_000 });
  await page.screenshot({ path: "/tmp/ethan-run-recovery-panel.png", fullPage: true });
  expect(errors).toEqual([]);
});
