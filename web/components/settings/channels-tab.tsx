"use client";

import { ChannelConfigPanel } from "@ethan/shared/components/channel-config";
import {
  fetchChannels, patchChannel, fetchLarkDepsStatus, installLarkDeps, restartServer,
} from "@/lib/api";
import { getServerUrl } from "@/lib/api-base";

const api = { fetchChannels, patchChannel, fetchLarkDepsStatus, installLarkDeps, restartServer, getServerUrl };

/** 渠道配置 tab：自包含加载渠道、编辑表单、保存。 */
export function ChannelsTab() {
  return (
    <div className="space-y-4">
      <h3 className="text-lg font-medium">渠道配置</h3>
      <ChannelConfigPanel api={api} />
    </div>
  );
}
