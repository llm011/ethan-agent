# Web / Desktop 表格横滑

## 修复范围

Markdown 渲染器的 `.prose .table-wrapper` 保留 `overflow-x: auto`、原有 `overflow-y: hidden` 和触摸惯性滚动，只增加 `overscroll-behavior-x: none`：禁用横向边缘回弹和横向滚动链，不设置 shorthand，不改变默认的 `overscroll-behavior-y: auto`，也不添加拦截 wheel/touch 的 JavaScript。

双端已有容器背景 `color-mix(in oklch, var(--background) 94%, var(--primary))`，保持不变；在其前添加 `background-color: var(--background)`，供不支持混色的浏览器兜底。表头、偶数行、hover 的背景及透明奇数行不变，不使用固定白色或强制给单元格铺底。

涉及 `web/app/globals.css` 与 `desktop/src/styles.css`，不影响独立的 `.share-prose` 分享导出表格。

## 滚动条自动隐藏（横向）

表格容器的横向滚动条与对话消息流的竖向滚动条共用同一套自动隐藏：

- `.table-wrapper` 在 Markdown 组件里带 `data-scrollbar-autohide` 标记；对话消息流容器
  用 `useScrollbarAutoHide({ delegate: true })`（`packages/shared/src/lib/scrollbar-autohide.ts`）
  在捕获阶段接管子树里所有带标记的子节点（含 `MutationObserver` 跟进流式新增节点），
  滚动时滑块显色、停止 600ms 后变透明；指针停在滚动条槽位（容器底缘）时保持可见。
- `web/app/globals.css` / `desktop/src/styles.css` 里原先写死的
  `.prose .table-wrapper::-webkit-scrollbar-thumb` 颜色已移除，改由共享的
  `packages/shared/src/ui/theme-scrollbars.css` 统一管理（只在
  `data-scrollbar-visible` 存在时才把滑块画透明——阅读模式 / 分享页等没有对话容器
  驱动的场景保持浏览器默认颜色，不会变成永久透明）。
- 滚动条槽位宽度不变（不用 `display: none` / `scrollbar-width: none`），显隐之间无布局位移。

## 自动回归

在仓库根目录：

```bash
pnpm install --frozen-lockfile
pnpm build:web
pnpm build:desktop
cd web
node node_modules/@playwright/test/cli.js test tests/table-overscroll.spec.ts --project=chromium --reporter=html --workers=2
```

测试无需后端或常驻服务，将两端实际生产构建 CSS 加载到与 Markdown 表格相同的 DOM 结构，覆盖四种浅色主题和深色模式，共 10 个用例：

- computed overscroll 为 x=`none`、y=`auto`；overflow x=`auto`、y=`hidden`。
- 宽表 `scrollWidth > clientWidth`；`scrollLeft=120` 正常生效；横向 wheel 正常滚动，两端边界仍可到达。
- 在宽表上发送纵向 wheel，外层会话容器 `scrollTop` 增加，纵向未被拦截。
- 容器背景不透明，仍为原有主题混色；奇数行透明，偶数行和表头混色保持不变。
- 报告包含 computed 状态与主题截图，默认位于 `web/playwright-report/`（本地生成，不提交）。历史验证曾将报告移至 `/tmp/ethan-table-overscroll-playwright-report/`，该临时目录不保证当前仍存在。

历史修复验证记录：双端构建及其 TypeScript 检查通过，Chromium 10/10 通过。本次文档审计只核对实际双端 CSS 与测试源码，不启动真实浏览器，不重复宣称这些实测已执行。Next 提示锁定的 TypeScript 5.0.2 低于推荐 5.1；Desktop 有原有动态导入及大 chunk 提示，本次不升级依赖或拆分无关模块。

## 原生手势验收边界

Chromium 的自动 wheel 与 DOM 检查只证明生产 CSS 和普通滚动行为，**不证明 macOS WKWebView 的真实触控板快速横滑回弹已验收**。旧 WebView 若不支持 `overscroll-behavior-x`，主题底色只能降低露白，不能保证取消原生弹性。

后续原生验收需在安装了该修复的 Desktop 中，用真实触控板快速横滑至宽表左右两端并继续滑动，检查无弹性露白；同时验证横滑仍可读完所有列、纵向能继续滚动会话，并在浅色与深色模式检查斑马纹和 hover。本次不安装、部署或提交。
