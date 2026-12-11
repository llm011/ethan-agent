"use client";

import { useEffect, useState } from "react";
import { Button } from "@ethan/shared/ui/button";
import { Input } from "@ethan/shared/ui/input";
import {
  createAPIKey,
  deleteAPIKey,
  fetchAPIKeys,
  type APIKeyInfo,
  type APIKeyCreated,
} from "@/lib/api";

/**
 * API Keys 设置 tab：创建（只展示一次完整 key）、列表、删除。
 * 自包含 state/数据加载，从 settings-view.tsx 抽出以缩小主文件。
 */
export function ApiKeysTab() {
  const [apiKeys, setApiKeys] = useState<APIKeyInfo[]>([]);
  const [apiKeyNewName, setApiKeyNewName] = useState("");
  const [apiKeyCreating, setApiKeyCreating] = useState(false);
  const [apiKeyJustCreated, setApiKeyJustCreated] = useState<APIKeyCreated | null>(null);

  useEffect(() => {
    fetchAPIKeys().then(setApiKeys).catch(() => {});
  }, []);

  return (
    <div className="space-y-6">
      <div>
        <h3 className="text-sm font-semibold mb-1">API Keys</h3>
        <p className="text-xs text-muted-foreground mb-4">
          用于 <code className="bg-muted px-1 rounded">/v1/chat/completions</code> 接口。
          Key 以 <code className="bg-muted px-1 rounded">sk-ethan-</code> 开头，创建后只显示一次。
        </p>

        {/* Create new key */}
        <div className="flex gap-2 mb-6">
          <Input
            placeholder="Key 名称（如 my-app）"
            value={apiKeyNewName}
            onChange={e => setApiKeyNewName(e.target.value)}
            className="max-w-xs"
          />
          <Button
            size="sm"
            disabled={apiKeyCreating || !apiKeyNewName.trim()}
            onClick={async () => {
              setApiKeyCreating(true);
              try {
                const created = await createAPIKey(apiKeyNewName.trim());
                setApiKeyJustCreated(created);
                setApiKeyNewName("");
                fetchAPIKeys().then(setApiKeys).catch(() => {});
              } catch {
                // ignore
              } finally {
                setApiKeyCreating(false);
              }
            }}
          >
            {apiKeyCreating ? "创建中..." : "创建"}
          </Button>
        </div>

        {/* Show full key once after creation */}
        {apiKeyJustCreated && (
          <div className="mb-4 p-3 rounded-md bg-green-500/10 border border-green-500/30 text-sm">
            <p className="font-medium text-green-600 mb-1">Key 已创建，请立即复制，之后无法再查看完整 Key：</p>
            <code className="font-mono text-xs break-all select-all">{apiKeyJustCreated.key}</code>
            <Button variant="ghost" size="sm" className="ml-2 text-xs" onClick={() => setApiKeyJustCreated(null)}>
              我已复制
            </Button>
          </div>
        )}

        {/* Keys list */}
        {apiKeys.length === 0 ? (
          <p className="text-xs text-muted-foreground">暂无 API Key</p>
        ) : (
          <div className="space-y-2">
            {apiKeys.map(k => (
              <div key={k.id} className="flex items-center justify-between p-3 rounded-md border border-border bg-muted/20">
                <div>
                  <div className="text-sm font-medium">{k.name}</div>
                  <div className="text-xs text-muted-foreground font-mono mt-0.5">{k.key_preview}</div>
                  <div className="text-xs text-muted-foreground mt-0.5">
                    创建于 {new Date(k.created_at * 1000).toLocaleString()}
                    {k.last_used_at && ` · 最近使用 ${new Date(k.last_used_at * 1000).toLocaleString()}`}
                  </div>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-muted-foreground hover:text-destructive"
                  onClick={async () => {
                    await deleteAPIKey(k.id);
                    setApiKeys(prev => prev.filter(x => x.id !== k.id));
                  }}
                >
                  删除
                </Button>
              </div>
            ))}
          </div>
        )}

        <div className="mt-6 p-3 rounded-md bg-muted/30 text-xs text-muted-foreground space-y-1">
          <p className="font-medium text-foreground">调用示例</p>
          <pre className="font-mono whitespace-pre-wrap">{`POST http://your-server:8900/v1/chat/completions
Authorization: Bearer sk-ethan-xxxx
Content-Type: application/json

{
  "model": "claude-sonnet-4.6",
  "messages": [{"role": "user", "content": "你好"}],
  "session_id": "optional-existing-session-id"
}`}</pre>
          <p>返回中 <code>ethan.session_id</code> 字段可用于下次继续对话。</p>
        </div>
      </div>
    </div>
  );
}
