import type { PendingSupplement } from "@ethan/shared/chat/supplement-images";
import { keepFindPrefix } from "@ethan/shared/chat/find-history";
import type { StreamChunk } from "@/lib/api";
import { recordSupplementInteraction } from "@ethan/shared/chat/supplement-scope";
import { isCurrentSupplementStream } from "@/lib/api-chat";
import { updateStreamMessage } from "@ethan/shared/chat/stream-message";
import { notifyDesktop } from "@/lib/notify";
import { MESSAGE_PAGE_SIZE, isTempId, makeTempId, replaceTailKeepOlder } from "@ethan/shared/chat/history";
import type { ToolStep } from "@ethan/shared/components/tool-timeline";
import type { Message, Usage } from "@ethan/shared/chat/types";
import type { ConsentRequest } from "@ethan/shared/components/consent-dialog";
import type { AskUserRequest } from "@ethan/shared/chat/ask-user-card";
import type { WaitForUserRequest } from "@ethan/shared/chat/wait-for-user-card";

export interface CleanupConfirmRequest {
  request_id: string;
  sessions: Array<{ sessionId: string; title: string; tabCount: number }>;
  timeout?: number;
}

export interface ConsumeStreamActions {
  setMessages: React.Dispatch<React.SetStateAction<Message[]>>;
  setConsentRequest: (req: ConsentRequest | null) => void;
  setCleanupConfirm: (req: CleanupConfirmRequest | null) => void;
  setAskUserRequest: (req: AskUserRequest | null) => void;
  setWaitForUserRequest: (req: WaitForUserRequest | null) => void;
  setBgPolling: (msg: string | null) => void;
  setSessionTitle: (title: string) => void;
  /** 外部内核的 session id（DSH/Claude），随 done 事件下发 */
  setKernelSessionId: (id: string) => void;
  setKernelKind: (kind: string) => void;
  setSessionUsage: React.Dispatch<React.SetStateAction<Usage>>;
  setStopping: (v: boolean) => void;
  setStreaming: (v: boolean) => void;
  setPendingInjected: React.Dispatch<React.SetStateAction<PendingSupplement[]>>;
  activeSession: string | null;
  /**
   * 该流所属的会话是否仍是当前**正在显示**的会话。
   *
   * 必须是「实时」判断（调用方用 ref 读取，而不是把布尔值算好了传进来）——
   * 它要能反映**此时此刻**用户看的是哪个会话，而不是流开始时是哪个。原因见下面
   * `writeMessages` 的注释：中途切会话时，旧流的在途 chunk 与新会话的加载是交错的。
   */
  isSessionActive: () => boolean;
  /** A new consumer for the same session does not revive the old one. */
  isStreamOwner?: () => boolean;
}

// 把本地刚发出的 user 消息补回后端返回的消息列表，避免后端漏存时用户那条
// query 从界面上消失（用户反馈：回复失败后连自己发的 query 都找不回）。
//
// 按 content 的**出现次数差额**补：本地有几条、后端有几条，差多少补多少。
// 两个理由：
//  1. 后端正常落库的历史消息，本地与后端条数一致 → 差额为 0，不会被复活
//     （早前版本只看「本地末尾那段」，会漏掉更早出现的重复 query）。
//  2. 同一会话连发两条完全相同的 query（重试、复制粘贴、队列 drain）时，后端可能
//     只落了第一条。若只判「这个 content 出现过没有」，第二条会被当成已存在而不补，
//     query 照样消失——正是本函数要修的那个 bug 本身。
export function mergeMissingUserMessages(local: Message[], fromServer: Message[]): Message[] {
  const countUserContent = (msgs: Message[], content: string) =>
    msgs.filter((m) => m.role === "user" && m.content === content).length;

  // 逐条扫描本地的 user 消息，累计「该 content 本地出现到第几次」，
  // 后端条数不够这么多就说明这一条没落库，需要补。
  const seen = new Map<string, number>();
  const missing: Message[] = [];
  for (const m of local) {
    if (m.role !== "user" || !m.content) continue;
    const nth = (seen.get(m.content) ?? 0) + 1;
    seen.set(m.content, nth);
    if (countUserContent(fromServer, m.content) < nth) missing.push(m);
  }
  if (missing.length === 0) return fromServer;

  return [...fromServer, ...missing];
}

/**
 * 断线收尾路径专用：把「刚拉到的一页」并进列表，保证不留下重复气泡。
 *
 * 单靠 `replaceTailKeepOlder` 不够（真实 bug：桌面端两个任务同时在跑时，点进其中
 * 一个，同一条回复渲染成两个气泡，刷新后消失）：
 *
 * 走到这里之前，`consumeStream` 已经往列表 push 过一条占位气泡 —— `tmp:` 临时 id、
 * 正文还是空串（`replaceTailKeepOlder` 会把它直接丢掉，所以**必须**先把它归位）。
 * 而同一时刻，后端那条还没定稿的进度行也是空正文，于是同一个 role+content 配额里
 * 挤着好几条空 assistant。按内容对账算不清「谁是这一轮」，结果要么留下两条，
 * 要么把本地无 id 的 user 消息挤掉。
 *
 * 所以分两步：
 *   1. 交给 `replaceTailKeepOlder` 处理「更早历史 / 本地乐观 user 消息」的对账
 *      （它已经会把 `tmp:` 占位排除在内容对账之外，见 history.ts 的 `isTempId` 分支）；
 *   2. 再按 **id** 核对一遍：占位一律不留，page 里那条真实 assistant 必须在场。
 *
 * page 里没有可归位的 assistant（本轮无回复、或拉到的页不含它）时，占位气泡仍然
 * 直接丢弃：保留它等于保留一个空壳，而下次刷新它一定会消失 —— 留着只会让用户
 * 以为「有一条回复丢了」。
 */
export function settleFromFreshPage(prev: Message[], page: Message[]): Message[] {
  if (page.length === 0) return prev;
  const merged = replaceTailKeepOlder(prev, page);
  // 占位气泡的定稿版本在 page 里；这里只负责确保它**没有**留下来。
  const withoutPlaceholders = merged.filter((m) => !isTempId(m.id));
  // 归位后如果 page 里那条定稿行被 prev 的内容对账挤掉了（空正文同 key 互顶），
  // 以 page 为准补回来 —— 它是后端的真实记录，比本地占位权威。
  const presentIds = new Set(withoutPlaceholders.map((m) => m.id));
  // 只认数字 id 的 assistant：page 里没有数字 id 的行说明它还没定稿（或整页都是未定稿
  // 行），补回来也没法参与后续按 id 的定位/提升，交给下一次刷新即可 —— 那时它已定稿。
  const missingAssistant = page.filter(
    (m) => m.role === "assistant" && typeof m.id === "number" && !presentIds.has(m.id),
  );
  if (missingAssistant.length === 0) return withoutPlaceholders;
  // 把缺的补在末尾（它们是最新的那几条），顺序按 page 的顺序
  return [...withoutPlaceholders, ...missingAssistant];
}

// 消费一条 SSE 事件流，增量更新最后一条 assistant 消息，结束后定稿。
// 首次发送（streamChat）与刷新重连（streamResume）共用此逻辑。
// baseMessages = assistant 之前的全部消息（含用户那句）；trackTtft 仅首发为 true。
export async function consumeStream(
  stream: AsyncGenerator<StreamChunk>,
  baseMessages: Message[],
  actions: ConsumeStreamActions,
  trackTtft = false,
  signal?: AbortSignal,
): Promise<{ failed: boolean }> {
  const {
    setMessages, setConsentRequest, setCleanupConfirm, setAskUserRequest, setWaitForUserRequest, setBgPolling,
    setSessionTitle, setKernelSessionId, setKernelKind, setSessionUsage, setStopping, setStreaming, setPendingInjected,
    activeSession, isSessionActive, isStreamOwner,
  } = actions;

  const isCurrent = () => isSessionActive() && (isStreamOwner?.() ?? true);
  const canConsume = () => (isStreamOwner?.() ?? true) && !signal?.aborted &&
    (!activeSession || isCurrentSupplementStream(activeSession, signal));
  const canWrite = () => isSessionActive() && canConsume();
  const writeActive = (write: () => void) => { if (canWrite()) write(); };
  // React can apply an already queued updater after a route/owner change.
  const writeMsgs = (update: (prev: Message[]) => Message[]) =>
    writeActive(() => setMessages(prev => canWrite() ? update(prev) : prev));

  let failed = false;
  let lastEventId = 0;
  let runId: string | undefined;
  let supplementImageRunId: string | undefined;
  let supplementImageCapability: string | undefined;
  let hadBackgroundPolling = false;
  let assistantContent = "";
  let sawProgressBoundary = false;
  let lastError: string | undefined;
  const intermediateOutput = "";
  const assistantThought = "";
  // 前端为单个工具调用保留的实时输出上限（后端每批 ≤2000 字符、累计 ≤64K）。
  const LIVE_OUTPUT_CLIENT_LIMIT = 80_000;
  const currentToolSteps: ToolStep[] = [];
  const progressCalls = new Map<string, { index: number; runId: string }>();
  let currentMatchedSkills: { name: string; is_default?: boolean }[] | undefined;
  const a2uiSurfaces: unknown[] = [];
  const mcpAppsCollected: Array<{ uri: string; data?: Record<string, unknown>; html?: string; csp?: Record<string, string[]> }> = [];
  const cardsCollected: Array<{ type: string; [key: string]: unknown }> = [];
  const sendTime = Date.now();
  let ttft: number | undefined;
  let ttfbMs: number | undefined;
  let totalMs: number | undefined;
  let messageId: number | undefined;
  let finalUsage: Usage | undefined;
  let finalModel: string | undefined;
  // 提前收尾（模型承诺动作却不执行、补偿一次仍如此）：终态落 incomplete，
  // 与 error/stopped 区分，UI 显示「未完成 + 继续执行」。
  let finalStatus: string | undefined;
  let incompleteMessage: string | undefined;
  // 占位 assistant 气泡：先生成一个临时 id，让气泡从第一帧起就有稳定 React key
  // （分页后列表会整体前插，用下标当 key 会错位）。后端落库后提升成真实 id。
  const placeholderId = makeTempId();
  writeMsgs(prev => keepFindPrefix([...baseMessages, { role: "assistant", content: "", created_at: Date.now() / 1000, model: finalModel, id: placeholderId }], prev));

  let _rafId: number | null = null;
  let _flushTimer: ReturnType<typeof setTimeout> | null = null;
  // 固定占位别名，React 延迟执行 updater 时也不修改闭包中的身份。
  let settled = false;
  const buildMsg = (extra?: Partial<Message>): Message => ({
    role: "assistant" as const,
    content: assistantContent,
    thought: assistantThought,
    // liveOutput 每次都换新对象（见 tool_output 处理），这里再拷一层是为了
    // 不依赖那个约定：排队的 React 更新必须拿到事件时刻的快照。
    toolSteps: currentToolSteps.length > 0
      ? currentToolSteps.map(s => (s.liveOutput ? { ...s, liveOutput: { ...s.liveOutput } } : s))
      : undefined,
    toolsExpanded: currentToolSteps.length > 0 ? true : undefined,
    created_at: Date.now() / 1000,
    model: finalModel,
    intermediateOutput: intermediateOutput || undefined,
    // 未收集到新卡片时不带 cards 字段，避免流式快照把已持久化消息的 cards 刷掉
    ...(cardsCollected.length > 0 ? { cards: [...cardsCollected] as unknown as Message["cards"] } : {}),
    id: placeholderId,
    supplementImageRunId, supplementImageCapability,
    ...extra,
  });
  // 按本流身份更新，不假定末条是主回复；终态后迟到回调不再写入。
  const flushAssistant = (extra?: Partial<Message>) => {
    if (settled) return;
    const snapshot = buildMsg(extra);
    const serverId = messageId;
    writeMsgs(prev => updateStreamMessage(prev, placeholderId, serverId, () => snapshot));
  };
  // 流式刷新的节流窗口。
  //
  // 以前是每个 rAF 刷一次（≈60fps）：每次 setMessages 都会重渲染整个 ChatView
  // 及其子树（MessageList / markdown 重新解析 / 代码块重新高亮），长消息下
  // 每帧的 markdown 重解析开销随内容增长，是「流式输出时整机发卡」的主因。
  // 人眼对 60fps 与 ~20fps 的逐字输出几乎无感，但渲染次数降到 1/3。
  const FLUSH_INTERVAL_MS = 50;
  let _lastFlushAt = 0;

  const scheduleFlush = () => {
    if (settled) return;
    if (_flushTimer !== null || _rafId !== null) return;
    const elapsed = Date.now() - _lastFlushAt;
    if (elapsed >= FLUSH_INTERVAL_MS) {
      _lastFlushAt = Date.now();
      _rafId = requestAnimationFrame(() => { _rafId = null; flushAssistant(); });
      return;
    }
    _flushTimer = setTimeout(() => {
      _flushTimer = null;
      _lastFlushAt = Date.now();
      flushAssistant();
    }, FLUSH_INTERVAL_MS - elapsed);
  };
  const cancelScheduledFlush = () => {
    if (_rafId !== null) { cancelAnimationFrame(_rafId); _rafId = null; }
    if (_flushTimer !== null) { clearTimeout(_flushTimer); _flushTimer = null; }
  };
  const finishFlushes = () => {
    settled = true;
    cancelScheduledFlush();
  };

  const interrupt = () => {
    finishFlushes();
    // An obsolete stream must not clear its successor's progress or prompts.
    if (isCurrent()) {
      setBgPolling(null);
      setConsentRequest(null);
      setCleanupConfirm(null);
      setAskUserRequest(null);
      setWaitForUserRequest(null);
      setPendingInjected([]);
      setStopping(false);
      setStreaming(false);
    }
    return { failed: false };
  };
  if (!canConsume()) return interrupt();

  // 首发与断线重连共用同一套 chunk 语义，避免重连漏掉终态、新工具或元数据。
  // 返回 true 表示本事件终结整条流（error/stopped），调用方应停止读取。
  const handleChunk = (chunk: StreamChunk): boolean => {
    if (chunk.consent_request || chunk.confirm_browser_cleanup || chunk.ask_user_request || chunk.wait_for_user_request) {
      recordSupplementInteraction(signal, chunk.request_id);
    }
    if (chunk.supplement_images !== undefined && chunk.run_id) {
      supplementImageCapability = typeof chunk.supplement_images === "string" ? chunk.supplement_images : undefined;
      supplementImageRunId = supplementImageCapability ? chunk.run_id : undefined;
      flushAssistant();
      return false;
    }
    if (trackTtft && ttft === undefined) ttft = Date.now() - sendTime;
    // 标题事件是独立的（首条 query 发出后后端立即生成并推送），不随 done/usage 到达；
    // 统一在入口处理，前端收到即可刷新侧栏/标题栏，不等回复结束。
    if (chunk.title) {
      // 只更新「当前会话」的标题栏；侧边栏那条事件按会话 id 定位，切走后照样要发
      writeActive(() => setSessionTitle(chunk.title!));
      window.dispatchEvent(new CustomEvent("session:title-updated", {
        detail: { sessionId: activeSession, title: chunk.title }
      }));
      // 纯标题事件（只有 title/event_id/run_id）：立即返回，避免落入后续消息处理；
      // done/stopped 等携带 title 的复合事件仍走完整终态流程。
      const onlyTitle = Object.keys(chunk).every(k => k === "title" || k === "event_id" || k === "run_id");
      if (onlyTitle) return false;
    }

    if (!canWrite()) return false;

    // 模型在回复一开始就被后端 emit，立即记下并刷新气泡底部（与开始时间并列显示），
    // 不再等到 done 事件才出现。done 事件也带 model（error/stopped 不带），但各事件要走自己的分支逻辑，
    // 所以这里只对「纯 model 事件」单独重渲染，其他情况交给下方各分支 + 定稿。
    // 用白名单判定：除 model 外无任何其它字段才算纯 model 事件，
    // 避免以后新增字段（如带上 consent_request）时被黑名单漏判而 continue 跳过。
    if (chunk.model) {
      finalModel = chunk.model;
      // 只带 event_id/run_id/model 的事件仍是纯 model 事件，游标元数据不影响判定。
      const onlyModel = Object.keys(chunk).every(k => k === "model" || k === "event_id" || k === "run_id");
      if (onlyModel) {
        writeMsgs(prev =>
          prev.length && prev[prev.length - 1]?.role === "assistant"
            ? prev.map((m, i) => (i === prev.length - 1 ? { ...m, model: finalModel } : m))
            : prev,
        );
        return false;
      }
    }

    if (chunk.consent_request) {
      setConsentRequest({
        request_id: chunk.request_id || "",
        tool: chunk.tool || "",
        description: chunk.description || "",
        detail: chunk.detail,
      });
      return false;
    }
    if (chunk.confirm_browser_cleanup) {
      setCleanupConfirm({
        request_id: chunk.request_id || "",
        sessions: chunk.sessions || [],
        timeout: chunk.timeout || 120,
      });
      return false;
    }
    if (chunk.ask_user_request) {
      setAskUserRequest({
        request_id: chunk.request_id || "",
        question: chunk.question || "",
        options: chunk.options || [],
        default: chunk.default || "",
        timeout: chunk.timeout || 20,
      });
      return false;
    }
    if (chunk.wait_for_user_request) {
      setWaitForUserRequest({
        request_id: chunk.request_id || "",
        prompt: chunk.prompt || "",
        input_type: (chunk.input_type as "confirm" | "text") || "confirm",
        placeholder: chunk.placeholder || "",
        confirm_label: chunk.confirm_label || "已完成",
        cancel_label: chunk.cancel_label || "取消",
        timeout: chunk.timeout || 300,
      });
      return false;
    }
    if (chunk.skills_matched) {
      currentMatchedSkills = chunk.skills_matched;
      return false;
    }
    if (chunk.background_polling) {
      hadBackgroundPolling = true;
      setBgPolling(chunk.polling_message || "\u{1f4e1} 后台任务运行中...");
      return false;
    }
    if (chunk.new_message) {
      setBgPolling(null);
      // 旁路消息必须带**自己的** id：不生成的话它是无 id 的，会与占位气泡一起退化成
      // 下标 key（同 key → 重复渲染）；更要命的是不能拿占位气泡的 id（会撞成同 key）。
      writeMsgs(prev => [...prev, {
        role: "assistant",
        content: chunk.content || "",
        created_at: Date.now() / 1000,
        id: makeTempId(),
      }]);
      if (!document.hasFocus()) {
        // 按 grapheme 截断前 80 字符，避免切断 surrogate pairs（emoji 等）
        const bodyText = chunk.content ?? "新消息";
        const body = Array.from(bodyText).slice(0, 80).join("");
        void notifyDesktop({ title: "Ethan Agent", body });
      }
      return false;
    }
    if (chunk.injected_added) {
      // 新补充一条待处理信息（含断线重连回放）：按 id 去重
      const item = chunk.injected_added;
      writeActive(() => setPendingInjected(prev => (prev.some(p => p.id === item.id) ? prev : [...prev, item])));
      return false;
    }
    if (chunk.injected_removed) {
      // 用户在待处理区删除了一条（处理前）
      writeActive(() => setPendingInjected(prev => prev.filter(p => p.id !== chunk.injected_removed)));
      return false;
    }
    if (chunk.injected && !chunk.tool) {
      // 被模型消费：从待处理区移除（drain 一次性取走全部，按内容匹配；
      // 注意 tool start 事件也带 injected 字段，需排除）
      const consumed = new Set(chunk.injected);
      const ids = new Set(chunk.injected_ids);
      writeActive(() => setPendingInjected(prev => prev.filter(p => p.image_run_id ? !ids.has(p.id) : !consumed.has(p.content))));
      return false;
    }
    if (chunk.thinking && !assistantContent.trim() && !chunk.content && !chunk.tool) {
      // 后端只下发「在思考」这个标志（没有增量文本）。正文还空时给一句瞬时状态，
      // 下一次 content/tool 事件会把它顶掉。
      flushAssistant({ content: "_💭 思考中…_" });
      return false;
    }
    if (chunk.bg_polling !== undefined && !chunk.content && !chunk.tool) {
      // 模型重试状态（连接失败退避等）。之前前端没处理，用户看不到「为什么卡着」。
      setBgPolling(chunk.bg_polling ? (chunk.polling_message || "⏳ 模型重试中…") : null);
      return false;
    }
    if (chunk.heartbeat) {
      const elapsed = chunk.elapsed || 0;
      const mins = Math.floor(elapsed / 60);
      const secs = elapsed % 60;
      const timeStr = mins > 0 ? `${mins} 分 ${secs} 秒` : `${secs} 秒`;
      // 心跳只说「还在跑」很容易被当成卡死；带上当前步骤，用户能判断它是在推进还是在等。
      const running = [...currentToolSteps].reverse().find(s => s.state === "running")
        ?? currentToolSteps[currentToolSteps.length - 1];
      const stepText = running ? `，当前工具：${running.tool}` : "";
      const statusNote = `_⏳ 任务仍在运行中，已用时 ${timeStr}${stepText}，请稍候…_`;
      flushAssistant({ content: assistantContent || statusNote });
      return false;
    }
    if (chunk.incomplete) {
      // 未完成是正常流结束后的语义终态（不是传输错误）：记录状态与中性说明，
      // 不置 failed、不走 error 文案；done 定稿时写入 status="incomplete"。
      finalStatus = "incomplete";
      incompleteMessage = chunk.message || incompleteMessage;
    }
    if (chunk.error) {
      failed = true;
      // error 是终态，后续 done 不会再读：先收下服务器身份与用量，确保占位气泡能提升。
      if (chunk.message_id != null) messageId = chunk.message_id;
      if (chunk.usage) {
        finalUsage = { input: chunk.usage.input || 0, output: chunk.usage.output || 0, cache: chunk.usage.cache || 0 };
      }
      if (chunk.model) finalModel = chunk.model;
      // 错误原因走独立 error 字段（message-bubble 的「已中断」提示条读取），
      // 不混入 content 正文，避免把错误文案当正常回复渲染、同一信息展示两遍。
      lastError = chunk.error;
      return true;
    }
    // 运行中工具的实时输出（后端已清洗/脱敏，纯文本）。只存在于前端内存：
    // 不进消息列表的持久字段，工具结束后由 result_detail 接手。
    // - tool_output：增量，追加到对应 step
    // - tool_output_snapshot：重连时的完整快照，整体替换
    // - tool_output_end：本次调用的输出已结束
    if (chunk.tool_output || chunk.tool_output_snapshot) {
      const idx = currentToolSteps.findIndex(s => s.id === chunk.id && s.state === "running");
      if (idx >= 0) {
        // 快照是「当前全部」→ 整体替换；tool_output 是增量 → 追加。
        // 后端把 tool_output / tool_output_snapshot 作为布尔事件标记，正文在 output 字段里。
        const isSnapshot = Boolean(chunk.tool_output_snapshot);
        const text = chunk.output ?? "";
        const prev = currentToolSteps[idx].liveOutput?.text ?? "";
        const next = isSnapshot ? text : prev + text;
        // 必须替换整个 step 对象，不能原地改 liveOutput：buildMsg 对 currentToolSteps
        // 只做浅拷贝，已排队的 React 更新与这里共享同一个 step，原地改会让旧快照跟着变。
        currentToolSteps[idx] = {
          ...currentToolSteps[idx],
          liveOutput: {
            text: next.length > LIVE_OUTPUT_CLIENT_LIMIT ? next.slice(-LIVE_OUTPUT_CLIENT_LIMIT) : next,
            droppedChars: chunk.dropped_chars ?? currentToolSteps[idx].liveOutput?.droppedChars,
          },
        };
        cancelScheduledFlush();
        scheduleFlush();
      }
      return false;
    }
    if (chunk.tool_output_end) {
      // 输出已结束：done 事件通常紧随其后并接管展示，这里无需额外处理。
      return false;
    }
    if (chunk.tool && chunk.state === "start") {
      const isProgress = chunk.tool === "progress_note";
      if (isProgress) {
        const callId = chunk.progress_call_id;
        if (callId && progressCalls.has(callId)) return false;
        // The start delimits assistant prose even if the call cannot report publicly.
        // Never store that prose as a progress step's thought or wait for a terminal.
        assistantContent = "";
        sawProgressBoundary = true;
        if (!chunk.id || !chunk.run_id || !callId) {
          cancelScheduledFlush();
          flushAssistant();
          return false;
        }
        progressCalls.set(callId, { index: currentToolSteps.length, runId: chunk.run_id });
      }
      const preToolThought = isProgress ? undefined : assistantContent.trim();
      // 不再往 intermediateOutput 累积工具调用前的文本：
      // 这些文本已作为 tool_step.thought 存在 ToolTimeline 里，重复记录会让"过程记录"臃肿。
      // 但保留 assistantContent 展示直到下一个动作完成，让用户能看到思考过程
      currentToolSteps.push({
        tool: chunk.tool, args: chunk.args || "", intent: chunk.intent || undefined, state: "running", id: chunk.id,
        thought: preToolThought || undefined,
        progress_call_id: chunk.tool === "progress_note" ? chunk.progress_call_id : undefined,
        entity_type: chunk.entity_type || undefined,
        entity_id: chunk.entity_id || undefined,
        injected: chunk.injected || undefined,
        gen_ms: chunk.gen_ms ?? undefined,
        // running 态显示已用时用；done 后由 duration_ms 接手。
        started_at: Date.now() / 1000,
      });
      cancelScheduledFlush();
      flushAssistant();
    }
    // cancelled 也要走终态：用户单独取消工具时后端下发 state="cancelled"，
    // 漏掉它会让这一步永远停在 running（转圈不停、实时输出卡住不消失）。
    if (chunk.tool && (chunk.state === "done" || chunk.state === "error" || chunk.state === "cancelled")) {
      let matchedIdx = -1;
      const isProgress = chunk.tool === "progress_note";
      if (isProgress) {
        const call = chunk.progress_call_id && progressCalls.get(chunk.progress_call_id);
        if (!call || call.runId !== chunk.run_id) return false;
        const step = currentToolSteps[call.index];
        if (step.id !== chunk.id || step.state !== "running") return false;
        matchedIdx = call.index;
      }
      // Ordinary tools retain their existing UI behavior; a progress start already
      // delimited the prose. Its terminal must not discard text received since then.
      if (!isProgress) assistantContent = "";
      if (!isProgress && chunk.id) {
        for (let i = currentToolSteps.length - 1; i >= 0; i--) {
          if (currentToolSteps[i].id === chunk.id && currentToolSteps[i].tool !== "progress_note" && currentToolSteps[i].state === "running") {
            matchedIdx = i; break;
          }
        }
      }
      if (!isProgress && matchedIdx < 0) {
        for (let i = currentToolSteps.length - 1; i >= 0; i--) {
          if (currentToolSteps[i].tool === chunk.tool && currentToolSteps[i].state === "running") {
            matchedIdx = i; break;
          }
        }
      }
      if (matchedIdx >= 0) {
        // 工具结束：实时输出让位给 result_detail（落库的完整结果），不再保留。
        const finishedStep = { ...currentToolSteps[matchedIdx] };
        delete finishedStep.liveOutput;
        currentToolSteps[matchedIdx] = {
          ...finishedStep,
          state: chunk.state as "done" | "error" | "cancelled",
          duration_ms: chunk.duration_ms,
          gen_ms: chunk.gen_ms ?? undefined,
          ended_at: chunk.ended_at ?? undefined,
          result_preview: chunk.result_preview,
          public_progress: isProgress && chunk.state === "done" ? chunk.public_progress : undefined,
          result_detail: chunk.result_detail,
          cards: (chunk.cards as ToolStep["cards"]) || currentToolSteps[matchedIdx].cards,
          entity_type: chunk.entity_type || currentToolSteps[matchedIdx].entity_type,
          entity_id: chunk.entity_id || currentToolSteps[matchedIdx].entity_id,
          sub_steps: chunk.sub_steps?.map((s) => ({
            tool: s.tool,
            args: s.args,
            state: s.state as "running" | "done" | "error",
            duration_ms: s.duration_ms ?? undefined,
            result_preview: s.result_preview,
          })),
        };
      }
      // 工具产出卡片时收集进消息级 cards（图片缩略图统一在消息末尾展示，不写过程记录）
      if (chunk.cards && Array.isArray(chunk.cards)) {
        cardsCollected.push(...chunk.cards);
      }
      if (Array.isArray(chunk.ui)) a2uiSurfaces.push(...chunk.ui);
      if (chunk.mcp_app) mcpAppsCollected.push(chunk.mcp_app);
      cancelScheduledFlush();
      flushAssistant();
    }
    if (chunk.content) {
      setBgPolling(null);
      assistantContent += chunk.content;
      scheduleFlush();
    }
    // 顶层 cards 事件（无 tool 字段）：正文兜底补的文件卡片，直播中即时渲染。
    if (chunk.cards && !chunk.tool && Array.isArray(chunk.cards)) {
      cardsCollected.push(...chunk.cards);
      cancelScheduledFlush();
      flushAssistant({ cards: [...cardsCollected] as unknown as Message["cards"] });
    }
    if (chunk.done && chunk.message_id != null) messageId = chunk.message_id;
    if (chunk.done && chunk.incomplete) {
      finalStatus = "incomplete";
      incompleteMessage = chunk.message || incompleteMessage;
    }
    if (chunk.done && chunk.usage) {
      finalUsage = { input: chunk.usage.input || 0, output: chunk.usage.output || 0, cache: chunk.usage.cache || 0 };
      if (chunk.ttfb_ms != null) ttfbMs = chunk.ttfb_ms;
      if (chunk.total_ms != null) totalMs = chunk.total_ms;
      if (chunk.message_id != null) messageId = chunk.message_id;
      if (chunk.model) finalModel = chunk.model;
      // 外部内核自己的 session id（DSH 的 session-xxx / Claude 的 UUID）
      if (chunk.kernel_session_id) {
        writeActive(() => setKernelSessionId(chunk.kernel_session_id as string));
        writeActive(() => setKernelKind((chunk.kernel_kind as string) || ""));
      }
      writeActive(() => setSessionUsage(prev => ({
        input: prev.input + finalUsage!.input,
        output: prev.output + finalUsage!.output,
        cache: prev.cache + finalUsage!.cache,
      })));
    }
    if (chunk.done) {
      if (hadBackgroundPolling && !document.hasFocus()) {
        void notifyDesktop({ title: "Ethan Agent", body: "后台任务已完成" });
      }
      setBgPolling(null);
    }
    if (chunk.stopped) {
      // stopped 同样是终态：服务器身份、模型和用量必须在终止前捕获。
      if (chunk.message_id != null) messageId = chunk.message_id;
      if (chunk.model) finalModel = chunk.model;
      if (chunk.usage) {
        finalUsage = { input: chunk.usage.input || 0, output: chunk.usage.output || 0, cache: chunk.usage.cache || 0 };
      }
      if (!assistantContent.trimEnd().endsWith("（已停止）")) {
        assistantContent = assistantContent.trim()
          ? `${assistantContent}\n\n_（已停止）_`
          : "_（已停止）_";
      }
      return true;
    }
    return false;
  };
  const consumeChunk = (chunk: StreamChunk) => {
    // Reject foreign and replayed frames before updating the cursor or clearing prose.
    // Unlabelled legacy/transient frames still belong to this owned subscription.
    if (runId && chunk.run_id && chunk.run_id !== runId) return false;
    if (chunk.event_id !== undefined) {
      if (chunk.event_id <= lastEventId) return false;
      lastEventId = chunk.event_id;
    }
    if (chunk.run_id) runId = chunk.run_id;
    return handleChunk(chunk);
  };
  try {
    for await (const chunk of stream) {
      if (!canConsume()) return interrupt();
      if (consumeChunk(chunk)) break;
    }
  } catch (err) {
    if (!canWrite() || (err as { name?: string })?.name === "AbortError") return interrupt();
    const errMsg = err instanceof Error ? err.message : "";
    // 超时也要走重连：断网时 socket 半死，fetchWithTimeout 会抛「请求超时（Ns）」，
    // 若不算作掉线就会直接判失败，白白丢掉后面的已生成内容。
    const isNetworkDrop = /load failed|network|connection|SSE connection dropped|请求超时/i.test(errMsg);
    if (isNetworkDrop && activeSession) {
      // WebKit 网络中断 / SSE 静默断开 — 尝试重连活跃 run，失败再拉最终结果
      try {
        if (!canWrite()) return interrupt();
        writeActive(() => setPendingInjected(prev => prev.filter(item => !item.image_run_id)));
        const { streamResume } = await import("@/lib/api-chat");
        if (!canWrite()) return interrupt();
        const resumed = await streamResume(activeSession, signal, lastEventId, runId);
        if (!canWrite()) return interrupt();
        if (resumed) {
          for await (const chunk of resumed) {
            if (!canWrite()) return interrupt();
            if (consumeChunk(chunk)) break;
          }
          // 重连成功，正常结束
        } else {
          // 无活跃 run：后端已完成，拉最终结果。
          // 只拉最近一页而不是全量：长会话全量拉要好几秒，而这里只是为了定稿
          // 最后一条 assistant 消息，更早的历史前端已经按页加载过了。
          const { fetchSessionPage } = await import("@/lib/api-sessions");
          if (!canWrite()) return interrupt();
          const fresh = await fetchSessionPage(activeSession, { limit: MESSAGE_PAGE_SIZE });
          if (!canWrite()) return interrupt();
          if (fresh?.messages?.length) {
            const { mapDetailMessages } = await import("@/components/chat/chat-helpers");
            if (!canWrite()) return interrupt();
            const freshMsgs = mapDetailMessages(fresh);
            // 后端可能压根没存下用户刚发的那条 query（如建 agent 阶段就失败，
            // 或落库异常）。若这里直接用后端结果整表替换，用户会看到自己发的
            // 消息"凭空消失"。因此把 baseMessages 里后端缺失的 user 消息补回去。
            //
            // 关键：不能整表替换 —— 用户上滚翻出来的更早几页不在这一页里，
            // 直接 setMessages(这一页) 会让它们凭空消失。
            const mergedMsgs = mergeMissingUserMessages(baseMessages, freshMsgs);
            finishFlushes();
            writeMsgs(prev => settleFromFreshPage(prev, mergedMsgs));
            setBgPolling(null);
            setConsentRequest(null);
            setCleanupConfirm(null);
            setAskUserRequest(null);
            setWaitForUserRequest(null);
            writeActive(() => setPendingInjected([]));
            setStopping(false);
            setStreaming(false);
            return { failed: false };
          }
        }
      } catch (reconnectErr) {
        if (!canWrite() || (reconnectErr as { name?: string })?.name === "AbortError") return interrupt();
        // 只有后端明确确认「没有活跃 run」时才拉最终结果；恢复出错要显示错误，
        // 不能把旧游标误用到同会话的新 run 上。
        if (reconnectErr instanceof Error && reconnectErr.message.includes("（409）")) {
          try {
            const { fetchSessionPage } = await import("@/lib/api-sessions");
            if (!canWrite()) return interrupt();
            const fresh = await fetchSessionPage(activeSession, { limit: MESSAGE_PAGE_SIZE });
            if (!canWrite()) return interrupt();
            if (fresh?.messages?.length) {
              const { mapDetailMessages } = await import("@/components/chat/chat-helpers");
              if (!canWrite()) return interrupt();
              const mergedMsgs = mergeMissingUserMessages(baseMessages, mapDetailMessages(fresh));
              finishFlushes();
              writeMsgs(prev => settleFromFreshPage(prev, mergedMsgs));
              setBgPolling(null);
              setConsentRequest(null);
              setCleanupConfirm(null);
              setAskUserRequest(null);
              setWaitForUserRequest(null);
              writeActive(() => setPendingInjected([]));
              setStopping(false);
              setStreaming(false);
              return { failed: false };
            }
          } catch {}
        }
        failed = true;
        lastError = reconnectErr instanceof Error ? reconnectErr.message : "连接中断";
      }
    }
    if (failed) {
      lastError = lastError || (err instanceof Error ? err.message : "连接中断");
    }
  }

  if (!canWrite()) return interrupt();
  // 先封闭调度；已排队的增量 updater 按快照执行，随后这次纯定稿 updater 归并身份。
  finishFlushes();
  const finalSnapshot = buildMsg({ supplementImageRunId: undefined, supplementImageCapability: undefined });
  writeMsgs(prev => updateStreamMessage(prev, placeholderId, messageId, previous => ({
    ...previous,
    ...finalSnapshot,
    // Once a progress start committed a new prose segment, do not restore the old one.
    content: sawProgressBoundary ? assistantContent : (assistantContent || previous?.content || ""),
    created_at: previous?.created_at ?? finalSnapshot.created_at,
    toolSteps: finalSnapshot.toolSteps ?? previous?.toolSteps,
    intermediateOutput: finalSnapshot.intermediateOutput ?? previous?.intermediateOutput,
    model: finalModel ?? previous?.model,
    toolsExpanded: false,
    usage: finalUsage ?? previous?.usage,
    ttft: ttft ?? previous?.ttft,
    ttfb_ms: ttfbMs ?? previous?.ttfb_ms,
    total_ms: totalMs ?? previous?.total_ms,
    a2ui: a2uiSurfaces.length > 0 ? [...a2uiSurfaces] : previous?.a2ui,
    mcpApps: mcpAppsCollected.length > 0 ? [...mcpAppsCollected] : previous?.mcpApps,
    cards: cardsCollected.length > 0 ? ([...cardsCollected] as unknown as Message["cards"]) : previous?.cards,
    matchedSkills: currentMatchedSkills ?? previous?.matchedSkills,
    // incomplete 是独立终态：不带「中断/错误」语义，但让气泡显示未完成条。
    status: lastError ? "interrupted" : finalStatus ?? previous?.status,
    error: lastError || incompleteMessage || undefined,
  })));
  setBgPolling(null);
  setConsentRequest(null);
  setCleanupConfirm(null);
  setAskUserRequest(null);
  setWaitForUserRequest(null);
  setStopping(false);
  setStreaming(false);
  // run 结束：待处理补充信息区清空（后端同样在 run 收尾清空 DB 镜像）
  writeActive(() => setPendingInjected([]));

  return { failed };
}
