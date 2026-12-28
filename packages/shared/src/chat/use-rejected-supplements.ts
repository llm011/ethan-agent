"use client";

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { getActiveServerId } from "../lib/server-profiles";

export interface RejectedSupplement {
  id: string;
  draft: string;
  error: string;
}

export type SubmitSupplement = (content: string, draft: string, submissionId: string) => Promise<{ ok: boolean; error?: string }>;

const memoryFallback = new Map<string, string>();
const changeEvent = "ethan:rejected-supplements-changed";
const emptySnapshot = () => "[]";

function readSnapshot(key: string): string {
  const cached = memoryFallback.get(key);
  if (cached !== undefined) return cached;
  try { return sessionStorage.getItem(key) ?? "[]"; } catch { return "[]"; }
}

function parseDrafts(snapshot: string): RejectedSupplement[] {
  try {
    const data: unknown = JSON.parse(snapshot);
    if (Array.isArray(data)) return data.filter(item => item && typeof item.id === "string"
      && typeof item.draft === "string" && typeof item.error === "string");
  } catch { /* ignore malformed tab state */ }
  return [];
}

/** Unlike the ordinary localStorage composer draft, failures are private to this tab's session. */
export function useRejectedSupplements(serverUrl: string, sessionId: string | null) {
  const key = sessionId ? `ethan:rejected-supplements:${JSON.stringify([getActiveServerId() || "default", serverUrl, sessionId])}` : null;
  const subscribe = useCallback((notify: () => void) => {
    if (!key) return () => {};
    window.addEventListener(changeEvent, notify);
    window.addEventListener("pageshow", notify);
    return () => {
      window.removeEventListener(changeEvent, notify);
      window.removeEventListener("pageshow", notify);
    };
  }, [key]);
  const getSnapshot = useCallback(() => key ? readSnapshot(key) : "[]", [key]);
  const snapshot = useSyncExternalStore(subscribe, getSnapshot, emptySnapshot);
  const rejectedSupplements = useMemo(() => parseDrafts(snapshot), [snapshot]);

  const update = useCallback((id: string, rejected?: RejectedSupplement) => {
    if (!key) return;
    const items = parseDrafts(readSnapshot(key));
    const index = items.findIndex(item => item.id === id);
    if (rejected && index === -1) items.push(rejected);
    else if (rejected) items[index] = rejected;
    else if (index !== -1) items.splice(index, 1);
    else return;
    const next = items.length ? JSON.stringify(items) : "[]";
    try {
      if (items.length) sessionStorage.setItem(key, next);
      else sessionStorage.removeItem(key);
      memoryFallback.delete(key);
    } catch {
      // Restricted storage/quota: keep the draft for this document without writing to disk elsewhere.
      memoryFallback.set(key, next);
    }
    window.dispatchEvent(new Event(changeEvent));
  }, [key]);

  return { rejectedSupplements, updateRejectedSupplement: update };
}
