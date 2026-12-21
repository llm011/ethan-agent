import { describe, expect, it } from "vitest";
import { shouldReconcileZombieStream } from "@ethan/shared/chat/zombie-stream";

const T0 = 1_000_000;
const GRACE = 90_000;

describe("shouldReconcileZombieStream", () => {
  it("reconciles when streaming is stale beyond grace and server says not active", () => {
    expect(
      shouldReconcileZombieStream(
        true, "s1", new Set(["other"]), T0, T0 + GRACE + 1, GRACE
      )
    ).toBe(true);
  });

  it("does not reconcile within the grace window (live reconnect chain may still be running)", () => {
    expect(
      shouldReconcileZombieStream(
        true, "s1", new Set(), T0, T0 + GRACE - 1, GRACE
      )
    ).toBe(false);
  });

  it("does not reconcile while the server still reports the session active", () => {
    expect(
      shouldReconcileZombieStream(
        true, "s1", new Set(["s1"]), T0, T0 + GRACE + 1000, GRACE
      )
    ).toBe(false);
  });

  it("does not reconcile when not streaming or no session", () => {
    expect(shouldReconcileZombieStream(false, "s1", new Set(), T0, T0 + 999_999, GRACE)).toBe(false);
    expect(shouldReconcileZombieStream(true, "", new Set(), T0, T0 + 999_999, GRACE)).toBe(false);
  });

  it("does not reconcile without a known streaming start time", () => {
    expect(shouldReconcileZombieStream(true, "s1", new Set(), 0, T0, GRACE)).toBe(false);
  });
});
