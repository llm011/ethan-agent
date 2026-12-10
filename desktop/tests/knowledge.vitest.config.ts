import { defineConfig, mergeConfig } from "vitest/config";
import base from "../vitest.config";

// Use the default runner's cross-client module aliases; only narrow the suite.
export default mergeConfig(base, defineConfig({
  test: {
    include: ["src/__tests__/knowledge-api.spec.ts", "src/__tests__/knowledge-view.spec.tsx"],
  },
}));
