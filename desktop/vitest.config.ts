import { defineConfig } from "vitest/config";
import path from "node:path";
import { createRequire } from "node:module";

const desktopRequire = createRequire(new URL("./package.json", import.meta.url));
const webRequire = createRequire(new URL("../web/package.json", import.meta.url));

export default defineConfig({
  resolve: {
    alias: {
      // Cross-client tests must resolve mocks and components to the same modules,
      // including when node_modules is linked from another worktree.
      "react/jsx-dev-runtime": desktopRequire.resolve("react/jsx-dev-runtime"),
      "react/jsx-runtime": desktopRequire.resolve("react/jsx-runtime"),
      react: desktopRequire.resolve("react"),
      "lucide-react": desktopRequire.resolve("lucide-react"),
      "next/navigation": webRequire.resolve("next/navigation"),
      // The dual-client lifecycle regression imports Web's IndexedDB dependency.
      "@/lib/session-db": path.resolve(__dirname, "../web/lib/session-db.ts"),
      "@/app/layout-shell": path.resolve(__dirname, "../web/app/layout-shell.tsx"),
      "@": path.resolve(__dirname, "./src"),
      "@ethan/shared": path.resolve(__dirname, "../packages/shared/src"),
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/__tests__/setup.ts"],
  },
});
