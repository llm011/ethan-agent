import 'package:ethan_ios/models/app_models.dart';
import 'package:ethan_ios/widgets/chat/tool_timeline.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

Widget _timeline(List<ToolStep> steps) => MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(child: ToolTimeline(steps: steps)),
      ),
    );

void main() {
  testWidgets('bottom collapse hides details and header can reopen them',
      (tester) async {
    await tester.pumpWidget(_timeline(const [
      ToolStep(
        id: 'first',
        tool: 'search',
        state: 'done',
        args: 'query',
        resultPreview: 'preview',
        resultDetail: 'full result',
        subSteps: [SubToolStep(tool: 'nested', state: 'done')],
      ),
    ]));
    expect(find.text('收起'), findsNothing);

    await tester.tap(find.text('search'));
    await tester.pumpAndSettle();
    expect(find.text('参数：query'), findsOneWidget);
    expect(find.text('结果：preview'), findsOneWidget);
    expect(find.text('full result'), findsOneWidget);
    expect(find.text('nested'), findsOneWidget);
    expect(tester.getTopLeft(find.text('收起')).dy,
        greaterThan(tester.getBottomLeft(find.text('nested')).dy));

    await tester.tap(find.text('收起'));
    await tester.pumpAndSettle();
    expect(find.text('full result'), findsNothing);
    expect(find.text('收起'), findsNothing);
    expect(find.text('search'), findsOneWidget);

    await tester.tap(find.text('search'));
    await tester.pumpAndSettle();
    expect(find.text('full result'), findsOneWidget);
    await tester.tap(find.text('search'));
    await tester.pumpAndSettle();
    expect(find.text('收起'), findsNothing);
  });

  testWidgets('updates preserve expansion and collapse affects only one step',
      (tester) async {
    await tester.pumpWidget(_timeline(const [
      ToolStep(id: 'first', tool: 'search', state: 'running'),
      ToolStep(id: 'second', tool: 'read', state: 'done', args: 'file'),
    ]));
    await tester.tap(find.text('search'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    await tester.tap(find.text('read'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));

    await tester.pumpWidget(_timeline(const [
      ToolStep(
          id: 'first', tool: 'search', state: 'done', resultDetail: 'new result'),
      ToolStep(id: 'second', tool: 'read', state: 'done', args: 'file'),
    ]));
    await tester.pumpAndSettle();
    expect(find.text('new result'), findsOneWidget);
    expect(find.text('收起'), findsNWidgets(2));
    await tester.tap(find.text('收起').first);
    await tester.pumpAndSettle();
    expect(find.text('new result'), findsNothing);
    expect(find.text('参数：file'), findsOneWidget);
    expect(find.text('收起'), findsOneWidget);
  });

  testWidgets('long details have a reachable bottom collapse button',
      (tester) async {
    await tester.pumpWidget(_timeline([
      ToolStep(
        tool: 'long tool',
        state: 'done',
        resultDetail: List.generate(80, (i) => 'result line $i').join('\n'),
      ),
    ]));
    await tester.tap(find.text('long tool'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('收起'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('收起'));
    await tester.pumpAndSettle();
    expect(find.text('收起'), findsNothing);
    expect(find.text('long tool'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
