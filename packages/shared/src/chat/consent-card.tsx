
// 授权 UI：固定模板的内联卡片（非 agent 实时生成），shadcn 风格对齐 A2UI 卡片。
// 「卡片为主，模态保底」：ConsentCard 渲染异常时由 ErrorBoundary 回退到 ConsentDialog 模态框。

import { Component, type ReactNode, useState } from "react";
import { ShieldCheck, ShieldOff, ChevronDown, ChevronRight } from "lucide-react";
import { Card } from "../ui/card";
import { Button } from "../ui/button";
import { ConsentDialog, type ConsentRequest } from "../components/consent-dialog";
import { Textarea } from "../ui/textarea";

const TOOL_LABELS: Record<string, string> = {
  get_secret: "读取密钥",
  set_secret: "保存密钥",
  file_read: "读取文件",
  file_write: "写入文件",
  shell: "执行命令",
};

interface ConsentCardProps {
  request: ConsentRequest;
  onRespond: (requestId: string, allowed: boolean, message?: string) => void;
}

// 固定模板卡片：工具 + 操作描述 + 详情 + 可折叠补充输入 + 允许/拒绝。
function ConsentCard({ request, onRespond }: ConsentCardProps) {
  const [expanded, setExpanded] = useState(false);
  const [message, setMessage] = useState("");

  return (
    <Card className="p-4 gap-3 border border-amber-500/40 bg-amber-500/5 shadow-md ring-0">
      <div className="flex items-center gap-2">
        <div className="flex h-8 w-8 items-center justify-center rounded-full bg-amber-500/15">
          <ShieldCheck className="h-4 w-4 text-amber-600 dark:text-amber-400" />
        </div>
        <div className="text-sm font-semibold">需要授权</div>
      </div>

      <div className="space-y-1.5 text-sm">
        <div className="flex items-baseline gap-2">
          <span className="text-muted-foreground shrink-0">工具</span>
          <span className="font-medium">
            {TOOL_LABELS[request.tool] || request.tool}
            <code className="ml-1.5 rounded bg-muted px-1 py-0.5 text-xs text-muted-foreground">
              {request.tool}
            </code>
          </span>
        </div>
        <div className="flex items-baseline gap-2">
          <span className="text-muted-foreground shrink-0">操作</span>
          <span className="font-medium">{request.description}</span>
        </div>
        {request.detail && (
          <div className="text-xs text-muted-foreground break-all pl-[2.5rem]">
            {request.detail}
          </div>
        )}
      </div>

      {/* 可折叠的补充信息输入 */}
      <div className="border-t border-border/50 pt-2">
        <button
          type="button"
          className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground transition-colors"
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          补充说明（可选）
        </button>
        {expanded && (
          <Textarea
            className="mt-2 w-full rounded-md border border-border bg-background px-3 py-2 text-sm placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-ring resize-none field-sizing-fixed"
            rows={2}
            placeholder="输入补充信息，会传给模型作为上下文参考..."
            value={message}
            onChange={(e) => setMessage(e.target.value)}
          />
        )}
      </div>

      <div className="text-xs text-muted-foreground">
        同一会话内同类操作授权一次后不再询问。
      </div>

      <div className="flex justify-end gap-2">
        <Button variant="outline" size="sm" onClick={() => onRespond(request.request_id, false, message || undefined)}>
          拒绝
        </Button>
        <Button size="sm" onClick={() => onRespond(request.request_id, true, message || undefined)}>
          允许
        </Button>
      </div>
    </Card>
  );
}

interface GateProps {
  request: ConsentRequest | null;
  /** 迟到响应（请求已被后端超时清理）：卡片标记失效，不再允许/拒绝 */
  expired?: boolean;
  onRespond: (requestId: string, allowed: boolean, message?: string) => void;
  /** 关闭已失效的卡片 */
  onDismiss?: () => void;
}

interface GateState {
  failed: boolean;
}

// ConsentGate：卡片为主，模态保底。ConsentCard 抛错时切到 ConsentDialog。
export class ConsentGate extends Component<GateProps, GateState> {
  state: GateState = { failed: false };

  static getDerivedStateFromError(): GateState {
    return { failed: true };
  }

  render() {
    const { request, expired, onRespond, onDismiss } = this.props;
    if (!request) return null;
    if (expired) {
      return (
        <div className="max-w-3xl mx-auto px-4 pb-2">
          <Card className="p-4 gap-3 border border-muted-foreground/30 bg-muted/30 shadow-md ring-0">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-full bg-muted">
                <ShieldOff className="h-4 w-4 text-muted-foreground" />
              </div>
              <div className="text-sm font-semibold">该授权请求已失效</div>
            </div>
            <div className="text-xs text-muted-foreground">
              等待确认超时，本次操作已按拒绝处理；之后点击「允许」不会生效。
            </div>
            <div className="flex justify-end">
              <Button variant="outline" size="sm" onClick={onDismiss}>
                知道了
              </Button>
            </div>
          </Card>
        </div>
      );
    }
    if (this.state.failed) {
      return <ConsentDialog request={request} onRespond={onRespond} />;
    }
    return (
      <div className="max-w-3xl mx-auto px-4 pb-2">
        <ConsentCard request={request} onRespond={onRespond} />
      </div>
    );
  }
}
