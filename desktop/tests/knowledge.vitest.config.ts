import { defineConfig, mergeConfig } from "vitest/config";
import { createRequire } from "node:module";
import base from "../vitest.config";

// Cross-end component tests must share one React runtime even with linked dependencies.
const desktopRequire = createRequire(new URL("../package.json", import.meta.url));
const webRequire = createRequire(new URL("../../web/package.json", import.meta.url));
export default mergeConfig(base, defineConfig({
  resolve: {
    alias: {
      "react/jsx-dev-runtime": desktopRequire.resolve("react/jsx-dev-runtime"),
      "react/jsx-runtime": desktopRequire.resolve("react/jsx-runtime"),
      react: desktopRequire.resolve("react"),
      "lucide-react": desktopRequire.resolve("lucide-react"),
      "next/navigation": webRequire.resolve("next/navigation"),
    },
  },
  test: {
    include: ["src/__tests__/knowledge-api.spec.ts", "src/__tests__/knowledge-view.spec.tsx"],
  },
}));
