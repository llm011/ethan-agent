import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SupplementHttpError, supplementFailureText, type SupplementFailure } from "@ethan/shared/chat/supplement-error";
import { rejectedSupplementStorageKey, useRejectedSupplements } from "@ethan/shared/chat/use-rejected-supplements";

const endpoint = "https://fixture.invalid/installation";
const rawEndpoint = "https://fixture-user:fixture-password@fixture.invalid/installation/?token=fixture-query#fixture-fragment";
const originalDraft = "  Synthetic draft\n  ";
const entry = { id: "synthetic-id", draft: originalDraft, failure: "run-ended" as const };

function renderRecovery(url = rawEndpoint, session = "synthetic") {
  return renderHook(() => useRejectedSupplements(url, session));
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.removeItem("ethan_active_server_id");
  sessionStorage.clear();
});

describe("Rejected supplement storage privacy", () => {
  it("strips URL credentials while separating profile, endpoint path, and conversation", () => {
    const key = rejectedSupplementStorageKey(rawEndpoint, "synthetic");
    expect(key).toBe(rejectedSupplementStorageKey(endpoint, "synthetic"));
    expect(key).not.toContain("fixture-user");
    expect(key).not.toContain("fixture-password");
    expect(key).not.toContain("fixture-query");
    expect(key).not.toContain("fixture-fragment");
    expect(key).not.toBe(rejectedSupplementStorageKey("https://fixture.invalid/other-installation", "synthetic"));
    expect(key).not.toBe(rejectedSupplementStorageKey("https://other-fixture.invalid/installation", "synthetic"));
    expect(key).not.toBe(rejectedSupplementStorageKey(endpoint, "other-session"));
    localStorage.setItem("ethan_active_server_id", "other-profile");
    expect(key).not.toBe(rejectedSupplementStorageKey(endpoint, "synthetic"));
  });

  it("persists the exact draft and only whitelisted error categories and fields", () => {
    const { result } = renderRecovery();
    const raw = { ...entry, failure: "test-response-credential" as SupplementFailure, error: "test-error-credential" };
    act(() => { result.current.updateRejectedSupplement(entry.id, raw); });
    const key = rejectedSupplementStorageKey(endpoint, "synthetic");
    const stored = sessionStorage.getItem(key)!;
    expect(JSON.parse(stored)).toEqual([{ ...entry, failure: "failed" }]);
    expect(stored).not.toContain("credential");
    expect(result.current.recoveryMemoryOnly).toBe(false);
  });

  it("does not write unrecognized endpoint addresses to session storage", () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const { result } = renderRecovery("invalid address containing test-address-credential", "invalid-fixture");
    act(() => { result.current.updateRejectedSupplement(entry.id, entry); });
    expect(setItem).not.toHaveBeenCalled();
    expect(result.current.recoveryMemoryOnly).toBe(true);
    expect(result.current.rejectedSupplements).toEqual([entry]);
    act(() => { result.current.updateRejectedSupplement(entry.id); });
  });

  it("marks blocked reads and writes as memory only without losing the raw draft", () => {
    const { result } = renderRecovery(endpoint, "restricted-fixture");
    vi.stubGlobal("sessionStorage", {
      getItem() { throw new DOMException("Blocked", "SecurityError"); },
      setItem() { throw new DOMException("Blocked", "QuotaExceededError"); },
    });
    act(() => { result.current.updateRejectedSupplement(entry.id, entry); });
    expect(result.current.recoveryMemoryOnly).toBe(true);
    expect(result.current.rejectedSupplements).toEqual([entry]);
    vi.unstubAllGlobals();
    expect(sessionStorage.getItem(rejectedSupplementStorageKey(endpoint, "restricted-fixture"))).toBeNull();
    act(() => { result.current.updateRejectedSupplement(entry.id); });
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
