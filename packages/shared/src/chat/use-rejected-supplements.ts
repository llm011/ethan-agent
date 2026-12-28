"use client";

import { useCallback, useEffect, useId, useMemo, useState, useSyncExternalStore } from "react";
import { getActiveServerId, loadServerProfiles } from "../lib/server-profiles";
import { normalizeSupplementFailure, type SupplementFailure } from "./supplement-error";

export interface RejectedSupplement {
  id: string;
  draft: string;
  failure: SupplementFailure;
}

export type SubmitSupplement = (content: string, draft: string, submissionId: string) => Promise<{ ok: boolean; error?: string }>;

const memoryFallback = new Map<string, string>();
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
  if (cached !== undefined) return cached;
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
    let previous = memoryFallback.get(scope);
    let canWrite = Boolean(storageKey && previous === undefined);
    if (storageKey && canWrite) {
      try { previous = sessionStorage.getItem(storageKey) ?? "[]"; }
      catch { canWrite = false; } // Do not overwrite drafts we could not read.
    }
    const items = parseDrafts(previous ?? "[]");
    const index = items.findIndex(item => item.id === id);
    if (rejected) {
      const entry = { id, draft: rejected.draft, failure: normalizeSupplementFailure(rejected.failure) };
      if (index === -1) items.push(entry);
      else items[index] = entry;
    } else if (index !== -1) items.splice(index, 1);
    else return;
    const next = JSON.stringify(items);
    if (storageKey && canWrite) {
      try {
        if (items.length) sessionStorage.setItem(storageKey, next);
        else sessionStorage.removeItem(storageKey);
      } catch { canWrite = false; }
    }
    if (!canWrite) memoryFallback.set(scope, next);
    window.dispatchEvent(new Event(changeEvent));
  }, [scope, resolveKey]);

  return { rejectedSupplements, recoveryMemoryOnly: memoryOnly, updateRejectedSupplement: update };
}
