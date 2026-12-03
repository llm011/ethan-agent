import 'package:flutter/material.dart';

import '../../models/app_models.dart';
import 'media.dart';

class ChatComposer extends StatelessWidget {
  const ChatComposer(
      {required this.controller,
      required this.busy,
      required this.stopping,
      required this.pendingImages,
      required this.quote,
      required this.onClearQuote,
      required this.onRemoveImage,
      required this.onAttach,
      required this.onSend,
      required this.onStop});
  final TextEditingController controller;
  final bool busy, stopping;
  final List<MessageImage> pendingImages;
  final QuoteInfo? quote;
  final VoidCallback onClearQuote;
  final ValueChanged<int> onRemoveImage;
  final VoidCallback onAttach;
  final VoidCallback onSend, onStop;
  @override
  Widget build(BuildContext context) => SafeArea(
      top: false,
      child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 4, 14, 10),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            if (quote != null)
              Row(children: [
                Expanded(
                    child: Text('引用：${quote!.content}',
                        maxLines: 1, overflow: TextOverflow.ellipsis)),
                IconButton(
                    onPressed: onClearQuote,
                    icon: const Icon(Icons.close_rounded))
              ]),
            if (pendingImages.isNotEmpty)
              SizedBox(
                  height: 48,
                  child: ListView.separated(
                      scrollDirection: Axis.horizontal,
                      itemCount: pendingImages.length,
                      separatorBuilder: (_, __) => const SizedBox(width: 6),
                      itemBuilder: (_, index) => Stack(children: [
                            ChatMessageImageView(
                                image: pendingImages[index], size: 48),
                            Positioned(
                                right: -8,
                                top: -8,
                                child: IconButton(
                                    visualDensity: VisualDensity.compact,
                                    onPressed: () => onRemoveImage(index),
                                    icon: const Icon(Icons.cancel_rounded,
                                        size: 18)))
                          ]))),
            Row(children: [
              IconButton(
                  onPressed: busy ? null : onAttach,
                  tooltip: '添加图片或文件',
                  icon: const Icon(Icons.attach_file_rounded)),
              Expanded(
                  child: TextField(
                      controller: controller,
                      minLines: 1,
                      maxLines: 4,
                      textInputAction: TextInputAction.send,
                      onSubmitted: (_) => onSend(),
                      decoration: InputDecoration(
                          hintText: pendingImages.isEmpty
                              ? '给 Ethan 发消息…'
                              : '已附加 ${pendingImages.length} 张图片'))),
              const SizedBox(width: 6),
              IconButton(
                  onPressed: busy ? onStop : onSend,
                  tooltip: busy ? '停止生成' : '发送消息',
                  style: IconButton.styleFrom(
                      backgroundColor: Theme.of(context).colorScheme.primary,
                      foregroundColor: Theme.of(context).colorScheme.onPrimary),
                  icon: busy
                      ? (stopping
                          ? const SizedBox(
                              width: 18,
                              height: 18,
                              child: CircularProgressIndicator(strokeWidth: 2))
                          : const Icon(Icons.stop_rounded))
                      : const Icon(Icons.arrow_upward_rounded))
            ])
          ])));
}

class ChatEmptyState extends StatelessWidget {
  const ChatEmptyState({required this.onOpenSessions});
  final VoidCallback onOpenSessions;

  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(32),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 360),
            child: Column(mainAxisSize: MainAxisSize.min, children: [
              CircleAvatar(
                radius: 32,
                backgroundColor: Theme.of(context).colorScheme.primaryContainer,
                child: Icon(Icons.auto_awesome_rounded,
                    size: 30, color: Theme.of(context).colorScheme.primary),
              ),
              const SizedBox(height: 16),
              Text('从一句话开始',
                  style: Theme.of(context)
                      .textTheme
                      .titleLarge
                      ?.copyWith(fontWeight: FontWeight.w800)),
              const SizedBox(height: 8),
              Text('输入你的目标、问题或待办，Ethan 会从这里建立一段新对话。',
                  textAlign: TextAlign.center,
                  style: Theme.of(context).textTheme.bodyMedium),
              const SizedBox(height: 16),
              TextButton.icon(
                  onPressed: onOpenSessions,
                  icon: const Icon(Icons.history_rounded),
                  label: const Text('打开最近对话')),
            ]),
          ),
        ),
      );
}
