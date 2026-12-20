"use client";

import { ChannelConfigPanel } from "@ethan/shared/components/channel-config";
import {
  fetchChannels, patchChannel, fetchLarkDepsStatus, installLarkDeps, restartServer,
} from "@/lib/api";
import { getServerUrl } from "@/lib/api-base";
import { HeaderFillet } from "@/components/header-fillet";
import { ScrollArea } from "@ethan/shared/ui/scroll-area";

const api = { fetchChannels, patchChannel, fetchLarkDepsStatus, installLarkDeps, restartServer, getServerUrl };

export function ChannelsView() {
  return (
    <div className="flex flex-col h-full bg-background text-foreground">
      <header className="relative h-12 border-b border-border bg-sidebar flex items-center px-4 shrink-0">
        <HeaderFillet />
        <h1 className="font-semibold text-lg">渠道 (Channels)</h1>
      </header>
      <ScrollArea className="flex-1 p-6">
        <div className="max-w-2xl mx-auto">
          <ChannelConfigPanel api={api} />
        </div>
      </ScrollArea>
    </div>
  );
}
