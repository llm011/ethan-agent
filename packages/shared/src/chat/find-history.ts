import { isPersistedId, type IdentifiedMessage } from "./history";

/** Preserve only earlier history when a stream replaces its base/placeholder. */
export function keepFindPrefix<M extends IdentifiedMessage>(next: M[], previous: M[]): M[] {
  const oldest = next.find(m => isPersistedId(m.id))?.id;
  if (!isPersistedId(oldest)) return next;
  return [...previous.filter(m => isPersistedId(m.id) && m.id < oldest), ...next];
}

/** Fill missing persisted history; current/live versions win over a DB snapshot. */
export function mergeFindHistory<M extends IdentifiedMessage>(current: M[], full: M[]): M[] {
  if (!current.length) return full;
  const byId = new Map<number, M>();
  for (const m of full) if (isPersistedId(m.id)) byId.set(m.id, m);
  for (const m of current) if (isPersistedId(m.id)) byId.set(m.id, m);
  const persisted = [...byId.entries()].sort((a, b) => a[0] - b[0]).map(([, m]) => m);
  // Only server users newer than the last loaded persisted message can claim a
  // local optimistic tail. Missing prefix/history with the same text is not evidence
  // of persistence. Without an anchor, preserve locals rather than guess by content.
  const key = (m: M) => `${m.role}\u0000${(m as M & { content?: string }).content ?? ""}`;
  const unclaimed = new Map<string, number>();
  const currentIds = new Set(current.map(m => m.id));
  const anchor = current.reduce<number | null>((latest, m) =>
    isPersistedId(m.id) ? Math.max(latest ?? m.id, m.id) : latest, null);
  for (const m of full) {
    if (anchor !== null && isPersistedId(m.id) && m.id > anchor &&
        m.role === "user" && !currentIds.has(m.id)) {
      unclaimed.set(key(m), (unclaimed.get(key(m)) ?? 0) + 1);
    }
  }
  let anchorIndex = -1;
  current.forEach((m, index) => { if (isPersistedId(m.id)) anchorIndex = index; });
  const local = current.filter((m, index) => {
    if (isPersistedId(m.id)) return false;
    if (index > anchorIndex && m.id == null && m.role === "user" && (unclaimed.get(key(m)) ?? 0) > 0) {
      unclaimed.set(key(m), unclaimed.get(key(m))! - 1);
      return false;
    }
    return true;
  });
  return [...persisted, ...local];
}
