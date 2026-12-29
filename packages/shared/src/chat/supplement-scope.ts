import { getActiveServerId, normalizeServerUrl } from "../lib/server-profiles";

interface Scope {
  sessionId: string;
  api: string;
  configuredApi: string;
  profile: string;
  storedToken: string | null;
  profileApi: string;
  profileToken: string | null;
  authorization: string;
}

const bindings = new WeakMap<AbortSignal, Scope>();
const invalid = new WeakSet<AbortSignal>();

export function invalidateSupplementStream(signal?: AbortSignal) {
  if (signal) invalid.add(signal);
}

export function activeSupplementIdentity(api: string, requestHeaders: HeadersInit, configuredApi = api) {
  let profile = "";
  let storedToken: string | null = null;
  let profileApi = "";
  let profileToken: string | null = null;
  try {
    if (typeof window !== "undefined") {
      profile = getActiveServerId();
      storedToken = localStorage.getItem("ethan_token");
      const profiles = JSON.parse(localStorage.getItem("ethan_server_profiles") ?? "[]");
      if (!Array.isArray(profiles)) throw new Error("Invalid profiles");
      const selected = profiles.find(entry => entry?.id === profile);
      if (selected) {
        const url = normalizeServerUrl(selected.url);
        profileApi = url ? `${url}/api` : "";
        profileToken = typeof selected.token === "string" ? selected.token : null;
      }
    }
  } catch { return { api, configuredApi, profile, storedToken, profileApi, profileToken, authorization: "" }; }
  return {
    api, configuredApi, profile, storedToken, profileApi, profileToken,
    authorization: new Headers(requestHeaders).get("Authorization") ?? "",
  };
}

type Identity = ReturnType<typeof activeSupplementIdentity>;

export function bindSupplementStream(signal: AbortSignal, sessionId: string, identity: Identity) {
  if (!identity.authorization) return undefined;
  if (!bindings.has(signal)) bindings.set(signal, { sessionId, ...identity });
  return getSupplementScope(signal, sessionId, identity);
}

export function hasSupplementBinding(signal?: AbortSignal) {
  return !!signal && bindings.has(signal);
}

export function getSupplementScope(signal: AbortSignal | undefined, sessionId: string, identity: Identity) {
  const scope = signal && !signal.aborted && !invalid.has(signal) ? bindings.get(signal) : undefined;
  if (!scope || scope.sessionId !== sessionId || scope.api !== identity.api || scope.configuredApi !== identity.configuredApi || scope.profile !== identity.profile ||
      scope.profileApi !== identity.profileApi || scope.profileToken !== identity.profileToken ||
      scope.storedToken !== identity.storedToken || scope.authorization !== identity.authorization || !scope.authorization) {
    if (signal && bindings.has(signal)) invalid.add(signal);
    return undefined;
  }
  return scope;
}

// Interaction IDs belong to the stream that delivered them, not a later
// stream for the same conversation. No credential is stored with these IDs.
const interactions = new WeakMap<AbortSignal, Set<string>>();
export function recordSupplementInteraction(signal: AbortSignal | undefined, id: string | undefined) {
  if (!signal || !id || !bindings.has(signal)) return;
  const known = interactions.get(signal) ?? new Set<string>();
  known.add(id);
  interactions.set(signal, known);
}

export function isStreamInteraction(signal: AbortSignal | undefined, id: string) {
  return !signal || !bindings.has(signal) || !!interactions.get(signal)?.has(id);
}
