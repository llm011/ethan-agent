import { test, expect } from "@playwright/test";

// Opt in against a disposable backend; never create reminders in a live store.
const api = process.env.AGENDA_E2E_API;
const token = process.env.AGENDA_E2E_TOKEN;
test.skip(!api || !token, "Set AGENDA_E2E_API and AGENDA_E2E_TOKEN for an isolated server");

test("Agenda batch, ordered tags, filtering and editing", async ({ page, request }) => {
  const prefix = `Agenda验收${Date.now()}`;
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  const auth = { Authorization: `Bearer ${token}` };
  const createdIds: string[] = [];
  await page.addInitScript(({ token }) => {
    localStorage.setItem("ethan_token", token);
    document.cookie = `ethan_token=${encodeURIComponent(token)}; path=/`;
  }, { token: token! });
  try {
    await page.goto("/agenda/");
    await expect(page.getByRole("heading", { name: "日程 (Agenda)" })).toBeVisible();
    await page.getByRole("button", { name: "批量添加", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("批量导入文本").fill([
      `2099-12-10 09:00|${prefix}接口确认|确认交付时间|${prefix}项目A,工作|desktop`,
      `2099-12-11 17:00|${prefix}测试收尾|给出测试结论|${prefix}项目B,工作|desktop`,
      `2099-12-12 12:00|${prefix}生活提醒|无标签提醒||desktop`,
    ].join("\n"));
    await dialog.getByRole("button", { name: "生成预览" }).click();
    await expect(dialog.getByLabel("日程标题")).toHaveCount(3);
    await dialog.getByLabel("日程描述").first().fill("确认交付时间与依赖风险");
    await dialog.getByRole("button", { name: "一次添加 3 条" }).click();
    await expect(dialog).not.toBeVisible();
    const listed = await request.get(`${api}/agenda`, { headers: auth });
    expect(listed.ok()).toBeTruthy();
    const events = (await listed.json()).events.filter((e: { title: string }) => e.title.startsWith(prefix));
    createdIds.push(...events.map((e: { id: string }) => e.id));
    expect(events).toHaveLength(3);
    expect(events[0].tags).toEqual([`${prefix}项目A`, "工作"]);
    expect(events[0].note).toBe("确认交付时间与依赖风险");
    expect(events[0].notification_channels).toEqual(["desktop"]);
    await page.getByRole("button", { name: `${prefix}项目A`, exact: true }).first().click();
    await expect(page.getByLabel(`勾选日程 ${prefix}接口确认`)).toBeVisible();
    await expect(page.getByLabel(`勾选日程 ${prefix}测试收尾`)).toHaveCount(0);
    await page.getByRole("button", { name: "未分类", exact: true }).click();
    await expect(page.getByLabel(`勾选日程 ${prefix}生活提醒`)).toBeVisible();
    await expect(page.getByLabel(`勾选日程 ${prefix}接口确认`)).toHaveCount(0);
    await page.getByRole("button", { name: "全部标签", exact: true }).click();
    const row = page.locator("div.group").filter({ has: page.getByLabel(`勾选日程 ${prefix}接口确认`) });
    await row.hover();
    await row.getByRole("button", { name: "编辑", exact: true }).click();
    await dialog.getByRole("button", { name: "前移 工作", exact: true }).click();
    await dialog.getByRole("button", { name: "保存", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    const updated = await request.get(`${api}/agenda`, { headers: auth });
    const event = (await updated.json()).events.find((e: { id: string }) => e.id === events[0].id);
    expect(event.tags).toEqual(["工作", `${prefix}项目A`]);
    await page.getByLabel(`勾选日程 ${prefix}接口确认`).check();
    await page.getByLabel(`勾选日程 ${prefix}测试收尾`).check();
    await page.getByRole("button", { name: "为 2 条添加标签", exact: true }).click();
    await dialog.getByLabel("新标签").fill(`${prefix}待确认`);
    await dialog.getByRole("button", { name: "加入", exact: true }).click();
    await dialog.getByRole("button", { name: "添加标签", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    const tagged = await request.get(`${api}/agenda`, { headers: auth });
    expect((await tagged.json()).events.filter((e: { tags: string[] }) => e.tags.includes(`${prefix}待确认`))).toHaveLength(2);
    await page.screenshot({ path: "test-results/agenda-project-tags.png", fullPage: true });
    await page.getByRole("button", { name: "管理标签", exact: true }).click();
    await dialog.getByLabel(`改名 ${prefix}项目A`).fill(`${prefix}项目新名`);
    const manageRow = dialog.getByLabel(`改名 ${prefix}项目A`).locator("..");
    await manageRow.getByRole("button", { name: "改名", exact: true }).click();
    await expect(dialog.getByLabel(`改名 ${prefix}项目新名`)).toBeVisible();
    page.once("dialog", popup => popup.accept());
    const renamedRow = dialog.getByLabel(`改名 ${prefix}项目新名`).locator("..");
    await renamedRow.getByRole("button", { name: "删除", exact: true }).click();
    await expect(dialog.getByLabel(`改名 ${prefix}项目新名`)).toHaveCount(0);
    await dialog.getByRole("button", { name: "关闭", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    const preserved = await request.get(`${api}/agenda`, { headers: auth });
    expect((await preserved.json()).events.filter((e: { title: string }) => e.title.startsWith(prefix))).toHaveLength(3);
    await page.evaluate(() => { document.documentElement.classList.add("dark"); document.documentElement.dataset.theme = "dark"; });
    await page.screenshot({ path: "test-results/agenda-project-tags-dark.png", fullPage: true });
    await page.getByRole("button", { name: "添加", exact: true }).click();
    await dialog.getByLabel("日程标题").fill(`${prefix}失败保留草稿`);
    await dialog.getByLabel("提醒时间").fill("2099-12-16T09:30");
    await dialog.getByLabel("日程描述").fill("保存失败后仍应保留");
    await page.route("**/api/agenda", route => route.request().method() === "POST"
      ? route.fulfill({ status: 400, contentType: "application/json", body: JSON.stringify({ detail: "模拟保存失败" }) })
      : route.continue());
    await dialog.getByRole("button", { name: "添加", exact: true }).click();
    await expect(dialog.getByRole("alert")).toContainText("模拟保存失败");
    await expect(dialog.getByLabel("日程标题")).toHaveValue(`${prefix}失败保留草稿`);
    await expect(dialog.getByLabel("日程描述")).toHaveValue("保存失败后仍应保留");
    await dialog.getByRole("button", { name: "取消", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    expect(errors).toEqual([]);
  } finally {
    // Also clean up a batch that succeeded before a later UI assertion failed.
    const listed = await request.get(`${api}/agenda`, { headers: auth });
    if (listed.ok()) for (const e of (await listed.json()).events) if (e.title.startsWith(prefix) && !createdIds.includes(e.id)) createdIds.push(e.id);
    for (const id of createdIds) await request.delete(`${api}/agenda/${encodeURIComponent(id)}`, { headers: auth });
  }
});
