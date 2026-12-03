import 'package:flutter/material.dart';

import '../../data/api_client.dart';
import '../../models/app_models.dart';
import '../../role_palette.dart';
import '../../services/api_service.dart';
import 'media.dart';
import 'status_pill.dart';
import 'tool_timeline.dart';

class ChatBubble extends StatelessWidget {
  const ChatBubble(
      {required this.message,
      required this.api,
      required this.workspaceApi,
      this.sessionId,
      this.onQuote});
  final ChatMessage message;
  final EthanApiClient api;
  final EthanApiService workspaceApi;
  final String? sessionId;
  final VoidCallback? onQuote;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    // 说话方分类 → 颜色。用角色配色替代原来「user 一个色、其余全是中性」的两档方案：
    // 两档方案下工具输出和助手回复长得一模一样，长会话里根本分不清哪段是谁说的。
    final roleKind = MessageRoleKind.fromIsUser(message.isUser);
    final color = context.bubbleColor(roleKind);
    final accent = context.bubbleAccent(roleKind);
    final isActive = message.isStreaming;
    return GestureDetector(
        onLongPress: onQuote,
        child: Align(
            alignment:
                message.isUser ? Alignment.centerRight : Alignment.centerLeft,
            child: Container(
                constraints: BoxConstraints(
                    maxWidth: MediaQuery.sizeOf(context).width >= 600
                        ? 640
                        : MediaQuery.sizeOf(context).width * .86),
                margin: const EdgeInsets.only(bottom: 16),
                clipBehavior: Clip.antiAlias,
                decoration: BoxDecoration(
                    color: color,
                    borderRadius: BorderRadius.circular(18),
                    border: message.isUser
                        ? null
                        : Border.all(
                            color: theme.dividerColor.withOpacity(.45))),
                // 左侧色条 + 正文。色条是角色识别的主要视觉标记，
                // 用 IntrinsicHeight 让它高度跟随正文（否则 stretch 到 0 会整条消失）。
                child: IntrinsicHeight(
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      // 系统消息的强调色是透明 —— 仍占位，保证四种角色的正文
                      // 左边界对齐、气泡宽度不因角色而跳。
                      SizedBox(width: 3, child: ColoredBox(color: accent)),
                      Expanded(
                        child: Padding(
                        padding: const EdgeInsets.fromLTRB(12, 12, 15, 11),
                        child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Icon(context.bubbleRoleIcon(roleKind),
                                  size: 16,
                                  color: roleKind == MessageRoleKind.user
                                      ? theme.colorScheme.primary
                                      : theme.colorScheme.secondary),
                              const SizedBox(width: 6),
                              Text(context.bubbleRoleLabel(roleKind),
                                  style: theme.textTheme.labelMedium
                                      ?.copyWith(fontWeight: FontWeight.w700)),
                              if (isActive) ...[
                                const SizedBox(width: 8),
                                ChatStatusPill(
                                    label: '生成中',
                                    color: theme.colorScheme.primary,
                                    dots: true),
                              ],
                              const Spacer(),
                              if (message.time.isNotEmpty)
                                Text(message.time,
                                    style: theme.textTheme.labelSmall),
                            ],
                          ),
                          const SizedBox(height: 8),
                          if (message.text.isEmpty && message.isStreaming)
                            Row(children: [
                              SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                      color: theme.colorScheme.primary)),
                              const SizedBox(width: 8),
                              Text('正在准备回复…', style: theme.textTheme.bodySmall),
                            ])
                          else if (message.text.isNotEmpty)
                            _MarkdownText(text: message.text),
                          if (message.toolSteps.isNotEmpty)
                            ToolTimeline(steps: message.toolSteps),
                          if (message.quote != null)
                            Text('引用：${message.quote!.content}',
                                style: Theme.of(context).textTheme.bodySmall),
                          if (message.images.isNotEmpty)
                            Wrap(
                                spacing: 6,
                                runSpacing: 6,
                                children: message.images
                                    .map((image) =>
                                        ChatMessageImageView(image: image, api: api))
                                    .toList()),
                          if (message.cards.isNotEmpty)
                            ChatMediaCards(
                                cards: message.cards,
                                api: api,
                                workspaceApi: workspaceApi,
                                sessionId: sessionId),
                          if (message.usage != null || message.toolSteps.isNotEmpty)
                            Padding(
                              padding: const EdgeInsets.only(top: 10),
                              child: Row(children: [
                                if (message.usage != null)
                                  Text(
                                      'Tokens ${message.usage!.input}/${message.usage!.output}',
                                      style: theme.textTheme.labelSmall),
                                if (message.usage != null &&
                                    message.toolSteps.isNotEmpty)
                                  const Padding(
                                      padding: EdgeInsets.symmetric(horizontal: 6),
                                      child: Text('·')),
                                if (message.toolSteps.isNotEmpty)
                                  Text('${message.toolSteps.length} 个步骤',
                                      style: theme.textTheme.labelSmall),
                              ]),
                            ),
                    ]), // end Column（正文）
                        ), // end Padding（正文）
                      ), // end Expanded
                    ], // end Row（色条 + 正文）
                  ), // end IntrinsicHeight
                )))); // end Container / Align / GestureDetector
  }
}

class _MarkdownText extends StatelessWidget {
  const _MarkdownText({required this.text});
  final String text;

  @override
  Widget build(BuildContext context) {
    final lines = text.split('\n');
    return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: lines.map((line) {
          final code = line.startsWith('```') || line.startsWith('    ');
          final bullet = RegExp(r'^[-*]\s+').hasMatch(line);
          final bold = RegExp(r'\*\*(.+?)\*\*').firstMatch(line);
          final content =
              bullet ? line.replaceFirst(RegExp(r'^[-*]\s+'), '') : line;
          return Padding(
              padding: const EdgeInsets.only(bottom: 3),
              child: code
                  ? Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(8),
                      color:
                          Theme.of(context).colorScheme.surfaceContainerHighest,
                      child: SelectableText(content,
                          style: const TextStyle(fontFamily: 'monospace')))
                  : RichText(
                      text: TextSpan(
                          style: DefaultTextStyle.of(context).style,
                          children: [
                          if (bullet) const TextSpan(text: '• '),
                          if (bold == null)
                            TextSpan(text: content)
                          else ...[
                            TextSpan(text: content.substring(0, bold.start)),
                            TextSpan(
                                text: bold.group(1),
                                style: const TextStyle(
                                    fontWeight: FontWeight.w700)),
                            TextSpan(text: content.substring(bold.end)),
                          ]
                        ])));
        }).toList());
  }
}

