import { webcrypto } from "node:crypto";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SupplementHttpError, supplementFailureText, type SupplementFailure } from "@ethan/shared/chat/supplement-error";
import { useRejectedSupplements } from "@ethan/shared/chat/use-rejected-supplements";

const endpoint = "https://fixture.invalid/private-path-fixture";
const originalDraft = "  Synthetic draft\n  ";
const entry = { id: "synthetic-id", draft: originalDraft, failure: "run-ended" as const };
const prefix = "ethan:rejected-supplements:v2:";

function renderRecovery(url = endpoint, session = "synthetic") {
  return renderHook(() => useRejectedSupplements(url, session));
}

async function writeFixture(url: string, session = "synthetic") {
  const { result, unmount } = renderRecovery(url, session);
  await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
  expect(result.current.recoveryMemoryOnly).toBe(false);
  unmount();
}

beforeEach(() => { vi.stubGlobal("crypto", webcrypto); });
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.removeItem("ethan_active_server_id");
  localStorage.removeItem("ethan_server_profiles");
  sessionStorage.clear();
});

describe("Rejected supplement storage privacy", () => {
  it("digests the entire scope and separates encoded paths, installations, profiles and sessions", async () => {
    const urls = [endpoint, "https://fixture.invalid/%70rivate-path-fixture", "https://fixture.invalid/other-installation"];
    for (const url of urls) await writeFixture(url);
    await writeFixture(endpoint, "other-session");
    localStorage.setItem("ethan_server_profiles", JSON.stringify([{ id: "other-profile", url: endpoint }]));
    localStorage.setItem("ethan_active_server_id", "other-profile");
    await writeFixture(endpoint);
    const keys = Object.keys(sessionStorage);
    expect(keys).toHaveLength(5);
    for (const key of keys) {
      expect(key).toMatch(/^ethan:rejected-supplements:v2:[a-f0-9]{64}$/);
      expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual([entry]);
    }
    await writeFixture(endpoint);
    expect(Object.keys(sessionStorage)).toEqual(keys);
  });

  it("persists the exact draft and only whitelisted error categories and fields", async () => {
    const { result } = renderRecovery();
    const raw = { ...entry, failure: "test-response-credential" as SupplementFailure, error: "test-error-credential" };
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, raw); });
    const [key] = Object.keys(sessionStorage);
    expect(key.startsWith(prefix)).toBe(true);
    const stored = sessionStorage.getItem(key)!;
    expect(JSON.parse(stored)).toEqual([{ ...entry, failure: "failed" }]);
    expect(stored).not.toContain("credential");
    expect(result.current.recoveryMemoryOnly).toBe(false);
  });

  it.each([
    "https://fixture-user:fixture-password@fixture.invalid/path",
    "https://@fixture.invalid/path", "https://fixture.invalid/path?x=1", "https://fixture.invalid/path?",
    "https://fixture.invalid/path#fragment", "https://fixture.invalid/path#", "https://fixture.invalid/a/../path",
    "https://fixture.invalid/%xx", "https://fixture.invalid:443/path", "invalid address", "",
  ])("keeps credential-bearing or ambiguous addresses in memory (fixture %#)", async (address) => {
    const { result } = renderRecovery(address, "ambiguous-fixture");
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    expect(Object.keys(sessionStorage)).toEqual([]);
    expect(result.current.recoveryMemoryOnly).toBe(true);
    expect(result.current.rejectedSupplements).toEqual([entry]);
    await act(async () => { await result.current.updateRejectedSupplement(entry.id); });
  });

  it("never reads or migrates a legacy raw-address key", async () => {
    const legacy = `ethan:rejected-supplements:${JSON.stringify(["default", endpoint, "synthetic"])}`;
    sessionStorage.setItem(legacy, JSON.stringify([{ ...entry, draft: "Legacy fixture" }]));
    const { result } = renderRecovery();
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    expect(result.current.rejectedSupplements).toEqual([entry]);
    expect(Object.keys(sessionStorage).filter(key => key.startsWith(prefix))).toHaveLength(1);
    expect(sessionStorage.getItem(legacy)).toContain("Legacy fixture");
  });

  it("keeps an unresolved configured profile in memory instead of using the default key", async () => {
    localStorage.setItem("ethan_server_profiles", JSON.stringify([{ id: "configured-profile", url: endpoint }]));
    const { result, rerender } = renderRecovery(endpoint, "profile-fixture");
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    expect(Object.keys(sessionStorage)).toEqual([]);
    expect(result.current.recoveryMemoryOnly).toBe(true);
    localStorage.setItem("ethan_active_server_id", "other-unresolved-profile");
    rerender();
    expect(result.current.rejectedSupplements).toEqual([]);
    localStorage.removeItem("ethan_active_server_id");
    rerender();
    expect(result.current.rejectedSupplements).toEqual([entry]);
    await act(async () => { await result.current.updateRejectedSupplement(entry.id); });
  });

  it("does not write a reusable key when Web Crypto is unavailable", async () => {
    vi.stubGlobal("crypto", {});
    const { result } = renderRecovery(endpoint, "crypto-fixture");
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    expect(Object.keys(sessionStorage)).toEqual([]);
    expect(result.current.recoveryMemoryOnly).toBe(true);
    await act(async () => { await result.current.updateRejectedSupplement(entry.id); });
  });

  it("preserves unread drafts when storage access returns", async () => {
    const storage = sessionStorage;
    await writeFixture(endpoint, "restricted-fixture");
    const [key] = Object.keys(storage);
    const write = vi.fn();
    vi.stubGlobal("sessionStorage", {
      getItem() { throw new DOMException("Blocked", "SecurityError"); },
      setItem: write,
    });
    const { result } = renderRecovery(endpoint, "restricted-fixture");
    const second = { ...entry, id: "second-id", draft: "Second synthetic draft" };
    await act(async () => { await result.current.updateRejectedSupplement(second.id, second); });
    expect(write).not.toHaveBeenCalled();
    expect(result.current.recoveryMemoryOnly).toBe(true);
    expect(result.current.rejectedSupplements).toEqual([second]);
    expect(JSON.parse(storage.getItem(key)!)).toEqual([entry]);
    vi.stubGlobal("sessionStorage", storage);
    await act(async () => { await result.current.updateRejectedSupplement(second.id); });
    expect(JSON.parse(storage.getItem(key)!)).toEqual([entry]);
    expect(result.current.rejectedSupplements).toEqual([entry]);
    expect(result.current.recoveryMemoryOnly).toBe(false);
  });

  it("keeps an unrecognized stored value intact", async () => {
    await writeFixture(endpoint, "unrecognized-storage");
    const [key] = Object.keys(sessionStorage);
    sessionStorage.setItem(key, JSON.stringify({ futureVersion: true }));
    const { result } = renderRecovery(endpoint, "unrecognized-storage");
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual({ futureVersion: true });
    expect(result.current.recoveryMemoryOnly).toBe(true);
    expect(result.current.rejectedSupplements).toEqual([entry]);
  });

  it("does not restore discarded drafts after a transient quota error clears", async () => {
    const storage = sessionStorage;
    const { result, unmount } = renderRecovery(endpoint, "quota-recovery");
    const second = { ...entry, id: "second-id", draft: "Second synthetic draft" };
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    const [key] = Object.keys(storage);
    vi.stubGlobal("sessionStorage", {
      getItem: (key: string) => storage.getItem(key),
      setItem() { throw new DOMException("Blocked", "QuotaExceededError"); },
    });
    await act(async () => { await result.current.updateRejectedSupplement(second.id, second); });
    expect(result.current.recoveryMemoryOnly).toBe(true);
    expect(result.current.rejectedSupplements).toEqual([entry, second]);
    expect(JSON.parse(storage.getItem(key)!)).toEqual([entry]);
    vi.stubGlobal("sessionStorage", storage);
    await act(async () => {
      await result.current.updateRejectedSupplement(entry.id);
      await result.current.updateRejectedSupplement(second.id);
    });
    unmount();
    expect(storage.getItem(key)).toBeNull();
    const restored = renderRecovery(endpoint, "quota-recovery");
    await act(async () => { await restored.result.current.updateRejectedSupplement("missing-id"); });
    expect(restored.result.current.rejectedSupplements).toEqual([]);
    expect(restored.result.current.recoveryMemoryOnly).toBe(false);
  });

  it("replays only local changes over freshly read storage and preserves a newer same-ID update", async () => {
    const storage = sessionStorage;
    const { result } = renderRecovery(endpoint, "external-update");
    const second = { ...entry, id: "second-id", draft: "Second synthetic draft" };
    const later = { ...entry, id: "later-id", draft: "Externally added draft" };
    const revised = { ...entry, draft: "Externally revised draft" };
    await act(async () => { await result.current.updateRejectedSupplement(entry.id, entry); });
    const [key] = Object.keys(storage);
    vi.stubGlobal("sessionStorage", {
      getItem: (key: string) => storage.getItem(key),
      setItem() { throw new DOMException("Blocked", "QuotaExceededError"); },
      removeItem() { throw new DOMException("Blocked", "SecurityError"); },
    });
    await act(async () => {
      await result.current.updateRejectedSupplement(second.id, second);
      await result.current.updateRejectedSupplement(entry.id);
    });
    expect(result.current.rejectedSupplements).toEqual([second]);
    storage.setItem(key, JSON.stringify([revised, later]));
    vi.stubGlobal("sessionStorage", storage);
    await act(async () => { await result.current.updateRejectedSupplement(second.id); });
    expect(JSON.parse(storage.getItem(key)!)).toEqual([revised, later]);
    expect(result.current.rejectedSupplements).toEqual([revised, later]);
    expect(result.current.recoveryMemoryOnly).toBe(false);
  });

  it.each([[409, "run-ended"], [401, "auth"], [403, "auth"], [500, "failed"]] as const)(
    "classifies status %s as %s without using response details", (status, failure) => {
      const error = new SupplementHttpError(status);
      expect(error.failure).toBe(failure);
      expect(error.message).toBe(supplementFailureText(failure));
    },
  );
});
