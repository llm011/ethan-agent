import 'package:flutter/material.dart';

import '../../models/app_models.dart';
import 'status_pill.dart';

/// Tool details keep their expansion state while streaming updates arrive.
class ToolTimeline extends StatelessWidget {
  const ToolTimeline({required this.steps, super.key});
  final List<ToolStep> steps;

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: steps.asMap().entries.map((entry) {
          return _ToolStepTile(
            key: ValueKey(entry.value.id ?? entry.key),
            step: entry.value,
            index: entry.key,
          );
        }).toList(),
      );
}

class _ToolStepTile extends StatefulWidget {
  const _ToolStepTile({required this.step, required this.index, super.key});
  final ToolStep step;
  final int index;

  @override
  State<_ToolStepTile> createState() => _ToolStepTileState();
}

class _ToolStepTileState extends State<_ToolStepTile> {
  final _controller = ExpansionTileController();

  @override
  Widget build(BuildContext context) {
    final step = widget.step;
    final state = step.state.toLowerCase();
    final failed = state.contains('error') || state.contains('fail');
    final active = state == 'start' || state == 'running';
    final statusColor = failed
        ? Theme.of(context).colorScheme.error
        : active
            ? Theme.of(context).colorScheme.primary
            : Theme.of(context).colorScheme.tertiary;
    final statusText = failed
        ? '失败'
        : active
            ? '执行中'
            : state.contains('cancel')
                ? '已取消'
                : '完成';
    return Card(
      margin: const EdgeInsets.only(top: 7),
      elevation: 0,
      color: Theme.of(context).colorScheme.surface,
      shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(12),
          side: BorderSide(
              color: Theme.of(context).dividerColor.withOpacity(.5))),
      child: ExpansionTile(
        controller: _controller,
        dense: true,
        leading: Icon(
            failed
                ? Icons.error_outline_rounded
                : active
                    ? Icons.timelapse_rounded
                    : Icons.check_circle_outline_rounded,
            color: statusColor,
            size: 20),
        title: Text(
            step.tool.isEmpty ? '工具步骤 ${widget.index + 1}' : step.tool,
            style: const TextStyle(fontWeight: FontWeight.w700)),
        subtitle: Row(children: [
          ChatStatusPill(label: statusText, color: statusColor, dots: active),
          if (step.durationMs != null) ...[
            const SizedBox(width: 7),
            Text('${step.durationMs} ms'),
          ],
        ]),
        childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 10),
        children: [
          if (step.args.isNotEmpty)
            Align(
                alignment: Alignment.centerLeft,
                child: SelectableText('参数：${step.args}')),
          if ((step.resultPreview ?? '').isNotEmpty)
            Align(
                alignment: Alignment.centerLeft,
                child: SelectableText('结果：${step.resultPreview}')),
          if ((step.resultDetail ?? '').isNotEmpty)
            Align(
                alignment: Alignment.centerLeft,
                child: SelectableText(step.resultDetail!)),
          ...step.subSteps.map((sub) => ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.subdirectory_arrow_right, size: 18),
                title: Text(sub.tool),
                subtitle: Text([
                  sub.state,
                  if (sub.durationMs != null) '${sub.durationMs} ms',
                  if ((sub.resultPreview ?? '').isNotEmpty) sub.resultPreview!,
                ].join(' · ')),
              )),
          Align(
            alignment: Alignment.centerRight,
            child: TextButton.icon(
              onPressed: () => _controller.collapse(),
              icon: const Icon(Icons.keyboard_arrow_up_rounded, size: 18),
              label: const Text('收起'),
            ),
          ),
        ],
      ),
    );
  }
}
