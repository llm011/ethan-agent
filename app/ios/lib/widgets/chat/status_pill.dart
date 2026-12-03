import 'package:flutter/material.dart';

import '../common.dart';

class ChatStatusPill extends StatelessWidget {
  const ChatStatusPill(
      {required this.label, required this.color, this.dots = false});
  final String label;
  final Color color;

  /// 运行中的状态用跳动的三点代替纯文字：静态「生成中」看不出是在推进还是卡住了。
  final bool dots;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
        decoration: BoxDecoration(
            color: color.withOpacity(.12),
            borderRadius: BorderRadius.circular(20)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (dots) ...[
            TypingDots(color: color, dotSize: 3, gap: 2),
            const SizedBox(width: 5),
          ],
          Text(label,
              style: Theme.of(context)
                  .textTheme
                  .labelSmall
                  ?.copyWith(color: color, fontWeight: FontWeight.w700)),
        ]),
      );
}

