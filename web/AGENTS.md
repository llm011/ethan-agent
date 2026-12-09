<!-- BEGIN:nextjs-agent-rules -->
# This is NOT the Next.js you know

Check the installed version in `web/package.json` before relying on remembered Next.js APIs. If the installed distribution provides `node_modules/next/dist/docs/`, read the relevant guide; otherwise use the matching official documentation. Do not treat that optional directory as a prerequisite that always exists. Heed deprecation notices.

Ethan uses App Router with static export by default (`next.config.js`). Run workspace commands from the repository root (`pnpm dev:web`, `pnpm build:web`), and keep shared Web/Desktop business changes in sync. See [Web README](README.md) and [interface architecture](../docs/interface.md).
<!-- END:nextjs-agent-rules -->
