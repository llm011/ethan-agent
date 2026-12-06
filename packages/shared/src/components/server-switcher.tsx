import * as React from "react";
import { useState, useEffect } from "react";
import { Server, Check, Plus, Trash2, Loader2 } from "lucide-react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from "../ui/dropdown-menu";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "../ui/dialog";
import {
  ServerProfile,
  loadServerProfiles,
  getActiveServerProfile,
  saveServerProfile,
  removeServerProfile,
  switchServerProfile,
  verifyServerConnection,
  normalizeServerUrl,
  deriveServerName,
} from "../lib/server-profiles";

interface ServerSwitcherProps {
  fallbackUrl: string;
  fallbackToken: string;
  status?: "ok" | "down" | "checking";
  onSwitched: () => void | Promise<void>;
}

const DOT_CLASS: Record<"ok" | "down" | "checking", string> = {
  ok: "bg-emerald-500",
  down: "bg-red-500",
  checking: "bg-amber-500 animate-pulse",
};

export function ServerSwitcher({
  fallbackUrl,
  fallbackToken,
  status = "checking",
  onSwitched,
}: ServerSwitcherProps) {
  const [profiles, setProfiles] = useState<ServerProfile[]>([]);
  const [activeId, setActiveId] = useState<string>("");
  const [addOpen, setAddOpen] = useState(false);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [connecting, setConnecting] = useState(false);

  const refresh = () => {
    const list = loadServerProfiles(fallbackUrl, fallbackToken);
    const active = getActiveServerProfile(fallbackUrl, fallbackToken);
    setProfiles(list);
    setActiveId(active?.id || "");
  };

  useEffect(() => {
    refresh();
  }, [fallbackUrl, fallbackToken]);

  const activeProfile = profiles.find((p) => p.id === activeId) ?? profiles[0];

  const handleSelect = async (profile: ServerProfile) => {
    if (profile.id === activeProfile?.id) return;
    switchServerProfile(profile);
    await onSwitched();
  };

  const handleRemove = (e: React.MouseEvent, id: string) => {
    e.stopPropagation();
    const next = removeServerProfile(id);
    setProfiles(next);
  };

  const handleAddSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const normUrl = normalizeServerUrl(url);
    if (!normUrl) {
      setError("请输入 Server 地址");
      return;
    }
    setError("");
    setConnecting(true);
    try {
      const result = await verifyServerConnection(normUrl, token);
      if (!result.ok) {
        setError(result.error || "连接失败");
        return;
      }
      const profile: ServerProfile = {
        id: `srv_${Date.now().toString(36)}`,
        name: name.trim() || deriveServerName(normUrl),
        url: normUrl,
        token,
      };
      saveServerProfile(profile);
      switchServerProfile(profile);
      setAddOpen(false);
      setName("");
      setUrl("");
      setToken("");
      await onSwitched();
    } finally {
      setConnecting(false);
    }
  };

  return (
    <>
      <DropdownMenu onOpenChange={(open) => { if (open) refresh(); }}>
        <DropdownMenuTrigger
          render={
            <Button
              variant="ghost"
              size="icon"
              className="relative h-8 w-8 text-muted-foreground hover:text-foreground"
              title={
                activeProfile
                  ? `Server: ${activeProfile.name} (${activeProfile.url})`
                  : "切换 Server"
              }
              aria-label="切换 Server"
            />
          }
        >
          <Server className="h-4 w-4" />
          <span
            className={`absolute right-1 top-1 h-2 w-2 rounded-full ring-2 ring-background ${DOT_CLASS[status]}`}
          />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" side="top" sideOffset={8} className="w-64">
          <DropdownMenuGroup>
            <DropdownMenuLabel>可用 Server</DropdownMenuLabel>
            {profiles.map((p) => {
              const isCurrent = p.id === activeProfile?.id;
              return (
                <DropdownMenuItem
                  key={p.id}
                  onClick={() => handleSelect(p)}
                  className="flex items-center gap-2 py-1.5"
                >
                  <span className="flex h-4 w-4 shrink-0 items-center justify-center">
                    {isCurrent && <Check className="h-3.5 w-3.5 text-primary" />}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-xs font-medium">{p.name}</div>
                    <div className="truncate font-mono text-[10px] text-muted-foreground">
                      {p.url}
                    </div>
                  </div>
                  {!isCurrent && profiles.length > 1 && (
                    <button
                      type="button"
                      className="rounded p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                      title="删除此连接"
                      onClick={(e) => handleRemove(e, p.id)}
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  )}
                </DropdownMenuItem>
              );
            })}
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            onClick={() => {
              setError("");
              setAddOpen(true);
            }}
            className="flex items-center gap-2 text-xs"
          >
            <Plus className="h-3.5 w-3.5" />
            新建连接...
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      <Dialog open={addOpen} onOpenChange={setAddOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>新建 Server 连接</DialogTitle>
            <DialogDescription>
              验证通过后将保存并切换到新 Server，页面会自动刷新/重启。
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleAddSubmit} className="space-y-3">
            <div className="grid gap-1.5">
              <label className="text-xs font-medium text-muted-foreground">
                名称（可选）
              </label>
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：公司服务器、本机测试"
              />
            </div>
            <div className="grid gap-1.5">
              <label className="text-xs font-medium text-muted-foreground">
                Server 地址
              </label>
              <Input
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="http://127.0.0.1:8900"
                className="font-mono text-xs"
                autoFocus
              />
            </div>
            <div className="grid gap-1.5">
              <label className="text-xs font-medium text-muted-foreground">
                Access Token
              </label>
              <Input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="填写认证 Token"
              />
            </div>
            {error && <p className="text-xs text-destructive">{error}</p>}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setAddOpen(false)}
                disabled={connecting}
              >
                取消
              </Button>
              <Button type="submit" disabled={connecting || !url.trim()}>
                {connecting && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                {connecting ? "验证中..." : "连接并切换"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
