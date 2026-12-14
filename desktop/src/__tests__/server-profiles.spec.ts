import { beforeEach, describe, expect, it } from "vitest";
import {
  loadServerProfiles,
  getActiveServerProfile,
  saveServerProfile,
  removeServerProfile,
  switchServerProfile,
  normalizeServerUrl,
} from "@ethan/shared/lib/server-profiles";

describe("server-profiles", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("首次加载时从 fallbackUrl 与 fallbackToken 自动初始化默认 Server", () => {
    const list = loadServerProfiles("http://127.0.0.1:8900/", "tok-1");
    expect(list).toHaveLength(1);
    expect(list[0].url).toBe("http://127.0.0.1:8900");
    expect(list[0].token).toBe("tok-1");

    const active = getActiveServerProfile("http://127.0.0.1:8900", "tok-1");
    expect(active?.id).toBe(list[0].id);
  });

  it("normalizeServerUrl 会去掉末尾斜杠和 /api", () => {
    expect(normalizeServerUrl("http://10.0.0.2:8900/api/")).toBe("http://10.0.0.2:8900");
    expect(normalizeServerUrl("https://ethan.example.com/")).toBe("https://ethan.example.com");
  });

  it("切换 Server 时更新 url、token 并清理缓存", () => {
    localStorage.setItem("ethan_cache:models", "stale");
    localStorage.setItem("ethan_session:abc", "stale");
    localStorage.setItem("ethan-theme", "qingwa");

    const p2 = {
      id: "srv_2",
      name: "Remote",
      url: "https://remote.example.com",
      token: "tok-2",
    };
    saveServerProfile(p2);
    switchServerProfile(p2);

    expect(localStorage.getItem("ethan_active_server_id")).toBe("srv_2");
    expect(localStorage.getItem("ethan_api_url")).toBe("https://remote.example.com");
    expect(localStorage.getItem("ethan_token")).toBe("tok-2");
    expect(localStorage.getItem("ethan_cache:models")).toBeNull();
    expect(localStorage.getItem("ethan_session:abc")).toBeNull();
    // 主题等非 Server 级配置应保留
    expect(localStorage.getItem("ethan-theme")).toBe("qingwa");
  });

  it("saveServerProfile 按 id 更新已有连接（编辑），不新增条目", () => {
    loadServerProfiles("http://127.0.0.1:8900", "tok-1");
    const updated = saveServerProfile({
      id: "default",
      name: "本机改个名",
      url: "http://127.0.0.1:8901/api/",
      token: "tok-new",
    });
    expect(updated).toHaveLength(1);
    expect(updated[0].id).toBe("default");
    expect(updated[0].name).toBe("本机改个名");
    // 归一化：去末尾斜杠与 /api
    expect(updated[0].url).toBe("http://127.0.0.1:8901");
    expect(updated[0].token).toBe("tok-new");

    const raw = JSON.parse(localStorage.getItem("ethan_server_profiles") || "[]");
    expect(raw).toHaveLength(1);
  });

  it("removeServerProfile 可移除指定连接", () => {
    loadServerProfiles("http://127.0.0.1:8900", "tok-1");
    saveServerProfile({ id: "srv_2", name: "S2", url: "http://127.0.0.1:8901", token: "tok-2" });
    const next = removeServerProfile("srv_2");
    expect(next).toHaveLength(1);
    expect(next[0].id).toBe("default");
  });
});
