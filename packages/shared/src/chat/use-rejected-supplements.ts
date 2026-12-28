"use client";

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { getActiveServerId } from "../lib/server-profiles";
import { normalizeSupplementFailure, type SupplementFailure } from "./supplement-error";

export interface RejectedSupplement {
  id: string;
  draft: string;
  failure: SupplementFailure;
}

export type SubmitSupplement = (content: string, draft: string, submissionId: string) => Promise<{ ok: boolean; error?: string }>;

const memoryFallback = new Map<string, string>();
const memoryPrefix = "memory:";
const changeEvent = "ethan:rejected-supplements-changed";
const emptySnapshot = () => "[]";

export function rejectedSupplementStorageKey(serverUrl: string, sessionId: string): string {
  const profile = getActiveServerId() || "default";
  try {
    const url = serverUrl ? new URL(serverUrl) : new URL(window.location.origin);
    if (url.protocol === "http:" || url.protocol === "https:") {
      return `ethan:rejected-supplements:${JSON.stringify([profile, url.origin + url.pathname.replace(/\/+$/, ""), sessionId])}`;
    }
  } catch { /* Unrecognized address: do not use it as a persistent key. */ }
  // Isolate even unknown endpoints in this document, without writing their raw addresses to storage.
  return memoryPrefix + JSON.stringify([profile, serverUrl, sessionId]);
}

function readSnapshot(key: string): string {
  const cached = memoryFallback.get(key);
  if (cached !== undefined) return cached;
  if (key.startsWith(memoryPrefix)) return "[]";
  try { return sessionStorage.getItem(key) ?? "[]"; } catch { return "[]"; }
}

function parseDrafts(snapshot: string): RejectedSupplement[] {
  try {
    const data: unknown = JSON.parse(snapshot);
    if (Array.isArray(data)) return data.flatMap(item => item && typeof item.id === "string"
      && typeof item.draft === "string"
      ? [{ id: item.id, draft: item.draft, failure: normalizeSupplementFailure(item.failure) }]
      : []);
  } catch { /* ignore malformed tab state */ }
  return [];
}

/** Unlike the ordinary localStorage composer draft, failures are private to this tab's session. */
export function useRejectedSupplements(serverUrl: string, sessionId: string | null) {
  const key = sessionId && typeof window !== "undefined" ? rejectedSupplementStorageKey(serverUrl, sessionId) : null;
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
  const getMemoryOnly = useCallback(() => Boolean(key && memoryFallback.has(key)), [key]);
  const memoryOnly = useSyncExternalStore(subscribe, getMemoryOnly, () => false);

  const update = useCallback((id: string, rejected?: RejectedSupplement) => {
    if (!key) return;
    const items = parseDrafts(readSnapshot(key));
    const index = items.findIndex(item => item.id === id);
    if (rejected) {
      const entry = { id, draft: rejected.draft, failure: normalizeSupplementFailure(rejected.failure) };
      if (index === -1) items.push(entry);
      else items[index] = entry;
    } else if (index !== -1) items.splice(index, 1);
    else return;
    const next = items.length ? JSON.stringify(items) : "[]";
    if (key.startsWith(memoryPrefix)) {
      if (items.length) memoryFallback.set(key, next);
      else memoryFallback.delete(key);
    } else {
      try {
        if (items.length) sessionStorage.setItem(key, next);
        else sessionStorage.removeItem(key);
        memoryFallback.delete(key);
      } catch {
        // Restricted storage/quota: keep the draft for this document without writing to disk elsewhere.
        memoryFallback.set(key, next);
      }
    }
    window.dispatchEvent(new Event(changeEvent));
  }, [key]);

  return { rejectedSupplements, recoveryMemoryOnly: memoryOnly, updateRejectedSupplement: update };
}
