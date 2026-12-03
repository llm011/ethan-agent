import 'package:flutter/material.dart';

import '../../models/app_models.dart';

class ChatConsentCard extends StatelessWidget {
  const ChatConsentCard({required this.info, required this.onAnswer});
  final ConsentInfo info;
  final ValueChanged<bool> onAnswer;
  @override
  Widget build(BuildContext context) => Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Icon(Icons.verified_user_outlined,
                  color: Theme.of(context).colorScheme.primary),
              const SizedBox(width: 8),
              Expanded(
                  child: Text('需要你的授权',
                      style: Theme.of(context)
                          .textTheme
                          .titleMedium
                          ?.copyWith(fontWeight: FontWeight.w800))),
            ]),
            const SizedBox(height: 6),
            Text(info.tool,
                style: Theme.of(context)
                    .textTheme
                    .labelLarge
                    ?.copyWith(color: Theme.of(context).colorScheme.primary)),
            const SizedBox(height: 10),
            Text(info.description),
            if (info.detail != null)
              Text(info.detail!, style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 16),
            Row(mainAxisAlignment: MainAxisAlignment.end, children: [
              TextButton(
                  onPressed: () => onAnswer(false), child: const Text('拒绝')),
              FilledButton(
                  onPressed: () => onAnswer(true), child: const Text('允许'))
            ])
          ]);
}

class ChatAskCard extends StatelessWidget {
  const ChatAskCard(
      {required this.info, required this.secondsLeft, required this.onAnswer});
  final AskUserInfo info;
  final int secondsLeft;
  final ValueChanged<String> onAnswer;
  @override
  Widget build(BuildContext context) => Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Icon(Icons.question_mark_rounded,
                  color: Theme.of(context).colorScheme.primary),
              const SizedBox(width: 8),
              Expanded(
                  child: Text('请确认下一步',
                      style: Theme.of(context)
                          .textTheme
                          .titleMedium
                          ?.copyWith(fontWeight: FontWeight.w800))),
              Text('$secondsLeft 秒',
                  style: Theme.of(context).textTheme.labelSmall),
            ]),
            const SizedBox(height: 8),
            Text(info.question),
            const SizedBox(height: 10),
            if (info.options.isEmpty)
              const Text('无可选项，服务端将按超时策略处理。')
            else
              ...info.options.map((o) => ListTile(
                  title: Text(o.label),
                  trailing:
                      o.value == info.defaultValue ? const Text('默认') : null,
                  onTap: () => onAnswer(o.value)))
          ]);
}

class ChatWaitCard extends StatefulWidget {
  const ChatWaitCard(
      {required this.info, required this.secondsLeft, required this.onAnswer});
  final WaitForUserInfo info;
  final int secondsLeft;
  final ValueChanged<String> onAnswer;
  @override
  State<ChatWaitCard> createState() => ChatWaitCardState();
}

class ChatWaitCardState extends State<ChatWaitCard> {
  final controller = TextEditingController();
  @override
  void dispose() {
    controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final text = widget.info.inputType == 'text';
    return Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(children: [
            Icon(Icons.pause_circle_outline_rounded,
                color: Theme.of(context).colorScheme.primary),
            const SizedBox(width: 8),
            Expanded(
                child: Text('等待你的输入',
                    style: Theme.of(context)
                        .textTheme
                        .titleMedium
                        ?.copyWith(fontWeight: FontWeight.w800))),
            Text('${widget.secondsLeft} 秒',
                style: Theme.of(context).textTheme.labelSmall),
          ]),
          const SizedBox(height: 8),
          Text(widget.info.prompt),
          if (text)
            Padding(
                padding: const EdgeInsets.only(top: 12),
                child: TextField(
                    controller: controller,
                    decoration:
                        InputDecoration(hintText: widget.info.placeholder))),
          const SizedBox(height: 12),
          Row(mainAxisAlignment: MainAxisAlignment.end, children: [
            TextButton(
                onPressed: () => widget.onAnswer('cancel'),
                child: Text(widget.info.cancelLabel)),
            FilledButton(
                onPressed: () => widget.onAnswer(
                    text && controller.text.trim().isNotEmpty
                        ? controller.text.trim()
                        : 'done'),
                child: Text(widget.info.confirmLabel))
          ])
        ]);
  }
}

