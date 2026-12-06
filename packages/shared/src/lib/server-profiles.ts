export interface ServerProfile {
  id: string;
  name: string;
  url: string;
  token: string;
}

const STORAGE_KEY_PROFILES = "ethan_server_profiles";
const STORAGE_KEY_ACTIVE_ID = "ethan_active_server_id";
const STORAGE_KEY_API_URL = "ethan_api_url";
const STORAGE_KEY_TOKEN = "ethan_token";

export function normalizeServerUrl(raw: string | null | undefined): string {
  if (!raw) return "";
  let url = raw.trim().replace(/\/+$/, "");
  if (url.endsWith("/api")) url = url.slice(0, -4);
  return url;
}

function getStorage(): Storage | null {
  if (typeof window === "undefined") return null;
  return (globalThis as { localStorage?: Storage }).localStorage ?? null;
}

export function deriveServerName(url: string): string {
  try {
    const parsed = new URL(url);
    return parsed.host || url;
  } catch {
    return url || "默认服务";
  }
}

export function loadServerProfiles(fallbackUrl = "", fallbackToken = ""): ServerProfile[] {
  const storage = getStorage();
  if (!storage) return [];

  try {
    const raw = storage.getItem(STORAGE_KEY_PROFILES);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) {
        return parsed.filter(
          (p): p is ServerProfile =>
            Boolean(p && typeof p.id === "string" && typeof p.url === "string"),
        );
      }
    }
  } catch {
    // ignore malformed storage
  }

  const normUrl = normalizeServerUrl(fallbackUrl);
  if (!normUrl) return [];

  const initial: ServerProfile = {
    id: "default",
    name: deriveServerName(normUrl),
    url: normUrl,
    token: fallbackToken || storage.getItem(STORAGE_KEY_TOKEN) || "",
  };
  storage.setItem(STORAGE_KEY_PROFILES, JSON.stringify([initial]));
  storage.setItem(STORAGE_KEY_ACTIVE_ID, initial.id);
  return [initial];
}

export function getActiveServerId(): string {
  const storage = getStorage();
  return storage?.getItem(STORAGE_KEY_ACTIVE_ID) || "";
}

export function getActiveServerProfile(
  fallbackUrl = "",
  fallbackToken = "",
): ServerProfile | null {
  const profiles = loadServerProfiles(fallbackUrl, fallbackToken);
  if (profiles.length === 0) return null;
  const activeId = getActiveServerId();
  return profiles.find((p) => p.id === activeId) ?? profiles[0];
}

export function saveServerProfile(profile: ServerProfile): ServerProfile[] {
  const storage = getStorage();
  const normalized: ServerProfile = {
    ...profile,
    name: profile.name.trim() || deriveServerName(profile.url),
    url: normalizeServerUrl(profile.url),
  };
  const profiles = loadServerProfiles(normalized.url, normalized.token);
  const idx = profiles.findIndex((p) => p.id === normalized.id);
  const next =
    idx >= 0
      ? profiles.map((p, i) => (i === idx ? normalized : p))
      : [...profiles, normalized];
  storage?.setItem(STORAGE_KEY_PROFILES, JSON.stringify(next));
  return next;
}

export function removeServerProfile(id: string): ServerProfile[] {
  const storage = getStorage();
  const profiles = loadServerProfiles();
  const next = profiles.filter((p) => p.id !== id);
  storage?.setItem(STORAGE_KEY_PROFILES, JSON.stringify(next));
  return next;
}

export function clearServerScopedCaches(): void {
  const storage = getStorage();
  if (!storage) return;
  const keysToRemove: string[] = [];
  for (let i = 0; i < storage.length; i++) {
    const key = storage.key(i);
    if (!key) continue;
    if (key.startsWith("ethan_cache:") || key.startsWith("ethan_session:")) {
      keysToRemove.push(key);
    }
  }
  for (const key of keysToRemove) {
    storage.removeItem(key);
  }
}

export function switchServerProfile(profile: ServerProfile): void {
  const storage = getStorage();
  if (!storage) return;
  const normUrl = normalizeServerUrl(profile.url);
  storage.setItem(STORAGE_KEY_ACTIVE_ID, profile.id);
  storage.setItem(STORAGE_KEY_API_URL, normUrl);
  storage.setItem(STORAGE_KEY_TOKEN, profile.token || "");
  if (typeof document !== "undefined") {
    if (profile.token) {
      document.cookie = `ethan_token=${encodeURIComponent(profile.token)}; max-age=2592000; path=/`;
    } else {
      document.cookie = "ethan_token=; max-age=0; path=/";
    }
  }
  clearServerScopedCaches();
}

export async function verifyServerConnection(
  url: string,
  token: string,
  timeoutMs = 8000,
): Promise<{ ok: boolean; error?: string }> {
  const normUrl = normalizeServerUrl(url);
  if (!normUrl) return { ok: false, error: "请输入有效的 Server 地址" };

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${normUrl}/api/auth`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
      signal: ctrl.signal,
    });
    if (res.ok) return { ok: true };
    if (res.status === 401 || res.status === 403) {
      return { ok: false, error: "Token 验证失败，请检查 Access Token" };
    }
    return { ok: false, error: `连接失败（HTTP ${res.status}）` };
  } catch {
    return { ok: false, error: "无法连接到目标 Server，请检查地址或网络" };
  } finally {
    clearTimeout(timer);
  }
}
