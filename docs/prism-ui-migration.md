# Prism UI 迁移盘点

本文记录 Web / Desktop 共用界面向 `@llm011/prism-ui` 的正式迁移进度。包版本固定为 `0.0.1`，来源为公共 npm registry；不使用本地 tarball、模拟接口或私有数据。

## 基线与范围

- 代码基线：`origin/main` 的 `6ff5c44f`（v1.0.37）。
- Web：Next.js App Router，约 87 个 `.tsx` 文件；路由包括 `/chat` catch-all、`/sessions`、`/memory`、`/knowledge`、`/documents`、`/skills`、`/schedule`、`/agenda`、`/background-tasks`、`/settings/[tab]`、`/tool-tiers`、`/docs`、`/download`、`/privacy-policy`、`/a2ui-test`。
- Desktop：Vite + React + Tauri，约 117 个 `.tsx` 文件；`HashRouter` 覆盖聊天、全部对话、记忆、知识库、文档、技能、日程、后台任务、设置、渠道、日志、文档、PPT 预览与 Countdown 等入口。
- Shared：`packages/shared/src` 约 64 个 `.tsx` 文件，承载双端共用聊天、卡片、日程、计划、服务器切换、主题与 `ui/*` 原语。

当前静态统计（按 JSX 标签粗略盘点，含大量条件渲染与字符串内标签）：

| 原生标签 | Web | Desktop | Shared |
| --- | ---: | ---: | ---: |
| `button` | 140 | 153 | 73 |
| `input` | 28 | 29 | 9 |
| `textarea` | 5 | 7 | 4 |
| `select` | 0 | 0 | 1 |
| `a` | 13 | 6 | 8 |
| `form` | 2 | 3 | 3 |
| `details` / `summary` | 3 / 3 | 4 / 4 | 0 / 0 |
| `table` | 3 | 3 | 1 |

## 第一批：Button 与主题桥接

已落地：

- `@ethan/shared/ui/button` 的底层从 Base UI Button 切到 Prism Button，但保留 Ethan 现有 `variant`、`size`、`className`、原生事件、`type`、`disabled` 与 ref 透传行为。
- 新增 `packages/shared/src/ui/prism-base.css` 与 `prism-theme.css`：
  - 官方 Prism 样式放入 `prism-base` cascade layer；
  - `--prism-*` token 桥接到 Ethan 的青瓦、暖橙、素纸、微雾、深色与系统主题；
  - `color-scheme` 跟随 Ethan 的 `.dark`；
  - Prism 的 ghost / outline / destructive 等视觉变量由 Ethan Tailwind 类接管，避免重复底色和边框。
- Web 与 Desktop 入口均引入同一桥接层；不接入 Prism 自带 `ThemeProvider`，避免它写入独立的 `prism-ui.theme` localStorage 并与 Ethan 主题状态形成两套真相。
- 增加 Desktop Vitest 回归：variant/size 映射、原生 button 行为、`type="submit"` 表单提交。

浏览器验收（隔离数据目录与随机端口，不影响常驻服务）：

- Chromium 桌面视口：登录、侧栏导航、主题菜单、深色主题、系统跟随深色/浅色、键盘聚焦与 Enter 激活。
- 390×844 移动视口：无横向溢出，汉堡菜单可打开 288px 侧栏，设置页与输入区可操作。
- 生产构建中 Prism CSS 位于 `prism-base` 层，Ethan Tailwind utilities 位于其后，按钮尺寸/变体类生效。

## 后续批次建议

1. **Dialog / AlertDialog**：需要保留现有复合 `DialogHeader/Title/Description/Footer`、`data-slot`、多弹窗隔离、`showCloseButton`、表单内 Footer、Lightbox 全屏与 `onClick` 行为。Prism 0.0.1 的 `Dialog.Content` 只接收 `title/description/footer/container`，需要专门兼容层；第一批不混入未稳定的弹层改造。
2. **表单控件**：Input、Textarea、Select、Checkbox、Switch。Ethan 的 Select 组合包含 Group、Label、Separator、自定义滚动按钮、`alignItemWithTrigger=false` 与大量业务选项；Prism Select API 更薄，需要逐调用点回归。
3. **浮层与导航**：Tooltip、DropdownMenu、Tabs、Accordion、Avatar、Progress。Prism Tooltip / DropdownMenu 缺少 Ethan 现用的 Arrow、Submenu、Checkbox/Radio item 等能力。
4. **展示与布局**：Badge、Card、Separator、ScrollArea、Table、InputGroup、Command、Sheet、Popover、Toast、Skeleton 等。
5. **独立页面**：登录、下载、隐私政策、Docs、Desktop Countdown、PPT Preview、`a2ui-test` 单独验收。
6. **原生控件替换**：其余原生 `<button>/<input>/<textarea>/<select>/<details>/<table>/<form>` 按页面和交互风险逐批迁移，保留键盘、焦点、表单提交、ARIA 与移动布局。

## Prism 0.0.1 没有对应实现的能力

以下 Ethan 现有组件/模式不能简单替换为正式包导出，需保留、自建适配或等待上游扩展：

- Sheet / Drawer、Popover、AlertDialog、Toast / Sonner、Command / Combobox。
- ScrollArea、Separator、Badge、Card、Table、InputGroup、Label、Radio Group、Slider。
- DropdownMenu 的 Submenu、CheckboxItem、RadioItem 完整组合。
- Tooltip Arrow 与更复杂的定位/受控行为。
- 业务级 Markdown、代码高亮、Mermaid、PPT、A2UI、日程/知识库/文档视图等。

## 验证记录

- `pnpm install --frozen-lockfile`（根 workspace，pnpm 11.24.0 / 12.29.0 均验证；CI Desktop 使用目录内 pnpm 9 仍从根 workspace 解析）。
- `pnpm --filter web build`：通过。
- `pnpm --filter ethan-desktop build`：通过。
- `pnpm --filter ethan-desktop test`：新增 Prism Button 测试通过；全量存在基线已有的 48 个失败（知识库 mock、全部对话归档/批量、find-history 等），失败集合与迁移前基线一致。
- Web 全量 ESLint 当前在 main 上已有 83 个 error / 332 个 warning，本次未新增到 Button 文件；CI 不把 web lint 作为构建阻断。
- 真实浏览器验收见上方“第一批”；Desktop 的 WKWebView/Tauri 原生窗口仍需在打包产物中针对性验证，Vite 构建和 Vitest 不能替代该验收。
