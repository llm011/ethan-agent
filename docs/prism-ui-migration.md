# Prism UI 迁移盘点

本文记录 Web / Desktop 共用界面向 `@llm011/prism-ui` 的正式迁移进度。包版本固定为 `0.0.1`，来源为公共 npm registry；不使用本地 tarball、模拟接口或私有数据。

## 基线与范围

- 代码基线：`origin/main` 的 `c5a312a3`（v1.0.42，包含 Button、Dialog、Input/Textarea 与 Dialog 热修）。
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


## 第二批：Dialog 兼容层

已落地：

- `@ethan/shared/ui/dialog` 的底层切换到 Prism Dialog（Base UI Dialog），保留 Ethan 现有 `Dialog/DialogTrigger/DialogContent/DialogHeader/DialogTitle/DialogDescription/DialogFooter/DialogClose/DialogOverlay/DialogPortal` 导出和 23 个调用点签名。
- `DialogContent` 深度收集 `DialogTitle/Description/Header` 插槽内容，通过 Prism 必须使用的 `title/description` 属性建立真实的 `aria-labelledby/aria-describedby`；无标题的 Lightbox 显式提供 `aria-label="图片预览"`，并补齐 `role="dialog"`、`aria-modal="true"`。
- 每个 Dialog 使用独立 Portal 容器，避免多弹窗的 className、关闭标记、标题和 footer 串扰；`showCloseButton={false}` 继续保留在 busy/表单提交态。
- 桥接层保留 Ethan 旧版 Popup 的 `p-4/gap-4`、`max-w-*`、`max-h-[90vh]`、`overflow-y-auto`、表单内负边距 Footer、`max-w-5xl` 复杂日程编辑弹窗和全屏 Lightbox 布局。
- 增加 `desktop/src/__tests__/prism-dialog.spec.tsx`，覆盖复合插槽、`data-slot`、可访问名称、关闭标记、无标题 label、受控卸载和关闭回调。

浏览器验收（隔离数据目录与端口 8948）：

- Server 连接编辑、日程添加/批量添加、定时任务创建三类 Dialog：标题/描述关联正确，自动聚焦、Tab 焦点不逃逸，Esc 可关闭并卸载 Portal。
- 桌面 1667×1044 与移动 390×844：无横向溢出；移动端弹窗左右保留 16px 安全边距，Footer 贴合 Popup 底边。
- 批量日程弹窗的 `overflow-y-auto` 与复杂定时任务弹窗的内部滚动结构均可正常渲染；Lightbox 无标题场景使用显式 `aria-label`。
- Web/Desktop 生产构建通过；Desktop 相关测试 21/21 通过，全量串行测试失败集合与 `origin/main` 基线一致（既有 48 个失败）。

**未迁移 AlertDialog**：Prism 0.0.1 未导出 AlertDialog；Ethan 的确认/授权类对话框继续使用现有 Dialog 语义，不降级为普通页面或 toast。

## 第三批：Input / Textarea

已落地：

- `@ethan/shared/ui/input` 与 `@ethan/shared/ui/textarea` 的底层切换到 Prism 原生输入组件；两者本质仍是原生 `<input>` / `<textarea>`，因此 `value/defaultValue`、`onChange`、`onCompositionStart/End`、`ref`、`name/form/required/disabled/aria-invalid`、`form.reset()` 与表单提交语义保持不变。
- 保留 Ethan 现有 Tailwind 尺寸、边框、focus ring、错误态、占位符、禁用态和文本域自适应高度；Prism 的基础 `.prism-field__input` 只作为默认样式，桥接 CSS 不提升其优先级。
- 增加 `desktop/src/__tests__/prism-form-controls.spec.tsx`，覆盖受控/非受控、表单 reset、`form` 属性、ref、IME composition 事件和 Textarea 多行值。

Select / Checkbox / Switch 的迁移情况见下方「第四批」。Ethan 其余原生 `<input type="checkbox">` 与设置页自定义 `role="switch"` 开关仍按页面风险逐批迁移，不在本批一次替换完。

## 第四批：Avatar

已落地：

- `@ethan/shared/ui/avatar` 的 `Avatar`、`AvatarImage`、`AvatarFallback` 底层切换到 Prism Avatar（Base UI Avatar），保留 Ethan 的 `size="default|sm|lg"`、`data-slot`、Tailwind 尺寸/圆角/边框和 fallback 样式。
- `AvatarBadge`、`AvatarGroup`、`AvatarGroupCount` 继续保留 Ethan 自己的展示组合，因为 Prism 0.0.1 只导出 Root/Image/Fallback。
- 增加 `desktop/src/__tests__/prism-avatar.spec.tsx`，覆盖 size、data-slot、fallback 与扩展组合；图片加载状态由真实浏览器验收。
- 现有业务头像 `UserAvatar` 仍是独立的自定义三层兜底组件，不直接替换为 Avatar 原语，避免改变错误回退、首字母和尺寸契约。

**未迁移 Tooltip / DropdownMenu / Tabs**：

- **Tooltip**：Prism `Tooltip.Content` 只支持 `children/id/container/side`，不接受 Ethan 在用的 `className`、`align/alignOffset/sideOffset`，也没有导出 `Arrow`；现有工具时间轴长文本、侧栏多行 tooltip、消息操作提示依赖宽度、对齐、滚动和箭头。需要上游补齐 content props 透传与 Arrow 后再迁移。优先级：高（约 66 处 TooltipContent 调用）。
- **DropdownMenu**：Prism 只导出 Root/Trigger/Item/Separator/Content，`Content` 不接受 Ethan 在用的 `className`、`side/sideOffset`、`onClick`；缺少 Group/Label、Submenu、Checkbox/Radio item。Server 切换菜单依赖 `side="top"` 与固定宽度，不能降级。优先级：高（6 个消费文件）。
- **Tabs**：Ethan 当前没有共享 `ui/tabs` 或 `Tabs*` 消费点，设置页使用自研 tab 按钮；本批没有可迁移对象。若后续要统一，需要先定义共享 Tabs 契约，再评估 Prism `Tabs.Root/List/Tab/Panel` 的受控状态、键盘方向键和面板样式。优先级：中。

## 第四批：Checkbox、Switch 与 Select 兼容层

包版本继续固定为公共 npm registry 的 `@llm011/prism-ui@0.0.1`（未使用本地 tarball 或 0.2.0 未发布组件）。Avatar 已由 #661 合入，本批在其之上落地。

已落地：

- **`@ethan/shared/ui/checkbox`（新增共享原语）**：底层为 Prism `Checkbox.Root` / `Checkbox.Indicator`（`prism-checkbox-root` / `prism-checkbox-indicator`）。Base UI Root 渲染 `span[role="checkbox"]` 并在旁挂隐藏原生 `<input type="checkbox">`，支持 `name` / `value` / `checked` / `defaultChecked` / `disabled` / `required` / `form` / `inputRef` 与原生表单提交取值；额外补齐 Base UI 默认缺失的非受控 `form.reset()` 同步（监听所属 form `reset` 事件恢复 `defaultChecked`）。默认 children 缺省时自动渲染带 `CheckIcon` 的 `CheckboxIndicator`（也可自定义 children）。同时导出 `CheckboxIndicator`。直接调用点：`web/components/settings/larkagentx-tab.tsx` 与 `desktop/src/components/settings/larkagentx-tab.tsx` 的 `ToggleRow` 切到共享 Checkbox（`id` + `<label htmlFor>` 关联）。
- **`@ethan/shared/ui/switch`（新增共享原语）**：Prism 0.0.1 的 `Switch` 只接受 `checked / onCheckedChange / label / disabled`，内部 `useId()` 不透传 `id/name/form/defaultChecked/required`。兼容层复用 Prism Switch 的 DOM 结构与官方 `.prism-switch*` 样式类，底层仍是原生 `<input type="checkbox" role="switch">`，完整保留 `checked` / `defaultChecked` / `onCheckedChange` / `id` / `name` / `value` / `form` / `required` / `ref` / `<label htmlFor>` / `form.reset()`，并显式同步 `aria-checked`。`label` 改为可选 `ReactNode`（不传时外层用 `span.prism-switch` 包裹而非 `<label>`，避免调用方外层再包 `<label>` 形成非法嵌套；需调用方提供 `aria-label` 或 `<label htmlFor>`）。直接调用点：两端 `settings/mcp-mubu-card.tsx` 的「启用幕布」开关由自绘 `button[role=switch]` 切到共享 Switch，`onCheckedChange` 直接持久化到 `/api/mubu/status`。
- **`@ethan/shared/ui/select`（切到 Prism Select）**：Root / Trigger / Value / Content / Item 改用 `@llm011/prism-ui/react/select` 的对应导出（共享 Prism 内置的同一份 Base UI 1.10 Context），保持 10 个导出名称与业务签名不变：
  - `SelectTrigger` 保留 `size="sm" | "default"`、`data-size`、`data-slot="select-trigger"` 与 Ethan 的 Tailwind 尺寸/焦点环；`SelectValue` 保留 `placeholder` 与函数 children `(value) => ReactNode`。
  - `SelectContent` 保留 `className`（通过独立 Portal container + MutationObserver 同步到 `.prism-select-popup`，沿用 Dialog 兼容层模式），默认 `alignItemWithTrigger=false`（Prism 内部已固定为 `false`）。
  - `SelectGroup` / `SelectLabel` / `SelectSeparator` 用原生 ARIA 角色（`role="group"` + `aria-labelledby`、`role="separator"`）实现，并自动把同组 `SelectLabel` 的 id 关联到 `SelectGroup`。
  - 业务页面（设置、模型选择 `ModelSelect`、日志筛选、全部对话筛选、chat-input 模式、日程重复、`KernelSelector` 等）无需改动调用签名，自动切到 Prism Select。

关键踩坑与桥接适配（E2E 实测修复）：

1. **两份 Base UI Context 隔离**：Prism 0.0.1 内部使用 `@base-ui/react@1.10.0`，而当前 workspace 直接依赖解析到 `1.6.0`（见 `pnpm-lock.yaml`）。两份实例的 `SelectRootContext` 不互通——实测将 Prism `Select.Root` 与 `@base-ui/react/select` 的 `Portal/Positioner` 混用会直接抛 `SelectRootContext is missing`。因此 Select 兼容层中 Prism 原生子组件只用 Prism 导出的，`Portal/Positioner/Popup/ScrollArrow` 不跨版本混用；`SelectGroup/GroupLabel` 同理不走跨版本 Context。
2. **`prism-base` 层被 Tailwind preflight 覆盖**：Tailwind v4 的 `@layer base` 里有 `input { opacity: 1 }`，layer 优先级高于 `@layer prism-base`，会把 Prism `.prism-switch__input { opacity: 0 }` 覆盖为不透明，导致原生 checkbox 盖住轨道和 label 文字（真实浏览器截图才发现，jsdom 单测无法暴露）。`prism-theme.css` 末尾在 layer 外补了 `label.prism-switch .prism-switch__input { opacity: 0; position: absolute; inset: 0; ... }` 与 `.prism-switch__label` 字体规则（Prism 0.0.1 未提供 `.prism-switch__label` 样式）。同时桥接 Checkbox 选中色、焦点环与 Select Trigger/Popup 的宽度、高度、背景 token，避免 Prism 默认 `width: min(100%, 20rem)` / `min-height: 36px` 压过业务 `w-[160px]` 等类。

保留契约与未迁移项：

- **Select 定位参数部分受限**：Prism 0.0.1 的 `Content` 内部固定 `Positioner` 为 `align="start"`、`sideOffset={6}`、`collisionPadding={8}`，不开放覆盖。兼容层类型上继续接受 `side/align/sideOffset/alignOffset` 以免破坏编译，但实际由 Prism 默认定位生效（已 grep 确认 Ethan 现有业务调用点均未传这些 props）；`alignItemWithTrigger` 已固定为 `false`。
- **Select 上下滚动箭头**：Prism `Content` 自带 `<List>` 包裹 children，无法在不污染 `role="option"` 列表索引的前提下把 `ScrollUpArrow/ScrollDownArrow` 插到 List 外部，因此 `SelectContent` 不再默认渲染上下滚动箭头，改由列表原生滚动；`SelectScrollUpButton` / `SelectScrollDownButton` 导出保留但改为静态装饰元素，当前业务无调用点。
- **`SelectValue` 显示文本规则**：与 Base UI 1.6 / 1.10 原有行为一致——当未向 `Select.Root` 传 `items` 且 `SelectValue` 未传 children 函数时，触发器显示 value 本身（如 `beta`）；传了 `items` 或自定义 `SelectValue` children 时显示对应 label。此行为新旧一致，未做额外改写。
- **Checkbox 非原生 input 属性**：Checkbox 的 Root 是 `span[role="checkbox"]`，`ref` 指向该 span（隐藏 input 用 `inputRef`），事件回调是 `onCheckedChange(checked)` 而非 `onChange`。其余业务中原生 `<input type="checkbox">`（设置页模型多选、日程、全部对话批量勾选等）与部分自绘 `button[role=switch]` 保持原样，后续逐页评估替换，避免一次性破坏 `onChange` 依赖。

测试与真实浏览器验收：

- 新增 `desktop/src/__tests__/prism-selection-controls.spec.tsx`（15 个用例）：覆盖 Checkbox 受控切换 / disabled / label htmlFor / 表单提交与 reset；Switch 连续 4 次受控切换（开→关→开→关）不卡死、label/htmlFor、表单与 reset；Select placeholder / 展开选择 / 函数 children / Group+Label+Separator / disabled / 键盘与 Escape 重开 / 滚动按钮导出。连同既有 Prism 测试、`model-select.spec`、Select 消费页回归测试全部通过。
- `pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）与 `pnpm --filter web build` 均通过。改动到的 Web 业务文件 ESLint 无新增 error（4 个 error 均在未改动的历史行上）。
- Desktop 全量 Vitest：48 failed / 752 passed（总数 800），与在干净 `origin/main`（`c6ebc345`）上单独重跑同样 4 个失败文件得到的 48 failed 完全一致，失败集合未新增（`all-sessions-archive`、`all-sessions-batch`、`find-history-ready`、`knowledge-view`，均为既有基线失败）。
- 真实浏览器 E2E（隔离数据目录 `/tmp/ethan-prism-e2e`、后端 `127.0.0.1:8971` + Web dev server `127.0.0.1:3005`，Playwright + Chromium 1179 实测）：
  - Checkbox：点击勾选 → 点 label 取消 → 再点击勾选（`aria-checked` 与隐藏 `input.checked` 同步），disabled 点击不变，截图核对勾选 ✓ 可见。
  - Switch：综合页连续 4 次点击，轨道颜色、thumb 位移（`translateX(16px)` ↔ `none`）、`aria-checked`、`input.checked`、业务文案同步变化；真实 `/settings/plugins` 页「启用幕布」Switch 连续 4 次点击并请求后端 `/api/mubu/status` 确认 `enabled` 持久化同步 `true/false/true/false`。
  - Select：分组标题/分割线渲染正常且 `role="group"` 的 `aria-labelledby` 指向 label；disabled 选项点击不响应；鼠标选择改变业务状态并关闭弹层；键盘 ArrowDown 展开/移动/Enter 选中、Escape 关闭、点外部关闭后重开均正常。真实 `/settings/general` 语言下拉由「中文」切到「English」、真实 `/sessions` 渠道筛选由「全部渠道」切到「Web」均生效，触发器文本同步更新。
  - E2E 过程中发现并修复了上述 Tailwind preflight 覆盖 Switch input 透明度的问题，并清除了 Checkbox 同时混用 `checked`/`defaultChecked` 的潜在 React 告警（Switch 受控时不传 `defaultChecked`）。

## 后续批次建议

1. **浮层兼容层**：优先 Tooltip，再 DropdownMenu；在 Prism 未补齐 `className`、定位参数、Arrow、Submenu/Checkbox/Radio 前，保留 Ethan 实现，不做视觉降级。
2. **表单控件剩余项**：Select 需要兼容层保留 className、Group/Label/Separator、滚动按钮与定位，Checkbox/Switch 需要先补齐 Ethan 原生表单/reset 契约适配。AlertDialog 仍缺正式导出。
3. **展示与布局**：Badge、Card、Separator、ScrollArea、Table、InputGroup、Command、Sheet、Popover、Toast、Skeleton 等。
4. **独立页面**：登录、下载、隐私政策、Docs、Desktop Countdown、PPT Preview、`a2ui-test` 单独验收。
5. **原生控件替换**：其余原生 `<button>/<input>/<textarea>/<select>/<details>/<table>/<form>` 按页面和交互风险逐批迁移，保留键盘、焦点、表单提交、ARIA 与移动布局。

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
- `pnpm --filter ethan-desktop test`：Button、Dialog、Input/Textarea、Avatar 相关测试通过；全量串行存在基线已有的 48 个失败（知识库 mock、全部对话归档/批量、find-history 等），失败集合与迁移前基线一致。
- Web 全量 ESLint 当前在 main 上已有 83 个 error / 332 个 warning，本次未新增到 Button 文件；CI 不把 web lint 作为构建阻断。
- 真实浏览器验收见上方“第一批”；Desktop 的 WKWebView/Tauri 原生窗口仍需在打包产物中针对性验证，Vite 构建和 Vitest 不能替代该验收。
