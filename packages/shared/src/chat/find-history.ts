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
  // Match newly persisted optimistic users by occurrence, without conflating repeat queries.
  const key = (m: M) => `${m.role}\u0000${(m as M & { content?: string }).content ?? ""}`;
  const unclaimed = new Map<string, number>();
  const currentIds = new Set(current.map(m => m.id));
  for (const m of full) {
    if (m.role === "user" && !currentIds.has(m.id)) unclaimed.set(key(m), (unclaimed.get(key(m)) ?? 0) + 1);
  }
  const local = current.filter(m => {
    if (isPersistedId(m.id)) return false;
    if (m.id == null && m.role === "user" && (unclaimed.get(key(m)) ?? 0) > 0) {
      unclaimed.set(key(m), unclaimed.get(key(m))! - 1);
      return false;
    }
    return true;
  });
  return [...persisted, ...local];
}
