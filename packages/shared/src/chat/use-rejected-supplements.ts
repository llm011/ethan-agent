"use client";

import type { SupplementImagePayload } from "./supplement-images";

import { useCallback, useEffect, useId, useMemo, useState, useSyncExternalStore } from "react";
import { getActiveServerId, loadServerProfiles } from "../lib/server-profiles";
import { normalizeSupplementFailure, type SupplementFailure } from "./supplement-error";

export interface RejectedSupplement {
  id: string;
  draft: string;
  failure: SupplementFailure;
}

export type SubmitSupplement = (content: string, draft: string, submissionId: string, imageSubmission?: { runId: string; capability: string; images: SupplementImagePayload[] }) => Promise<{ ok: boolean; error?: string; uncertain?: boolean }>;

interface MemoryFallback {
  snapshot: string;
  // null means no storage snapshot was readable. An empty array is a known empty key.
  base: RejectedSupplement[] | null;
}

const memoryFallback = new Map<string, MemoryFallback>();
const changeEvent = "ethan:rejected-supplements-changed";
const emptySnapshot = () => "[]";

function readProfileScope(serverUrl: string, instanceId: string) {
  try {
    const activeId = getActiveServerId();
    const profiles = loadServerProfiles();
    if (!profiles.length && !activeId) return { id: "default", trusted: true };
    const matching = profiles.filter(profile => profile.id === activeId);
    if (activeId && matching.length === 1 && matching[0].url === serverUrl) return { id: activeId, trusted: true };
    // Use configuration context in memory only; do not reuse a resolved profile's key.
    return { id: JSON.stringify([instanceId, activeId, profiles.map(({ id, url }) => [id, url])]), trusted: false };
  } catch {
    return { id: instanceId, trusted: false };
  }
}

async function storageKeyFor(serverUrl: string, scope: string): Promise<string | null> {
  try {
    // Do not persist on credential-bearing or ambiguous URLs, including empty
    // userinfo/query/fragment delimiters. Never canonicalize two configurations to one key.
    const parts = /^https?:\/\/([^/]+)(.*)$/i.exec(serverUrl);
    if (!parts || /[\s\\?#\u0000-\u001f\u007f]/.test(serverUrl)) return null;
    const [, authority, path] = parts;
    const url = new URL(serverUrl);
    if (url.username || url.password || authority.toLowerCase() !== url.host || (path || "/") !== url.pathname
      || /%(?![0-9a-f]{2})/i.test(path)) return null;
    const digest = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(scope));
    const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
    return `ethan:rejected-supplements:v2:${hex}`;
  } catch {
    // No Web Crypto (e.g. insecure context), unknown URL or failed digest: memory only.
    return null;
  }
}

function readSnapshot(scope: string, key: string | null): string {
  const cached = memoryFallback.get(scope);
  if (cached !== undefined) return cached.snapshot;
  try { return key ? sessionStorage.getItem(key) ?? "[]" : "[]"; } catch { return "[]"; }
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

// A malformed or unrecognized value is not a known empty key and must not be overwritten.
function readStoredDrafts(key: string): RejectedSupplement[] | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (raw === null) return [];
    const items: unknown = JSON.parse(raw);
    if (!Array.isArray(items) || !items.every(item => item && typeof item.id === "string"
      && typeof item.draft === "string" && item.failure === normalizeSupplementFailure(item.failure)
      && Object.keys(item).length === 3)) return null;
    return new Set(items.map(item => item.id)).size === items.length ? items : null;
  } catch { return null; }
}

function sameDraft(a: RejectedSupplement | undefined, b: RejectedSupplement | undefined): boolean {
  return a?.draft === b?.draft && a?.failure === b?.failure;
}

function reconcileDrafts(base: RejectedSupplement[] | null, local: RejectedSupplement[], stored: RejectedSupplement[]) {
  const original = new Map(base?.map(item => [item.id, item]));
  const updated = new Map(local.map(item => [item.id, item]));
  const merged = new Map(stored.map(item => [item.id, item]));
  for (const id of new Set([...original.keys(), ...updated.keys()])) {
    const before = original.get(id);
    const after = updated.get(id);
    // Replay only changed IDs whose stored value still matches what we initially read.
    if (sameDraft(before, after) || !sameDraft(before, merged.get(id))) continue;
    if (after) merged.set(id, after);
    else merged.delete(id);
  }
  return [...merged.values()];
}

/** Unlike the ordinary localStorage composer draft, failures are private to this tab's session. */
export function useRejectedSupplements(serverUrl: string, sessionId: string | null) {
  const instanceId = useId();
  const { id: profileId, trusted } = readProfileScope(serverUrl, instanceId);
  // The full identity is held only in memory. The versioned persisted key contains
  // only its digest, so no legacy raw-address storage is read or migrated.
  const scope = sessionId ? JSON.stringify([trusted, profileId, serverUrl, sessionId]) : null;
  const resolveKey = useMemo(() => {
    let promise: Promise<string | null> | undefined;
    return () => promise ??= scope && trusted
      ? storageKeyFor(serverUrl, scope)
      : Promise.resolve(null);
  }, [scope, trusted, serverUrl]);
  const [resolved, setResolved] = useState<{ scope: string | null; key: string | null }>();
  useEffect(() => {
    let cancelled = false;
    void resolveKey().then(key => { if (!cancelled) setResolved({ scope, key }); });
    return () => { cancelled = true; };
  }, [scope, resolveKey]);
  const key = resolved?.scope === scope ? resolved?.key ?? null : null;

  const subscribe = useCallback((notify: () => void) => {
    window.addEventListener(changeEvent, notify);
    window.addEventListener("pageshow", notify);
    return () => {
      window.removeEventListener(changeEvent, notify);
      window.removeEventListener("pageshow", notify);
    };
  }, []);
  const getSnapshot = useCallback(() => scope ? readSnapshot(scope, key) : "[]", [scope, key]);
  const snapshot = useSyncExternalStore(subscribe, getSnapshot, emptySnapshot);
  const rejectedSupplements = useMemo(() => parseDrafts(snapshot), [snapshot]);
  const getMemoryOnly = useCallback(() => Boolean(scope && memoryFallback.has(scope)), [scope]);
  const memoryOnly = useSyncExternalStore(subscribe, getMemoryOnly, () => false);

  const update = useCallback(async (id: string, rejected?: RejectedSupplement) => {
    if (!scope) return;
    const storageKey = await resolveKey();
    const fallback = memoryFallback.get(scope);
    const stored = storageKey ? readStoredDrafts(storageKey) : null;
    const base = fallback ? fallback.base : stored;
    const items = fallback ? parseDrafts(fallback.snapshot) : [...(stored ?? [])];
    const index = items.findIndex(item => item.id === id);
    if (rejected) {
      const entry = { id, draft: rejected.draft, failure: normalizeSupplementFailure(rejected.failure) };
      if (index === -1) items.push(entry);
      else items[index] = entry;
    } else if (index !== -1) items.splice(index, 1);
    else if (!fallback) return;
    // A fresh read and the write are synchronous: merge by ID, not by replacing the old snapshot.
    const merged = stored === null ? items : reconcileDrafts(base, items, stored);
    const snapshot = JSON.stringify(merged);
    let persisted = false;
    if (storageKey && stored !== null) {
      try {
        if (snapshot !== JSON.stringify(stored)) {
          if (merged.length) sessionStorage.setItem(storageKey, snapshot);
          else sessionStorage.removeItem(storageKey);
        }
        memoryFallback.delete(scope);
        persisted = true;
      } catch { /* Retain the merged result and its basis for the next operation. */ }
    }
    if (!persisted) memoryFallback.set(scope, { snapshot, base: stored ?? base });
    window.dispatchEvent(new Event(changeEvent));
  }, [scope, resolveKey]);

  return { rejectedSupplements, recoveryMemoryOnly: memoryOnly, updateRejectedSupplement: update };
}
