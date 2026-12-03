"use client";

import { useChatState } from "./chat/use-chat-state";
import { useChatActions } from "./chat/use-chat-actions";
import { useChatLifecycle } from "./chat/use-chat-lifecycle";
import { useChatSend } from "./chat/use-chat-send";
import { ChatViewLayout } from "./chat/chat-view-layout";

export function ChatView({ initialSessionId }: { initialSessionId?: string } = {}) {
  const state = useChatState(initialSessionId);
  const actions = useChatActions(state);
  useChatLifecycle(state, actions);
  const send = useChatSend(state, actions);
  return <ChatViewLayout state={state} actions={actions} send={send} />;
}
