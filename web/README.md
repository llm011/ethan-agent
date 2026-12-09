# Ethan Web

Ethan 的 Next.js App Router 前端，不是默认 create-next-app 示例。业务组件与 Desktop 共享，但 Web 使用 Next.js，Desktop 使用 Vite/React/Tauri；改业务功能时必须同步两端。

## 本地开发

从仓库根目录运行：

```bash
pnpm install
pnpm dev:web
```

默认开发地址 `http://localhost:3000`；后端需另行运行，默认端口 8900。查看 `web/lib/api.ts` 及共享 API 模块的实际地址/认证配置。开发后端应使用独立数据目录和 `ETHAN_NO_WATCHDOG=1`，避免接管生产服务。

## 构建与部署

```bash
pnpm build:web
```

`next.config.js` 默认 `output: 'export'`，产物为 `web/out`。`NEXT_OUTPUT` 可覆盖输出模式；`NEXT_PUBLIC_BASE_PATH` 用于子路径部署。后端生产服务挂载 `ethan/web_dist`，构建后需安装产物并重启，单纯修改源码或重启后端不会构建前端。

GitHub Pages 使用 `.github/workflows/deploy-docs.yml`：先生成 `web/public/docs-data`，再构建 Next.js 静态站；不是默认 Vercel 部署，也不由 MkDocs 发布。

详见 [接口层](../docs/interface.md)、[安装](../docs/installation.md)、[发布](../docs/release.md)、[文档索引](../docs/README.md)。运行中的 FastAPI `/docs` 是 OpenAPI，不等于这里的项目文档页面。

## 修改前

查看 [开发规范](AGENTS.md) 与 [补充规则](CLAUDE.md)。对照实际安装的 Next.js 版本和可用参考资料，不假定所有版本的 API 完全一致。构建通过不能代替浏览器、原生 WebView 或客户端上线验证。
