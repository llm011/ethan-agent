import { HashRouter, Routes, Route, Navigate, useParams, useNavigate } from "react-router-dom";
import { useEffect } from "react";
import { type ModelEntry } from "@/lib/api";
import { fetchModels } from "@/lib/api-base";
import { useCachedResource } from "@/lib/use-cached-resource";
import { AuthProvider } from "@/lib/auth-context";
import { Toaster } from "@ethan/shared/components/toaster";
import { useDeepLink } from "@/lib/use-deep-link";
import { LayoutShell } from "@/components/layout-shell";
import { ChatView } from "@/components/chat-view";
import { AllSessionsView } from "@/components/all-sessions-view";
import { MemoryView } from "@/components/memory-view";
import { KnowledgeView } from "@/components/knowledge-view";
import { DocumentsView } from "@/components/documents-view";
import { SkillsView } from "@/components/skills-view";
import { ScheduleView } from "@/components/schedule-view";
import { AgendaView } from "@/components/agenda-view";
import { BackgroundTasksView } from "@/components/background-tasks-view";
import { SettingsView } from "@/components/settings-view";
import { ToolTiersView } from "@/components/tool-tiers-view";
import { ChannelsView } from "@/components/channels-view";
import { LogsView } from "@/components/logs-view";
import { DocsView } from "@/components/docs-view";
import PptPreviewPage from "@/pages/PptPreviewPage";
import CountdownPage from "@/pages/CountdownPage";

/** Chat 路由：从 URL 提取 sessionId 传给 ChatView。
 *
 * `/chat/new` 是「开一个新会话」的虚拟路由（对齐 Web 的
 * `web/app/(protected)/chat/[id]/client.tsx`）：把字面量 "new" 映射成 undefined，
 * 让 ChatView 走「空会话」分支。它必须是一个**真实的、和当前路由不同的**路径 ——
 * 否则「已经在一个会话里再点 + 」时，navigate 到同一个 location 会变成空操作
 * （历史上桌面端正是因为这个 + replaceState 失步，导致点 + 没反应）。
 */
function ChatRoute() {
  const { sessionId } = useParams<{ sessionId?: string }>();
  return <ChatView initialSessionId={sessionId === "new" ? undefined : sessionId} />;
}


function SessionsRoute() {
  const navigate = useNavigate();
  return (
    <AllSessionsView onSelectSession={(id) => navigate(`/chat/${id}`)} />
  );
}

function SettingsRoute() {
  const { tab } = useParams<{ tab?: string }>();
  // models 是 A 类准静态数据，进 settings 时命中缓存 0ms 渲染；
  // 写操作（addModel/deleteModel）会 bustCache("models")，本 hook 自动 refetch
  const { data: models } = useCachedResource<ModelEntry[]>("models", fetchModels, { ttlMs: 60 * 60_000 });
  // 必须与 components/settings-view.tsx 的 TabId 联合类型同步。
  // 漏了这里的话，深链接 /settings/<tab> 会被替换成 general——
  // 表现为「点进去又跳回默认页」。
  const VALID_TABS = ["general", "data", "countdown", "plugins", "providers", "channels", "identity", "soul", "tools", "heartbeat", "naming", "profile", "prompt-preview", "api-keys", "fast-rules", "tool-tiers", "about", "kernel", "voice", "larkagentx"];
  const initialTab = tab && VALID_TABS.includes(tab) ? tab : "general";
  return (
    <div className="flex flex-col flex-1 h-full min-h-0">
      <SettingsView models={models ?? []} initialTab={initialTab as any} />
    </div>
  );
}

/** 路由树容器：在 HashRouter 内部注册 deep-link 监听 */
function RoutesTree() {
  useDeepLink();
  const navigate = useNavigate();

  useEffect(() => {
    let unlisten: (() => void) | undefined;
    import("@tauri-apps/api/event").then(({ listen }) => {
      listen<string>("navigate", (event) => {
        if (event.payload) navigate(event.payload);
      }).then((fn) => { unlisten = fn; });
    }).catch(() => {});
    return () => { unlisten?.(); };
  }, [navigate]);

  return (
    <Routes>
      <Route path="/countdown" element={<CountdownPage />} />
      <Route path="/" element={<Navigate to="/chat" replace />} />
      <Route element={<LayoutShell />}>
        <Route path="/chat" element={<ChatRoute />} />
        <Route path="/chat/new" element={<ChatRoute />} />
        <Route path="/chat/:sessionId" element={<ChatRoute />} />
        <Route path="/sessions" element={<SessionsRoute />} />
        <Route path="/memory" element={<MemoryView />} />
        <Route path="/knowledge" element={<KnowledgeView />} />
        <Route path="/documents" element={<DocumentsView />} />
        <Route path="/skills" element={<SkillsView />} />
        <Route path="/schedule" element={<ScheduleView />} />
        <Route path="/agenda" element={<AgendaView />} />
        <Route path="/background-tasks" element={<BackgroundTasksView />} />
        <Route path="/settings" element={<Navigate to="/settings/general" replace />} />
        <Route path="/settings/:tab" element={<SettingsRoute />} />
        <Route path="/tool-tiers" element={<ToolTiersView />} />
        <Route path="/channels" element={<ChannelsView />} />
        <Route path="/logs" element={<LogsView />} />
        <Route path="/docs" element={<DocsView />} />
        <Route path="/docs/:slug" element={<DocsView />} />
        <Route path="/ppt-preview" element={<PptPreviewPage />} />
      </Route>
    </Routes>
  );
}

function App() {
  return (
    <AuthProvider>
      <Toaster />
      <HashRouter>
        <RoutesTree />
      </HashRouter>
    </AuthProvider>
  );
}

export default App;
