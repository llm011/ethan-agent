import { defineConfig } from "vitest/config";
import path from "node:path";

export default defineConfig({
  resolve: {
    alias: {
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
