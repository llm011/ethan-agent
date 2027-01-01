# Prism UI 迁移盘点

本文记录 Web / Desktop 共用界面向 `@llm011/prism-ui` 的正式迁移进度。当前包版本为 `0.6.3`（第十六批升级并接入 `ScrollArea`；`0.3.1` 与 `0.2.0` 历史批次见下），来源为公共 npm registry；不使用本地 tarball、模拟接口或私有数据。

## 基线与范围

- 代码基线：`origin/main` 的 `e660dceb`（v1.0.56，包含 0.2.0 升级、Checkbox/Switch/Select、Badge/Card/Separator/Alert 与 RadioGroup 批次）。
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

**AlertDialog 已在第九批接入**：`ConfirmDialog` 底层切换到 Prism 0.2.0 的 AlertDialog，保留原 `open/title/description/confirmLabel/cancelLabel/destructive/onConfirm/onCancel` 契约、Esc 取消、遮罩点击取消、危险 tone 和 24 个双端调用点；详见第九批。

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
- **Checkbox 非原生 input 属性**：Checkbox 的 Root 是 `span[role="checkbox"]`，`ref` 指向该 span（隐藏 input 用 `inputRef`），事件回调是 `onCheckedChange(checked)` 而非 `onChange`。第四批先迁移了 larkagentx 的 ToggleRow；其余业务调用点见下方「第五批」。

测试与真实浏览器验收：

- 新增 `desktop/src/__tests__/prism-selection-controls.spec.tsx`（15 个用例）：覆盖 Checkbox 受控切换 / disabled / label htmlFor / 表单提交与 reset；Switch 连续 4 次受控切换（开→关→开→关）不卡死、label/htmlFor、表单与 reset；Select placeholder / 展开选择 / 函数 children / Group+Label+Separator / disabled / 键盘与 Escape 重开 / 滚动按钮导出。连同既有 Prism 测试、`model-select.spec`、Select 消费页回归测试全部通过。
- `pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）与 `pnpm --filter web build` 均通过。改动到的 Web 业务文件 ESLint 无新增 error（4 个 error 均在未改动的历史行上）。
- Desktop 全量 Vitest：48 failed / 752 passed（总数 800），与在干净 `origin/main`（`c6ebc345`）上单独重跑同样 4 个失败文件得到的 48 failed 完全一致，失败集合未新增（`all-sessions-archive`、`all-sessions-batch`、`find-history-ready`、`knowledge-view`，均为既有基线失败）。
- 真实浏览器 E2E（隔离数据目录 `/tmp/ethan-prism-e2e`、后端 `127.0.0.1:8971` + Web dev server `127.0.0.1:3005`，Playwright + Chromium 1179 实测）：
  - Checkbox：点击勾选 → 点 label 取消 → 再点击勾选（`aria-checked` 与隐藏 `input.checked` 同步），disabled 点击不变，截图核对勾选 ✓ 可见。
  - Switch：综合页连续 4 次点击，轨道颜色、thumb 位移（`translateX(16px)` ↔ `none`）、`aria-checked`、`input.checked`、业务文案同步变化；真实 `/settings/plugins` 页「启用幕布」Switch 连续 4 次点击并请求后端 `/api/mubu/status` 确认 `enabled` 持久化同步 `true/false/true/false`。
  - Select：分组标题/分割线渲染正常且 `role="group"` 的 `aria-labelledby` 指向 label；disabled 选项点击不响应；鼠标选择改变业务状态并关闭弹层；键盘 ArrowDown 展开/移动/Enter 选中、Escape 关闭、点外部关闭后重开均正常。真实 `/settings/general` 语言下拉由「中文」切到「English」、真实 `/sessions` 渠道筛选由「全部渠道」切到「Web」均生效，触发器文本同步更新。
  - E2E 过程中发现并修复了上述 Tailwind preflight 覆盖 Switch input 透明度的问题，并清除了 Checkbox 同时混用 `checked`/`defaultChecked` 的潜在 React 告警（Switch 受控时不传 `defaultChecked`）。

## 第五批：业务调用点全量清理（原生 Checkbox 与自绘 Switch）

第四批只迁移了示范调用点；本批把业务代码里剩余的原生 `<input type="checkbox">` 与自绘 `role="switch"` 全部换成 `@ethan/shared/ui/checkbox` / `@ethan/shared/ui/switch`（底层仍是 Prism 0.0.1 兼容层，未升 0.2.0）。

### Checkbox（原生 `<input type="checkbox">` → 共享 Checkbox）

- **Web**：`settings-view.tsx`（6 处：模型全选、单模型勾选、拉取候选、`model_sync`、`heartbeat_enabled`、`disable_prompt_cache`）、`all-sessions-view.tsx`（多选模式卡片勾选）、`chat/share-mode.tsx`（5 处：消息勾选、显示角色与时间、显示模型与耗时、包含卡片、只分享卡片）、`schedule-view.tsx`（显示已暂停）、`agenda-view.tsx`（全选当前筛选 + 每条日程勾选）、`settings/larkagentx-tab.tsx`（会话类型 3 个）。
- **Desktop**：与 Web 一一对应的 6 个文件（`settings-view.tsx`、`all-sessions-view.tsx`、`chat/share-mode.tsx`、`schedule-view.tsx`、`agenda-view.tsx`、`settings/larkagentx-tab.tsx`），调用点与 Web 同步。
- **Shared**：`components/agenda-fields.tsx`（通知渠道多选 + 每周工作日 7 个）、`components/history-import-dialog.tsx`（会话勾选 + 覆盖勾选）、`components/channel-config.tsx`（启用微信渠道）。
- **半选（indeterminate）补齐**：`Checkbox` 兼容层新增 `indeterminate?: boolean`（透传 Prism/Base UI Root 同名 prop）。`agenda-view.tsx` 的「勾选当前筛选」与 `settings-view.tsx` 的模型「全选」据此在「部分选中」时显示 mixed 态（`aria-checked="mixed"`、`data-indeterminate`）；半选点击后回调传的是「下一个应切换到的值」（全选组语义：半选 → 全选），与原生 checkbox 行为一致。该差异同时写在 `checkbox.tsx` 头部注释里。
- **样式清理**：移除旧 `<input>` 上的 `h-4 w-4` / `accent-primary` / `w-4 h-4` / `mt-0.5 h-3.5 w-3.5 shrink-0` 等自定义覆盖类；卡片右上角勾选框保留 `absolute top-3 right-3 z-10` 定位与 `onClick: stopPropagation`（点击卡片外层仍走卡片点击）。
- **按钮不误触**：日程行内「编辑/删除/拆解」按钮仍在外层容器里，与 Checkbox 并列、无嵌套 `<label>`；E2E 实测点击「编辑」不改变勾选态。

### Switch（自绘 `role="switch"` 按钮 → 共享 Switch）

- `desktop/src/components/settings/about-tab.tsx`：启动时自动检查更新、开机时自动启动 2 处（`button[role=switch]` + 自绘 track/thumb → `<Switch checked onCheckedChange />`，handler 改为接收布尔值而不是 `!state` 取反）。
- `desktop/src/components/agenda-view.tsx` + `web/components/agenda-view.tsx`：Agent 工具开关（`toggleEnabled(next)`，加 `aria-label="启用日程提醒"`，`disabled={togglingEnabled}`）。
- **命中修复（E2E 真机发现）**：Prism 官方样式里 `.prism-switch__track` 是 `position: relative` 且排在透明 input 之后，会把点击命中从 `input` 抢走（Playwright `click` 直接报 `track intercepts pointer events`，真实用户点击也只点在外层 `<label>`/track 上、部分场景不触发）。`prism-theme.css` 的非 layer 区给 `.prism-switch .prism-switch__input` 补 `z-index: 1`，命中回到 input 上；`mcp-mubu-card` 的既有 Switch 同样受益。

### 保留的例外与说明

- `app/android/ui-preview.html`、`browser-extension/**`（popup.html、reading-mode 注入的 markdown 任务清单）、`ethan/defaults/skills/**`（Python 注入脚本）里的 `<input type="checkbox">` 属于独立 HTML 资源 / 扩展页面 / 技能脚本，不在 Web/Desktop/Shared 组件树内，未替换。
- 业务代码里没有发现必须保留原生 checkbox 的「特殊自定义图形控件」（没有 `sr-only` + `peer-checked` 装饰轨道的残留）。
- `web/components/chat/share-mode.tsx` 的「只分享卡片」仍按 `hasCards`（选中消息含 A2UI 卡片）条件渲染，无卡片时不显示——行为未变。

### 测试与真实浏览器验收

- 单测更新：`channels-wechat.spec.tsx`（共享 Checkbox 是 `span[role=checkbox]`，禁用态断言改为 `data-disabled`）、`share-mode.spec.tsx`（`getByRole("checkbox")`、`aria-checked`、`data-disabled`）、`schedule-view-tags.spec.tsx`（`getByRole("checkbox", { name: "显示已暂停" })`）、`agenda-dialogs.test.tsx`（`aria-checked` 断言）。
- 新增用例：`prism-selection-controls.spec.tsx` 加 3 例——半选态 `aria-checked=mixed` + 点击回传新值；外层 `<label>` 包裹点击文字切换；非 checkbox 按钮/链接不触发 `onCheckedChange`。
- Desktop 全量 Vitest：48 failed / 754 passed（802 总数），与 `origin/main` 基线（48 failed / 752 passed / 800）失败集合完全一致（`knowledge-view`、`find-history-ready`、`all-sessions-batch`、`all-sessions-archive` 四个既有失败文件），无新增失败。
- `pnpm --filter web build`、`pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）通过。
- 真实浏览器 Playwright E2E（隔离后端 `127.0.0.1:8967` + web dev `127.0.0.1:3098`，Chromium 1179，21/21 通过）：
  - `/agenda`：全选 → 取消全选、单条勾选 → 全选进入半选 `mixed` → 半选点击变全选、清空、hover 点「编辑」不误切 checkbox、Agent 工具开关连续 4 次翻转且后端 `enabled` 与 UI 同步（`enabled=false` 对应 `aria-checked=false`）。
  - `/settings/general`：「定时/心跳任务跟随默认模型」checkbox 点击翻转；模型列表「全选」可点击并恢复。
  - `/schedule`：「显示已暂停」checkbox 翻转后暂停任务出现。
  - `/sessions`：批量操作 → 卡片 `Choose 对话` checkbox 勾选/取消。
  - `/settings/larkagentx`：「处理的会话类型 · 私聊」checkbox 翻转（未启用插件时为空状态、表单不可达）。
  - 分享模式：hover 消息 → 分享 → 对话框里「显示角色与时间」翻转；无 A2UI 卡片时「只分享卡片」按条件不渲染。
  - 深色主题：截图文案与轨道/圆点可读（on：琥珀轨道 + 深色圆点；off：暗轨道 + 浅色圆点），`data-slot="checkbox"` 可见、无 `opacity:1` 原生 input 遮挡（隐藏 input 仍 `position: fixed; width/height: 0`）。

## 第六批：Prism 0.2.0 升级与剩余共享原语

`@llm011/prism-ui` 从 `0.0.1` 升到公共 npm 的 `0.2.0`（`pnpm-workspace.yaml` 的 `minimumReleaseAgeExclude` 同步；`@ethan/shared` 是 workspace 里唯一声明该依赖的地方，Web/Desktop 通过 `link:` 解析）。0.2.0 新增 13 个 React 组件（Popover、AlertDialog、PreviewCard、RadioGroup、Slider、Toggle、ToggleGroup、Badge、Card、Spinner、Alert、Kbd、Separator）与「棱镜夜玻璃」主题 `data-prism-theme="prism"`。

### 已切到 Prism 的共享原语

| 原语 | 迁移方式 | 备注 |
| --- | --- | --- |
| `@ethan/shared/ui/badge` | 底层换 `PrismBadge`（`prism-badge` + `prism-root`），保留 `badgeVariants`、6 个 Ethan variant、`data-slot="badge"`、`data-ethan-variant`、`data-variant` | Ethan `variant` 映射 `PRISM_VARIANT`（default→primary、secondary→secondary、destructive→danger、outline→outline、ghost/link→secondary + `data-ethan-variant` 兜底透明底）；`render` 分支仍走 Base UI `useRender` 并补 `prism-badge` 基线，`<Badge render={<a/>}>` 不受影响 |
| `@ethan/shared/ui/card` | `Card`/`Card.Header`/`Title`/`Description`/`Content`/`Footer` 全部换 Prism Card 复合子组件 | `edge={false}` 关闭 Prism 的折射边伪元素（Ethan 用 `ring-1` 做边框）；`CardAction` 仍是自有组合（Prism 无对应部件）；spacing 继续走 `--card-spacing` 变量，`p-0`/`p-4` 由 tailwind-merge 与 `utilities` 层覆盖 |
| `@ethan/shared/ui/separator` | 底层换 `PrismSeparator`，支持函数形式 `className` | 横向/纵向仍由 Ethan 的 `data-horizontal`/`data-vertical` 工具类控制 |
| `@ethan/shared/ui/alert`（**新增**） | 基于 `PrismAlert` 封装的共享原语，导出 `Alert`/`AlertTitle`/`AlertDescription` | 0.2.0 新增组件；Ethan 此前没有 Alert 原语，本轮先落共享导出与桥接，业务调用点未强制替换 |

### 保留 Base UI 骨架、只复用 Prism 视觉 token 的原语

| 原语 | 为什么没整体切 | 本轮桥接 |
| --- | --- | --- |
| `@ethan/shared/ui/dropdown-menu` | Prism 0.2.0 只导出 `Root/Trigger/Item/Separator/Content`；`Content` 不接受 `className`、`side`、`sideOffset`、`onClick`，也没有 Group/Label、Submenu、CheckboxItem、RadioItem。Ethan 的 Sidebar 与 agenda-view 依赖 `align="end"`、`side="bottom"`、`onClick stopPropagation` 与 destructive item 变体 | 交互骨架仍是 Base UI `Menu`，弹层与菜单项复用 `.prism-menu` / `.prism-menu-item` 类（token 由 `prism-theme.css` 桥接） |
| `@ethan/shared/ui/tooltip` | Prism `Tooltip.Content` 只接受 `children/id/container/side`，不开放 `align`/`alignOffset`/`sideOffset`/`className`，也没有 `Arrow`；66 处 `TooltipContent` 依赖这些 props | 保留 Base UI `Tooltip` 全部行为与导出，继续使用 Ethan 的 `bg-foreground/text-background` 视觉 |

### 0.2.0 新增但 Ethan 暂未消费的组件

`Popover`、`PreviewCard`、`Slider`、`Toggle`、`ToggleGroup`、`Spinner`、`Kbd` 在 0.2.0 中已可用，但 Ethan 业务里目前没有对应原语或复用面足够大的手写实现。`AlertDialog` 已在第九批接入 `ConfirmDialog`，`RadioGroup` 已在第八批接入；其余组件待后续批次按页面需要启用，不在本轮强行替换。

### 测试与真实浏览器验收

- `desktop/src/__tests__/prism-display-primitives.spec.tsx`（13 例）：Badge 变体映射/`data-*`/className 合并/`render` 分支/`badgeVariants`；Card `size`、`edge` 关闭、复合子组件 `data-slot` 与标签类型、`p-4`/`p-0` 覆盖；Separator 方向与函数 className；Alert 变体与子组件。
- `desktop/src/__tests__/prism-overlay-primitives.spec.tsx`（9 例）：DropdownMenu 弹层与 `prism-menu*` 类、点击菜单项触发并关闭、Group/Label/Separator/Shortcut/Submenu/CheckboxItem/RadioGroup 全导出、Escape 关闭、`side`/`align` 定位仍然生效；Tooltip hover 显示→移开消失、`side/align/sideOffset/className` 透传、键盘 focus 触发。
- `pnpm --filter web build`、`pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）通过；`pnpm install` 后 `@llm011/prism-ui` 实际安装版本为 `0.2.0`。
- Desktop 全量 Vitest：48 failed / 770 passed，失败文件仍是既有 5 个（`all-sessions-archive`、`all-sessions-batch`、`conversation-find`、`find-history-ready`、`knowledge-view`），与 `origin/main` 基线一致，无新增。
- Playwright E2E（隔离后端 `127.0.0.1:8975` + Web dev `127.0.0.1:3011`，Chromium 1179，29/29 通过）：
  - `/schedule`（列表布局）：Badge 渲染 7 个且带 `prism-badge`；Card 两张渲染、CardTitle 正确、卡片在视口内；Tooltip hover 出现 / 移开消失 / 连续 3 次 hover 无残留、位置在视口内未被裁切。
  - `/agenda`：完成度 DropdownMenu 点开→弹层带 `prism-menu`→菜单项带 `prism-menu-item`→点击某项后弹层关闭→再次点开仍正常→Escape 关闭。
  - `/sessions?category=scheduled`：会话「更多操作」菜单展开，含「更新标题 / 重命名 / 删除」三项，菜单项带 `prism-menu-item`，Escape 关闭。
  - 浅色 / 深色（`.dark`）两套主题下 Badge 文字与底色有对比、Card 有独立底色，文字可读。

## 第七批：聊天、侧边栏、会话管理与知识库的原生 `<button>` 清理

范围：`web/components/chat/{reading-mode,message-bubble,chat-input,chat-header,share-mode}.tsx`、`desktop/src/components/chat/{reading-mode,message-bubble,chat-input,chat-header,share-mode}.tsx`、`packages/shared/src/components/tool-timeline.tsx`、`web/components/sidebar.tsx`、`desktop/src/components/Sidebar.tsx`、`web/components/all-sessions-view.tsx`、`desktop/src/components/all-sessions-view.tsx`、`web/components/knowledge-view.tsx`、`desktop/src/components/knowledge-view.tsx`。日程、议程、设置域由另一批并行负责，未触碰；`packages/shared/src/ui/` 未改。

### 替换统计

| 文件 | 替换前原生 `<button>` | 本批替换 | 保留原生 |
| --- | ---: | ---: | ---: |
| `web/components/chat/reading-mode.tsx` | 20 | 20 | 0 |
| `desktop/src/components/chat/reading-mode.tsx` | 20 | 20 | 0 |
| `web/components/chat/message-bubble.tsx` | 11 | 11 | 0 |
| `desktop/src/components/chat/message-bubble.tsx` | 11 | 11 | 0 |
| `packages/shared/src/components/tool-timeline.tsx` | 11 | 11 | 0 |
| `web/components/chat/chat-input.tsx` | 10 | 10 | 0 |
| `desktop/src/components/chat/chat-input.tsx` | 10 | 10 | 0 |
| `web/components/chat/chat-header.tsx` | 9 | 9 | 0 |
| `desktop/src/components/chat/chat-header.tsx` | 9 | 9 | 0 |
| `web/components/sidebar.tsx` | 7 | 7 | 0 |
| `desktop/src/components/Sidebar.tsx` | 7 | 7 | 0 |
| `web/components/all-sessions-view.tsx` | 6 | 6 | 0 |
| `desktop/src/components/all-sessions-view.tsx` | 6 | 6 | 0 |
| `web/components/knowledge-view.tsx` | 5 | 5 | 0 |
| `desktop/src/components/knowledge-view.tsx` | 5 | 5 | 0 |
| `web/components/chat/share-mode.tsx` | 6 | 5 | 1 |
| `desktop/src/components/chat/share-mode.tsx` | 7 | 6 | 1 |
| **合计** | **160** | **158** | **2** |

> 统计口径：以 `grep -c '<button'` 记单个 JSX 标签；同一张「浅色 / 深色」等成对出现的按钮分别计数。

### 迁移时的样式防退化做法

- 尺寸/对齐小按钮统一用 `size="icon-xs" | "icon-sm" | "xs" | "sm"` + 显式 `h-* w-* p-0 min-w-0 rounded-*` 精确覆盖，避免 Prism 默认 `h-8 px-2.5`/`gap-6px` 把 24px 小图标撑大。
- 悬浮在气泡角落的 4 个图标按钮（引用 / 阅读 / 分享 / 删除）保留 `absolute -top-2 ... opacity-0 group-hover:opacity-100`，`variant="outline"` + `className="size-6 rounded-md bg-muted text-muted-foreground ..."`，`hover:bg-accent` 与 `hover:text-foreground/destructive` 一并写进 className，**原有的 `e.stopPropagation()` / `e.preventDefault()` 全部保留**（消息操作不会触发气泡选中/折叠）。
- 气泡/侧边栏 hover 操作的 `onMouseDown` 从未存在，无需额外补；工具栏按钮的 `title`、`aria-label`、`aria-expanded`、`data-share-control` 原样保留。
- 文字链接式按钮（`查看定时任务列表` / `在列表中查看`）统一用 `variant="link"` + `size="sm"` + `h-auto px-0 py-0 no-underline hover:no-underline hover:opacity-70`，保持原有 `underline` hover 观感（通过 `hover:opacity-70` 替代原 `hover:underline`）。
- 非图片附件删除的 `×` 由 `<button>×</button>` 换为 `size="icon-xs" className="size-auto h-4 w-4 rounded p-0 ..."` 的 `Button`，保留 `text-muted-foreground hover:text-foreground`。
- 侧边栏「全部」小按钮（`text-[10px]`）用 `size="xs"` + `h-auto px-1 py-0 text-[10px]`；针对既有单测 `sidebar-keyboard-a11y.spec.tsx` 对 `group-focus-within:block` 类的断言，置顶按钮保持 `group-hover:block group-focus-within:block` 类名不变，并额外断言 `data-slot="button"`。
- 按 review 修复：侧边栏置顶按钮改为 `h-6 w-6`（命中热区从 16px 回到 24px，hover/focus 时仍切换显示）；气泡 4 个悬浮按钮的 `onClick` 补 `e.stopPropagation()`，为将来外层加点击选中/折叠留好防护。
- 迁移后的回归：会话行 hover 时标题被挤走 + 行高跳动（`h-6 w-6` 的置顶 Button 在 `hidden→block` 切换时把图标槽从 ~15px 撑到 24px，行高 36→40；右侧操作区 `hidden→flex` 亦挤占标题宽度）。修复：图标槽固定 `h-6 w-6`，常态图标与置顶 Button 均 `absolute inset-0` 叠加只切可见性；右侧操作区改 `flex` + 常态 `invisible`、`group-hover:visible group-focus-within:visible`，hover 前后标题 x/width/fontSize/lineHeight 完全不变（Web/Desktop 两端同改）。
- `knowledge-view.tsx` 的搜索态/树条目按钮使用 `h-auto w-full justify-start text-left whitespace-normal font-normal`（否则 `Button` 基线 `whitespace-nowrap items-center` 会把多行条目压成一行），选中态显式 `hover:bg-primary/10 hover:text-primary` 覆盖 `ghost` 的 `hover:bg-muted`。
- `chat-input.tsx` 的发送按钮为 `onClick={handleSend}` 手动触发（不在 `<form>` 内，无 submit 语义），`Button` 默认 `type="button"`，回车行为由 textarea 的 `onKeyDown` 处理，未改变；E2E 断言 `type=button`。
- `reading-mode.tsx` 的标注面板条目（原 `<button>` 内多块排版）保留 `flex-col items-start gap-0 whitespace-normal` 结构，`colorBg` 圆点/书签图标不变；选区工具条里的色块（`style={{background: c.bg}}`）用 `size-6 p-0 hover:opacity-80` 保留色块外观，并补 `aria-label={c.label}` 便于键盘/读屏。
- `tool-timeline.tsx` 的 `CancelButton`、复制/换行/子步骤/详情展开、头部折叠和「收起 ↑」全部更换；`CancelButton` 保留 `e.stopPropagation()` 与乐观隐藏（`clicked` state），`ArgsPopover` 的 `handleCopy` 保留 `e.stopPropagation(); e.preventDefault()`。
- `share-mode.tsx` 的宽度档位 chips（`inline-flex overflow-hidden rounded-md border` 分段控件）用 `variant={cardWidth === w.value ? "default" : "ghost"}` + `className="h-auto rounded-none px-2 py-0.5 text-[11px] leading-5 ..."` 还原分段观感；`copyImage`/`downloadImage`/`generate` 大按钮用默认 `size`（`h-8`）+ `px-3/px-4 text-sm` 保留原 `px-3 py-1.5` 大小。

### 保留的原生 `<button>`（2 处，均为 `share-edit-btn`）

- `web/components/chat/share-mode.tsx` 与 `desktop/src/components/chat/share-mode.tsx` 中，分享卡片内每条消息头部的编辑按钮：`className="share-edit-btn"` + `data-share-control="true"`。样式来自 `web/app/globals.css` / `desktop/src/styles.css` 里的 `.share-edit-btn`（独立 `margin-left:auto; border:none; background:transparent; padding:2px; opacity:.5; ...`，且 `hover` 颜色 `#0969da` 是分享卡片截图上的固定色，不跟主题变量）。换成 `Button` 需要写一长串 `!important` 才能压住 Prism 的 `height/background/border-color` 与 Tailwind 的 `hover:bg-*` 工具类，故**保留原生**，和迁移文档里「需要一长串 `!important` 才能压住默认样式」的保留条件一致。
- 分享对话框主体里「生成图片」之外的 `share-edit-btn` 属于分享卡片自身（截图导出时 `data-share-control="true"` 的控件会被 `html-to-image` 过滤），不应混入页面样式。

### 测试与真实浏览器验收

- 单测：`desktop/src/__tests__/sidebar-keyboard-a11y.spec.tsx` 的 `group-focus-within:block` 断言保留并补 `data-slot="button"`（置顶按钮从原生 button 换成共享 Button 后 `className` 不再只有原类名，断言改为检查共享 Button 的属性）。
- Desktop 全量 Vitest：48 failed / 779 passed（827 总数），失败集合仍为既有 4 个文件（`all-sessions-archive`、`all-sessions-batch`、`find-history-ready`、`knowledge-view`），与 `origin/main` 基线一致，无新增。
- `pnpm --filter web build`、`pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）通过；改动的 Web 文件 ESLint error 数与该文件在 `origin/main` 上的既有 error 数一致（均落在未改动的历史行，如 `react-hooks/refs`、`no-explicit-any`），无新增。
- 真实浏览器 Playwright E2E（隔离数据目录 `/tmp/ethan-prism-chat-e2e`、后端 `127.0.0.1:8976` + Web dev server `127.0.0.1:3017`，Chromium 1179）：
  - `/knowledge`：搜索模式按钮（混合/关键词）带 `data-slot="button"` 点击切换正常；目录折叠按钮 `aria-expanded` 翻转；条目按钮点击出详情；搜索结果条用 Button 渲染；编辑 → 保存/取消按钮可点，取消回详情态；选中态 `bg-primary/10 text-primary` 在浅/深色主题下文字颜色有对比（`lab(...)` 实测）。
  - `/sessions`：卡片 hover 出操作按钮（置顶/完成/编辑/删除）带 `data-slot="button"`；点置顶只执行行内动作，URL 不变（不切换当前会话），成功后按钮 title 变「取消置顶」；点编辑进编辑态，点取消退出；批量模式下全选/勾选 checkbox 状态不被旁边的操作按钮干扰。
  - `/chat`：消息气泡 hover 后引用/分享/阅读/删除 4 个按钮为 `prism-button`（`prism-button eth-prism-button`），引用按钮点击出现引用条、取消按钮关闭；分享按钮打开 ShareMode 对话框，宽度档位切换 `data-ethan-variant` 在 `default`/`ghost` 间切换，关闭按钮带 `data-slot="button"`；气泡阅读按钮进入阅读模式、退出按钮（TooltipTrigger 内 Button）点击退出；chat-input 附件按钮可用、展开/收起编辑器、发送按钮 `type=button` 且输入后可用、超级权限按钮弹二次确认；chat-header 标题点击进重命名、取消按钮退出、置顶按钮 title 切换「置顶 ↔ 取消置顶」、更新标题按钮带 `data-slot="button"`。
  - 浅色 / 深色（`ethan-theme=dark`）两套主题截图：`chat-bubble-light.png` / `chat-bubble-dark.png`、`chat-sidebar-light.png`、`sessions-light.png` / `sessions-dark.png`、`knowledge-light.png` / `knowledge-dark.png`、`knowledge-search-selected-light.png` / `-dark.png`、`reading-mode-light.png`、`share-light.png`、`chat-input-light.png`，核对无按钮挤压换行、文字溢出、图标偏移或样式穿透。
  - 截图目检：气泡角落 4 个悬浮按钮 24×24、位置与迁移前一致；`剪藏`、`全部` 等小字按钮未撑高；分享对话框宽度 chips 分段连续无断裂。

## 第八批：RadioGroup 共享原语 + 日程/议程/设置页原生按钮

`@llm011/prism-ui@0.2.0` 的 `RadioGroup`（子路径 `@llm011/prism-ui/react/radio-group`）首次被 Ethan 消费。范围限定在「日程、议程与设置页」域（与并行的聊天/侧栏域不重叠）。

### 新增共享原语 `@ethan/shared/ui/radio-group`

- **底层直接使用** `PrismRadioGroup.Root` / `PrismRadioGroup.Item`（Base UI 1.10 的 `RadioGroup` + `Radio.Root`/`Radio.Indicator`），共享 Prism 内置的同一份 Base UI Context，避免 Select 第四批踩过的「两份 Base UI Context 隔离」。
- 导出 `RadioGroup` / `RadioGroupItem` 两个扁平 API（与 Checkbox/Switch 命名一致）。`RadioGroup` 的 `onValueChange(value)` 只回调值变化（点击已选中项不触发），与 Base UI 语义一致；`RadioGroupItem` 的 `label` 接受 ReactNode，也支持直接把文字作为 `children`，或给自定义样式传 `className`（落在 `prism-radio-root` 上）。两种形态都保留 `role="radiogroup"` / `role="radio"` / `aria-checked` / 键盘方向键移动并选中 / 单选组 Tab 只有一个停靠点 / 点击整行 label 切换 / `disabled`（组级与单选项）/ `name`/`form` 隐藏 input 表单取值。
- `prism-theme.css` 桥接：`.eth-prism-radio-group` 为 `inline-flex`，基础圆点尺寸 0.875rem 与 Checkbox 视觉密度一致，颜色/焦点环桥接到 Ethan token。

### 自绘 `role="radiogroup"` → `RadioGroup`（mcp-mubu-card）

- `web/components/settings/mcp-mubu-card.tsx` 与 `desktop/src/components/settings/mcp-mubu-card.tsx` 手写的 `role="radiogroup"` + `role="radio"` 按钮分段（「内建接口 / 官方 MCP」）改为 `RadioGroup` + `RadioGroupItem`：`value={way}`（`"off"` 时回落到 `preferred_mode`），`onValueChange` 触发 `apply(next, enabled)` 并同步 `/api/mubu/mode` 持久化 `preferred_mode`，`disabled={busy}` 透传。
- **「按钮式分段」变体 `eth-radio-segmented`**：原设计是 pill 分段（选中项整块 primary 底），不是圆点单选。`RadioGroupItem` 传 `className="eth-radio-segmented"` 后，`prism-theme.css`（**必须放 `@layer` 之外**——Tailwind preflight 的 `@layer base` 优先级高于 `@layer prism-base`，会吃掉 layer 里的 `padding`/字号）隐藏圆点、整块 `<label>` 变成 `px-2.5 py-1` 的 pill（选中 primary / 未选 muted 字），并保留 radio 的 a11y：圆点 span 用 `position:absolute; 1px; clip-path: inset(50%); opacity:0` 隐藏（**不能 `display:none`**，否则 `role=radio` 从可访问性树消失，读屏与 Playwright 都找不到），键盘焦点环改画在 pill label 上。
- 保留原行为：总开关关着时也能切（只记偏好）；点击 pill 文字/内边距都能切换；方向键左右在两项间循环切换并同步选中与后端。

### 原生 `<button>` → 共享 `Button`

范围内 9 个文件（双端）里的原生 `<button>` 全部替换为 `@ethan/shared/ui/button` 的 `Button`，无残留：

| 文件 | 位置 |
| --- | --- |
| `web/components/settings/mcp-mubu-card.tsx`、`desktop/src/components/settings/mcp-mubu-card.tsx` | 原 `role=radio` 按钮 → `RadioGroupItem`（见上） |
| `web/components/settings-view.tsx`、`desktop/src/components/settings-view.tsx` | 侧栏 tab 按钮、外观主题按钮、模型行「测试/删除」、Provider「重命名/删除」、预设列表项 |
| `web/components/schedule-view.tsx`、`desktop/src/components/schedule-view.tsx` | 「今天/全部」「时间轴/列表」分段切换、展开提示链接（`Button variant="link"`）、「定时任务对话 / 心跳对话」折叠头、会话行 |
| `web/components/agenda-view.tsx`、`desktop/src/components/agenda-view.tsx` | 月历「上个月/下个月/今天」、日期格、「全部标签/未分类」之外的标签筛选、事件卡内标签按钮、「清空勾选」 |
| `packages/shared/src/components/agenda-fields.tsx` | 标签「前移/后移/移除」、候选标签「+ xxx」、通知渠道设置链接 |
| `packages/shared/src/components/schedule-tags.tsx` | 场景标签 chip、移除标签 chip、添加/确认/取消标签按钮 |

- **尺寸回退**：共享 Button 自带 `h-8 px-2.5 gap-1.5 text-sm`，用 `size="xs"`/`size="icon-xs"`/`h-auto p-0 text-xs`/`rounded-none`/`justify-start`/`flex-col` 等 `className` 覆盖（tailwind-merge 正确合并，实测 `h-auto p-0` 覆盖默认 `h-8 px-2.5`），保证 pill/分段/行内按钮尺寸与原设计一致、不换行、不遮挡。
- **保留属性**：`type="button"`（避免 form 内误提交）、`disabled`、`aria-label`/`title`、`aria-pressed`/`aria-expanded`（分段切换、折叠头）、`aria-current="page"`（settings 侧栏 tab 选中态）。日程「今天/全部」「时间轴/列表」两个切换组补了 `role="group"` + `aria-label="视图模式"`/`"视图布局"`，读屏可辨、也便于测试定位。
- 没有「特殊自定义绘图/拖拽手柄/进度条内嵌点击区」等必须保留原生 `<button>` 的控件，故本范围原生 `<button>` 归零。

### 测试与真实浏览器验收

- 新增 `desktop/src/__tests__/prism-radio-group.spec.tsx`（6 例）：受控 `onValueChange` + `aria-checked` 同步、click label 文字切换、方向键 ArrowLeft/ArrowRight 移动并选中 + 单一 Tab 停靠点（Base UI 在 focus 后下一微任务提交选中，测试用 `waitFor` 等待）、组级 `disabled` 不响应点击/方向键、单选项 `disabled` 只禁用该项（已选中项再点不触发）、非受控 `defaultValue` 切换。
- 同步修 `desktop/src/__tests__/plugins-toast.spec.tsx`：`/启用/` 正则在同一页 `LarkAgentX` 卡片的「安装并启用」按钮出现后会同时命中两个按钮（原先靠时序抢跑才通过）。改为精确 `name: "启用"`（精确匹配插件卡片的启用按钮），消除竞态。
- `pnpm --filter web build`、`pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）通过。
- Desktop 全量 Vitest：**48 failed / 785 passed（833）**，失败文件仍是既有 4 个（`all-sessions-archive` 8、`all-sessions-batch` 10、`find-history-ready` 2、`knowledge-view` 28），与干净 `origin/main`（`b74d8421`）基线对比**完全一致、无新增**；通过数 785 比基线 779 多 6（新增 radio-group 用例）。
- Playwright E2E（隔离数据目录 `/tmp/ethan-prism-sched-e2e`、后端 `127.0.0.1:8979`、Web dev `127.0.0.1:3019`，Chromium 1179，**37/37 通过**）：
  - `/settings/plugins` mcp-mubu 卡片：`radiogroup` 含 2 个 `role=radio`（`data-slot=radio-group-item`）；点击「官方 MCP」→ POST `/api/mubu/mode {mode:"mcp",enabled:false}` → `aria-checked` 同步且后端 `preferred_mode=mcp`；`ArrowLeft`/`ArrowRight` 在两项间循环切换并同步后端 `internal`；点 label 文字切换；radiogroup 仅 1 个 tab 停靠点、从相邻 Switch Tab 进来落在当前选中项；点 radio 不改变旁边「启用幕布」Switch。截图核对 pill 分段（选中整块 green，文字不遮挡），旧圆点视觉已隐藏。
  - `/schedule`：`视图模式`组「今天/全部」、`视图布局`组「时间轴/列表」`aria-pressed` 翻转与卡片布局切换、标签筛选按钮与「显示已暂停」checkbox 同排不误触、会话折叠头 `aria-expanded` 翻转。
  - `/agenda`：月历「上个月/下个月/今天」切月、日期格 `aria-pressed`、「工作」标签筛选只剩工作事件、勾选 -> 出现「清空勾选」→ 点击后该按钮消失、事件取消勾选、「勾选当前筛选」checkbox 由 `mixed` 回到 `false`（非误触全选）、事件卡内标签按钮触发筛选。
  - `/settings/general`：5 个主题按钮全部带 `aria-pressed`，点击切换选中态并回切；侧栏「心跳任务」tab 按钮点击后 URL 变 `/settings/heartbeat` 且 `aria-current=page`。
  - 浅色与 `.dark` 两套主题各截图核对（mubu 分段、schedule 头部按钮组、agenda 筛选行/事件卡/月历、settings 主题按钮/侧栏）：按钮未因 padding/高度变化换行或错位，文字可读。

## 第九批：ConfirmDialog 接入 Prism AlertDialog

`packages/shared/src/components/confirm-dialog.tsx` 从共享 Dialog 兼容层切换到 `@llm011/prism-ui@0.2.0/react/alert-dialog`，但保持双端 `ConfirmDialog` 调用点依赖的 `ConfirmDialogProps` 不变（当前约 24 个 `<ConfirmDialog>` 调用）：

- 保留 `open`、`title`、`description`、`confirmLabel`、`cancelLabel`、`destructive`、`onConfirm`、`onCancel`；`destructive=false` 使用 `tone="default"`，其余使用 `tone="danger"`。
- Base UI AlertDialog 按设计禁用遮罩点击关闭；兼容层在独立 Portal 容器上补回 Ethan 旧 Dialog 的遮罩点击取消，Esc 仍走 `onOpenChange(false)`。
- 保留按钮的 Ethan variant（取消 outline、确认 destructive/default），不把 Prism 默认 `Close` 按钮直接暴露为确认动作；`onConfirm` 仍由业务回调决定是否关闭。
- 用 `MutationObserver` 给 Prism popup 补 `eth-alert-dialog`、`data-slot="dialog-content"` 与 Ethan 盒模型；CSS 修正放在 cascade layer 外，避免 Tailwind preflight 覆盖 padding/margin。
- 新增 `desktop/src/__tests__/prism-confirm-dialog.spec.tsx`，覆盖 danger/default tone、按钮文案与回调、Esc、遮罩取消和卸载。

真实浏览器验收使用隔离数据目录与临时本地预览路由（验收后删除，未提交）：AlertDialog 居中显示，标题/描述/取消/删除按钮正确，z-index 为 101/100，Footer 为 Ethan 旧确认框的 16px 内边距与分隔线；初始焦点落在“取消”而非危险确认按钮，真实浏览器中 Tab 仅在弹窗按钮间循环，Esc 关闭后焦点回到触发控件，Esc 与确认按钮分别回调 cancel/confirm 并卸载。jsdom 不执行浏览器默认 Tab 焦点移动，因此单测只断言初始焦点、关闭卸载与回调次数，Tab 循环由真实浏览器验收覆盖。另用受控 harness 覆盖“从已打开 Dialog 进入确认框”的嵌套场景，确认框关闭后外层 Dialog 仍保留。

## 第十批：Progress 共享原语与真实进度条接入

新增 `@ethan/shared/ui/progress`，底层使用 Prism 0.2.0 的 `Progress.Root/Track/Indicator`，保留 `value/min/max` 数值、`role="progressbar"`、`aria-valuenow/min/max`、`aria-label` 与 `aria-valuetext` 契约；`value=null` 表示不确定进度。

真实消费点：

- 历史对话导入：批量导入时展示 `done/total` 进度条，同时保留“正在导入 x/y 条”文本。
- Desktop 更新下载：替换自绘 `h-1` 进度条，保留百分比文本、下载卡片布局与 `w-40` 宽度。

桥接样式将 Prism 默认双列 grid 改为 Ethan 常用的块级轨道；`trackClassName/indicatorClassName/className` 可覆盖尺寸。共享层对 `min/max/value` 做有限数与范围归一化：`max===min` 的 0/0 按完成态 100% 处理，反转范围回退 0–100，超界值裁剪，非有限值保持不确定态，避免 `NaN%` 或 ARIA 不一致。新增 Progress 边界测试与 UpdateToast 测试；真实浏览器验证动态更新到 100%、3/10=30%、42%、0/0 完成态、null 三态、深色主题和 `prefers-reduced-motion` 下指示条 transition 为 0s（临时预览路由验收后删除，未提交）。

## 第十一批：Spinner 共享原语与按钮内加载态

新增 `@ethan/shared/ui/spinner`，底层使用 Prism 0.2.0 的 Spinner（`role="status"`、`sm/md/lg`、`prefers-reduced-motion`），保留 Ethan 的 `data-slot`、尺寸与文本颜色类；按钮内的纯视觉加载图标标记 `aria-hidden`，避免与按钮文本重复播报。

首个真实消费点为历史对话导入对话框的「预览」和「导入所选」按钮加载态；其余 40+ 处 Loader2 图标暂不批量替换，避免在未逐一核对尺寸/颜色/aria 上下文时扩大改动。

真实浏览器验收临时预览路由（已删除）：三档尺寸为 17/20/30px，边框旋转动画为 `prism-spin 0.7s`，文本颜色桥接生效；`prefers-reduced-motion: reduce` 下动画停止并降低不透明度。

## 第十二批：剩余可见文本输入/文本域统一到 Prism 原语

将业务代码中剩余的可见原生 `<input>`（文本、数字、日期、搜索、重命名、内联链接等）和 `<textarea>` 统一替换为已有的 `@ethan/shared/ui/input` / `textarea` 兼容层，覆盖 Web/Desktop/Shared 共 28 个文件。

保留：

- 所有受控/非受控 `value/defaultValue`、`onChange`、`onKeyDown`、IME `isComposing`、`ref`、`autoFocus`、`disabled`、`aria-label/placeholder` 与自定义尺寸/布局类。
- `<input type="file">` 隐藏上传控件（3 处）、Checkbox/Switch 内部隐藏 input（已有原语内部实现）、历史导入的原生 `<select>`（需单独迁移到 Select 复合 API）、`<details>` 折叠区和测试文件。

真实浏览器验收：聊天输入框多行值、查找输入框、设置数字输入和 390px 移动布局均正常，`data-slot` 已落到 Prism 根元素；双端构建与 72 个输入相关测试通过。

普通聊天输入框和运行中「补充信息」仍使用 Prism Textarea，但通过聊天专用的嵌入式适配器取消独立字段默认描边，统一由外壳显示焦点；正文和占位使用不带额外透明度的主题色。补充框的提交快捷键由聊天业务处理，不改变共享 Textarea 的原生键盘行为。

## 第十三批：Tooltip 接入 Prism 0.3.1

Prism 0.3.1 的 Tooltip 已开放 Ethan 所需的 `side/align/alignOffset/sideOffset/collisionPadding/className/positionerClassName/arrow`，并导出 Arrow。`@ethan/shared/ui/tooltip` 因此从 Base UI 骨架切换到 Prism Tooltip，同时：

- 保留全部 Root/Provider/Trigger/Content 名称、`render` 透传、`delay`、键盘 focus 触发、Esc 关闭与 Portal 行为；
- 默认启用 Arrow，Arrow 颜色通过桥接 CSS 跟随 Ethan 气泡背景（`bg-foreground` 或调用方 `bg-popover`）；
- 保留长文本 `max-w-[min(80vw,500px)]`、`max-h-[200px] overflow-auto`、多行/居中/左对齐等调用点样式；
- 将 Web/Desktop 与 Prism 的 `@base-ui/react` 统一到 1.10.0，避免两套 Tooltip/Menu Context 隔离。

真实浏览器验收（隔离数据目录与临时预览路由，验收后删除）：长文本 500×114、限高 200px 可滚动；`side="bottom" align="start" sideOffset=8` 定位与 Arrow 正确；顶部/右侧/多行提示正常；键盘 focus 可显示、Esc 可关闭；390px 窄屏宽度 312px 不溢出；深色主题背景/文字/箭头对比正常。相关 Tooltip 测试与双端构建通过。

## 第十四批：DropdownMenu 接入 Prism 0.3.1

Prism 0.3.1 的 DropdownMenu 已补齐 Ethan 所需的 `className`、`side/align/sideOffset/alignOffset/collisionPadding`、`onClick`、Arrow、Group/Label、Submenu、Checkbox/Radio item。`@ethan/shared/ui/dropdown-menu` 因此从 Base UI Menu 骨架切换到 Prism DropdownMenu，同时保留 Ethan 的 `data-slot`、默认尺寸/动画、popover 视觉类、destructive item、`inset` 业务参数和全部既有导出。

真实浏览器验收（隔离数据目录与临时预览路由，验收后删除）：Server 切换菜单在底部向上展开（`side="top"`，256px）；主题菜单向下展开并支持方向键/Esc；复合菜单包含 Group/Label/Separator/Checkbox/Radio/Submenu，子菜单向右侧展开；390px 窄屏宽 224px 且不溢出；深色主题背景/文字正常。双端构建与相关测试通过。

## 第十五批：文档 Markdown 表格接入 Prism Table

新增 `@ethan/shared/ui/table` 兼容层，仅复用 Prism 0.3.1 Table 的外壳与滚动容器（关闭默认玻璃描边/阴影、hover 与 grid 分隔），表面和边框由 Ethan token 桥接。本批仅替换 Web/Desktop 文档视图 Markdown 表格的外层容器；`th/td` 仍由 docs-view 的 Markdown 渲染器使用原生 Ethan 类，不声称迁移单元格。聊天 Markdown 的 `.table-wrapper` 滚动契约、PPT 表格和工具等级表保持现有业务布局，不做强制重写。

真实浏览器与 main 同视口对比：390px 下两侧内容表格宽度均为 306px，main 滚动区 96px、本分支因 Prism 滚动条 gutter 为 90px，属于容器宽度差异而非内容列压缩；横向滚动不溢出。键盘 End/方向键在 main 与本分支均不能稳定滚动到末列（既有滚动容器行为），本批不扩大修复范围。亮/暗主题外壳背景和边框使用 Ethan token。相关滚动与 Markdown 测试通过。

## 第十六批：升级 `@llm011/prism-ui@0.6.3` 并接入 `ScrollArea`

### 升级与回归排查（`0.3.1 -> 0.6.3`）

- `@llm011/prism-ui` 从 `0.3.1` 升级到精确版本 `0.6.3`（同步 `pnpm-workspace.yaml` 的 `minimumReleaseAgeExclude` 与 `pnpm-lock.yaml`）。
- 主题桥接核查：`0.6.1`/`0.6.2` 新增的 `prism-light`（冰川日光棱镜）与 `prism`（深海暗黑棱镜）均仅作用于显式 `[data-prism-theme="prism"]` / `[data-prism-theme="prism-light"]` 选择器；Ethan 通过 `:root:root` / `:root:root .prism-root` / `:root:root [data-prism-theme]`（特异性 `(0,2,0)`/`(0,3,0)`）桥接 `--prism-*` token 并由 `.dark` 控制 `color-scheme`，亮色与暗色主题未被覆盖。
- 已迁移原语（Button、Dialog、AlertDialog、Input/Textarea、Avatar、Checkbox、Switch、RadioGroup、Badge、Card、Separator、Alert、Progress、Spinner、Tooltip、DropdownMenu、Table）在 `0.6.3` 下单测全部通过；`0.6.3` 对 `.prism-table__scroll` 修复了横向溢出时的垂直 wheel scroll chaining（`overscroll-behavior-x: contain; overscroll-behavior-y: auto`）。

### `ScrollArea` 兼容层与消费点

- `@ethan/shared/ui/scroll-area` 底层从 `@base-ui/react/scroll-area` 切换到 `@llm011/prism-ui/react/scroll-area`（`PrismScrollArea` / `PrismScrollBar`），保留 `ScrollArea`、`ScrollBar`、`data-slot="scroll-area"`/`"scroll-area-scrollbar"`、`viewportRef`、`onScroll`、`onReachTop`/`onReachBottom`/`reachThreshold`、`verticalScrollbar`/`horizontalScrollbar`、`scrollbarVisibility`、`prism-scroll-area--bleed` 与复合子组件导出。
- 样式桥接（`prism-theme.css`）：
  - `.eth-scroll-area.prism-scroll-area` 使用 `display: flex; flex-direction: column;` + viewport `flex: 1 1 auto; min-block-size: 0;`，确保 `max-h-72`（历史导入弹窗）与 `flex-1` 容器均能正确约束 viewport 高度并滚动。
  - `.prism-scroll-area--bleed` 负边距与滚动条占位 `padding-inline-end` / `padding-block-end` 放在 `@layer` 之外，避免 Tailwind v4 `@layer base` preflight（`* { margin: 0; padding: 0 }`）覆盖 `@layer prism-base` 的边距/内边距规则。
- 消费点核对（共 17 处共享/Web/Desktop `ScrollArea` 调用点均通过 `@ethan/shared/ui/scroll-area` 自动接入，无调用签名变更）：
  - Shared：`history-import-dialog.tsx`（`max-h-72`）。
  - Web & Desktop：`memory-view.tsx`（含 `viewportRef`）、`documents-view.tsx`、`schedule-view.tsx`、`background-tasks-view.tsx`、`skills-view.tsx`、`knowledge-view.tsx`、`channels-view.tsx`。
- 保留的例外（不强行重写）：聊天消息流、左右侧边栏（使用 `useScrollbarAutoHide` 与 `theme-scrollbars.css` 原生滚动条槽位方案，保留指针拖拽与惯性手感）、Markdown `.table-wrapper`/代码块、PPT 预览及工具等级表。

### 剩余未迁移原语在 `0.6.3` 中的就绪清单

| 原语 / 能力 | `0.6.3` 状态 | 缺口 / 迁移说明 |
| --- | --- | --- |
| `Drawer` / `Sheet` | **已于第十七批接入** | `@ethan/shared/ui/sheet` 底层切换至 `@llm011/prism-ui/react/drawer`（`Drawer`） |
| `Toast` | **已于第十七批接入** | 新增 `@ethan/shared/ui/toast`，`@ethan/shared/components/toaster` 切换至 Prism `ToastProvider` / `toast()` |
| `Pagination` | **已就绪**（0.5.0 新增 `/react/pagination`） | 支持页码与游标模式、省略号、ARIA 与 `zh-CN` i18n；Ethan 当前多为滚动加载，按需启用 |
| `Panel` | **已就绪**（0.4.0 新增 + 0.5.0 增强） | 支持 `flush`、`divider`、`collapsible`、`loading`/`empty`、`stickyHeader` |
| `Popover` | **已就绪**（0.2.0 新增 `/react/popover`） | 基础弹出层已可用，可按页面需要替换手写浮层 |
| `Tabs` / `Accordion` / `Slider` / `Toggle` / `ToggleGroup` / `PreviewCard` / `Kbd` | **已就绪** | 0.0.1–0.2.0 已提供，当前 Ethan 无共享封装或仅有局部手写实现，按后续批次需要启用 |
| `Select`（定位与滚动箭头） | **仍有缺口** | Prism `Select.Content` 仍固定 `align="start"` / `sideOffset={6}`，不开放定位覆盖与 `ScrollUpArrow`/`ScrollDownArrow`；当前兼容层继续屏蔽定位 props 差异 |
| `Command` / `InputGroup` | **无对应导出** | `0.6.3` 未提供 `Command`（cmdk 封装）与 `InputGroup`，继续保留 Ethan 自有共享封装 |

## 第十七批：Drawer/Sheet 与 Toast 迁移

### 1. Sheet / Drawer 迁移

- `@ethan/shared/ui/sheet.tsx` 底层从 `@base-ui/react/dialog` 切换到 `@llm011/prism-ui/react/drawer`（`Drawer`），完整保留 `Sheet`、`SheetTrigger`、`SheetClose`、`SheetContent`、`SheetHeader`、`SheetFooter`、`SheetTitle`、`SheetDescription`、`SheetPortal`、`SheetOverlay` 导出、`side`（`right`/`left`/`bottom`/`top`）、`className`、`showCloseButton` 与 `data-slot` 约定。
- 使用独立 Portal 容器配合 `MutationObserver` 将 `.dark` 主题实时同步为 `data-prism-theme="dark" | "light"`，并透传 `className`、`style`、`onClick` 与 `data-*`/`aria-*`；移除旧版 `z-50`，恢复 Prism 默认层叠顺序（`--prism-z-drawer: 90` < `dialog: 100` < `float: 110` < `toast: 130`）。
- 消费点核查：Web/Desktop `all-sessions-view.tsx`（`w-[520px] max-w-[80vw]` / `w-[820px] max-w-[90vw] p-0`）与 Shared `search-card-carousel.tsx`（`sm:max-w-md` + `overflow-y-auto`）均无需修改调用签名，390px 窄屏下无横向溢出。

### 2. Toast 迁移与保留例外

- 新增共享封装 `@ethan/shared/ui/toast.tsx`，导出 `Toast`、`ToastProvider`、`useToast`、`toast` 与完整类型，同步 `data-prism-theme` 到 `.prism-toast-viewport`。
- `@ethan/shared/components/toaster.tsx` 底层切换至 `@ethan/shared/ui/toast`（`position="top-center"`、`maxToasts={3}`、`defaultDuration={3500}`，`error`/`danger` 默认 `5000ms`），保留 `toast.success` / `toast.error` / `toast.info` 既有调用契约并扩展 `toast.warning` / `toast.danger` / `action` / `description` / `dismissAll`，Web（`web/app/providers.tsx`）与 Desktop（`desktop/src/App.tsx`）及全部业务消费点（`schedule-tags`、`schedule-view`、`chat-header`、`plugins-tab`、`mcp-mubu-card`）无缝接入。
- **样式桥接**（`packages/shared/src/ui/prism-theme.css`）：
  - 在 `@layer prism-base` 中补充 `--prism-glass-surface-strong: var(--popover)` 与 `--prism-glass-border: var(--border)`，避免 `.dark` 模式下沿用 Prism 默认浅色玻璃底色；
  - 将 `.eth-prism-drawer.prism-drawer-popup` 边框与 `.eth-prism-toast-viewport .prism-toast` 内边距/边框放在 `@layer` 外，避免被 Tailwind v4 `@layer base` preflight 归零。
- **保留例外（不强行替换）**：
  - `web/components/update-toast.tsx`：Service Worker 更新横幅（`SKIP_WAITING` + `window.location.reload()`），属于 SW 生命周期常驻横幅而非命令式瞬态 toast；
  - `desktop/src/components/update-toast.tsx`：Tauri 桌面端自动更新卡片（含 `downloading` 阶段 `@ethan/shared/ui/progress` 进度条、`ready` 阶段版本说明与「立即安装并重启」/「下次再说」、`error` 态），属于多状态持久化更新控件。

### 3. 剩余待迁移项状态

- 已就绪待按需启用：`Popover`、`Pagination`、`Panel`、`Tabs`、`Accordion`、`Slider`、`Toggle`、`ToggleGroup`、`PreviewCard`、`Kbd`。
- 仍有缺口 / 保持自有实现：`Select`（定位与滚动箭头受 Prism API 限制）、`Command`、`InputGroup`、`UpdateToast`（Web SW 横幅与 Desktop Tauri 更新卡片）。

### 第十六批验证记录

- `pnpm install --frozen-lockfile`：通过。
- `pnpm --filter web build` 与 `pnpm --filter ethan-desktop build`（含 `tsc --noEmit`）：通过。
- 单测：`desktop/src/__tests__/prism-scroll-area.spec.tsx`（3/3）及全部 9 个 Prism 专项测试文件（69/69）通过；全量 Vitest 存在基线既有 4 个文件 48 个失败，无新增失败。
- 无头 Chromium 验收（隔离临时目录 + 临时本地路由，验收后已删除）：
  - `max-h-72`（288px）viewport 可滚动（`scrollHeight=1109 > clientHeight=286`），滚轮与键盘 `PageDown` 均正常滚动；
  - `prism-scroll-area--bleed` 贴边对齐实测 `rootRight === shellInnerRight === 1255`（`marginInlineEnd: -16px`）；
  - 嵌套滚动互不干扰，`onReachTop`/`onReachBottom` 均正常触发；
  - 亮色（`lab(90.9088 -4.60503 1.33663)`）与暗色（`lab(100 0 0 / 0.12)`）滚动条滑块随主题切换；390px 窄屏 `scrollWidth === 390` 无横向溢出；
  - 抽检 `Tooltip`、`DropdownMenu`、`Dialog` 与 `Table`（`overscroll-behavior-x: contain; overscroll-behavior-y: auto`）在 `0.6.3` 下无回归。

## 后续批次建议

1. **浮层兼容层**：Tooltip 已在第十三批接入，DropdownMenu 已在第十四批接入；剩余浮层如 Popover/Sheet/Command 仍按独立契约评估。
2. **表单控件剩余项**：Select 定位参数与滚动箭头仍受 Prism API 限制；Checkbox/Switch 已完成业务调用点迁移。
3. **展示与布局**：Badge、Card、Separator、Progress、Spinner、Table（文档 Markdown 场景）已接入；ScrollArea、InputGroup、Command、Sheet、Popover、Toast、Skeleton 等继续按真实消费点迁移。
4. **独立页面**：登录、下载、隐私政策、Docs、Desktop Countdown、PPT Preview、`a2ui-test` 单独验收。
5. **原生控件替换**：可见文本 `<input>/<textarea>` 已在第十二批统一到共享 Input/Textarea；剩余 `<input type="file">`、原生 `<select>`、`<details>`、`<table>`、`<form>` 按独立风险和真实消费点迁移。

## Prism 0.0.1 没有对应实现的能力

以下 Ethan 现有组件/模式不能简单替换为正式包导出，需保留、自建适配或等待上游扩展：

- Sheet / Drawer、Popover、Toast / Sonner、Command / Combobox。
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
