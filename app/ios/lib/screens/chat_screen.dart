import 'dart:async';
import 'dart:convert';
import 'package:file_picker/file_picker.dart';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show Clipboard, ClipboardData;

import '../data/api_client.dart';
import '../models/app_models.dart';
import '../services/api_service.dart';
import 'session_media_screens.dart';
import 'share_mode_screen.dart';
import '../widgets/chat/bubble.dart';
import '../widgets/chat/composer.dart';
import '../widgets/chat/prompts.dart';

part 'chat_session.dart';
part 'chat_interactions.dart';

class ChatScreen extends StatefulWidget {
  const ChatScreen(
      {required this.api,
      required this.workspaceApi,
      required this.onMenu,
      this.sessionId,
      super.key});
  final EthanApiClient api;
  final EthanApiService workspaceApi;
  final VoidCallback onMenu;
  final String? sessionId;
  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> with WidgetsBindingObserver {
  final input = TextEditingController();
  final scroll = ScrollController();
  List<ChatMessage> messages = [];
  List<ModelEntry> models = [];
  List<ModeEntry> modes = [];
  String? sessionId, selectedModel;
  String selectedMode = '';
  String title = '新对话';
  bool loading = false, streaming = false, resuming = false, stopping = false;
  String? error;
  ConsentInfo? consent;
  AskUserInfo? askUser;
  WaitForUserInfo? waitForUser;
  int askRemaining = 0, waitRemaining = 0;
  Timer? askTimer, waitTimer;
  int unread = 0;
  StreamSubscription<ChatEvent>? streamSub;
  /// 服务端不可达（探活失败）。与 [error] 分开：error 是「一次操作失败了」，
  /// offline 是「整机连不上」，后者的恢复方式只有等网络回来（或用户改地址）。
  bool offline = false;
  /// 探活进行中，避免重复发起。
  bool _probing = false;
  /// 上一次前台探活的时刻，用于去抖（见 [_onForegrounded]）。
  DateTime? _lastProbeAt;
  /// 离线探活循环的句柄（非 null 表示已有一个循环在跑）。
  Completer<void>? _onlineProbe;
  // 当前 _consume 的完成信号：onDone/onError/取消时都要 complete，
  // 否则 await 方（send/_resume）会永远挂起，streaming/resuming 卡死。
  Completer<void>? _streamDone;
  List<MessageImage> pendingImages = [];
  QuoteInfo? quote;
  OnboardingStatus? onboarding;
  final agentName = TextEditingController();
  final userInfo = TextEditingController();

  // Part extensions share this state without calling protected setState directly.
  void _update(VoidCallback update) => setState(update);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    scroll.addListener(_onScroll);
    _load();
  }

  @override
  void didUpdateWidget(covariant ChatScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.sessionId != widget.sessionId) _load();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) _onForegrounded();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    scroll.removeListener(_onScroll);
    _cancelStream();
    askTimer?.cancel();
    waitTimer?.cancel();
    input.dispose();
    scroll.dispose();
    agentName.dispose();
    userInfo.dispose();
    super.dispose();
  }

  void _bottom() => WidgetsBinding.instance.addPostFrameCallback((_) {
        if (scroll.hasClients)
          scroll.animateTo(scroll.position.maxScrollExtent,
              duration: const Duration(milliseconds: 160),
              curve: Curves.easeOut);
      });

  bool get _nearBottom =>
      !scroll.hasClients ||
      scroll.position.maxScrollExtent - scroll.offset < 72;

  void _onScroll() {
    if (_nearBottom && unread > 0 && mounted) setState(() => unread = 0);
  }

  void _messageArrived() {
    if (_nearBottom) {
      _bottom();
    } else if (mounted) {
      setState(() => unread++);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
            leading: IconButton(
                onPressed: widget.onMenu, icon: const Icon(Icons.menu_rounded)),
            title:
                Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              // 右上角现在有三个动作（刷新 / 复制链接 / 溢出菜单），标题必须单行截断，
              // 否则长标题会折行把标题栏撞高，甚至把右侧按钮顶出去。
              Text(title, maxLines: 1, overflow: TextOverflow.ellipsis),
              if (streaming || resuming)
                const Text('正在生成…', style: TextStyle(fontSize: 12))
            ]),
            actions: [
              IconButton(
                  tooltip: '重新拉取会话最新内容',
                  onPressed: streaming || loading ? null : _reloadCurrent,
                  icon: const Icon(Icons.refresh_rounded)),
              // 复制会话链接（对齐桌面端 chat-header 的「复制 Web 地址」）。
              // 只在已有 sessionId 时出现：新会话还没建出来，没有可复制的地址，
              // 摆一个点了没反应的按钮比不显示更像坏了。
              if (sessionId != null)
                IconButton(
                    tooltip: '复制会话链接',
                    onPressed: () async {
                      final id = sessionId;
                      final link =
                          id == null ? null : widget.api.config.sessionWebUrl(id);
                      if (link == null) return;
                      // 先取 messenger 再 await：回调醒来后就不再碰 context，
                      // 免得踩 use_build_context_synchronously。
                      final messenger = ScaffoldMessenger.of(context);
                      await Clipboard.setData(ClipboardData(text: link));
                      messenger.showSnackBar(
                          const SnackBar(content: Text('已复制会话链接')));
                    },
                    icon: const Icon(Icons.link_rounded)),
              if (messages.any((m) =>
                  !m.isStreaming &&
                  (m.text.trim().isNotEmpty || m.cards.isNotEmpty)))
                IconButton(
                    tooltip: '分享对话',
                    onPressed: () {
                      final lastIdx = messages.lastIndexWhere((m) =>
                          !m.isStreaming &&
                          (m.text.trim().isNotEmpty || m.cards.isNotEmpty));
                      if (lastIdx < 0) return;
                      Navigator.of(context).push(
                        MaterialPageRoute<void>(
                          builder: (_) => ShareModeScreen(
                            messages: messages,
                            defaultSelectedIndex: lastIdx,
                          ),
                        ),
                      );
                    },
                    icon: const Icon(Icons.share_rounded)),
              PopupMenuButton<String>(
                  onSelected: (v) {
                    if (v == 'model') _pickModel();
                    if (v == 'mode') _pickMode();
                    if (v == 'annotations') _openAnnotations();
                    if (v == 'ppt') _openPptPreview();
                  },
                  itemBuilder: (_) => [
                        const PopupMenuItem(
                            value: 'model', child: Text('选择模型')),
                        const PopupMenuItem(value: 'mode', child: Text('选择模式')),
                        if (sessionId != null) ...[
                          const PopupMenuDivider(),
                          const PopupMenuItem(
                              value: 'annotations', child: Text('查看标注')),
                          const PopupMenuItem(
                              value: 'ppt', child: Text('PPT 预览')),
                        ],
                      ])
            ]),
        body: Stack(
          children: [
            Column(
              children: [
                // 离线提示。主路径是**自动重连**：后台探活循环已经在按退避重试，
                // 服务端回来后这条横幅会自己消失，用户不需要做任何事。
                // 「立即重试」只是个逃生口（比如刚改完服务端地址、或者用户就是不想等
                // 那几秒退避），走的是与切前台同一条探活路径，不是另一套逻辑。
                if (offline)
                  MaterialBanner(
                      content: const Text('网络已断开，正在自动重连…'),
                      actions: [
                        TextButton(
                            onPressed: _onForegrounded,
                            child: const Text('立即重试'))
                      ]),
                if (error != null)
                  MaterialBanner(content: Text('请求失败：$error'), actions: [
                    TextButton(
                        onPressed: loading || streaming ? null : _load,
                        child: const Text('重试')),
                    TextButton(
                        onPressed: () => setState(() => error = null),
                        child: const Text('关闭'))
                  ]),
                Expanded(
                  child: loading
                      ? const Center(child: CircularProgressIndicator())
                      : messages.isEmpty
                          ? ChatEmptyState(onOpenSessions: widget.onMenu)
                          : ListView.builder(
                              controller: scroll,
                              padding:
                                  const EdgeInsets.fromLTRB(16, 12, 16, 20),
                              itemCount: messages.length,
                              itemBuilder: (_, i) => ChatBubble(
                                  message: messages[i],
                                  onQuote: messages[i].text.isEmpty
                                      ? null
                                      : () => setState(() => quote = QuoteInfo(
                                          role: messages[i].isUser
                                              ? 'user'
                                              : 'assistant',
                                          content: messages[i].text)),
                                  api: widget.api,
                                  workspaceApi: widget.workspaceApi,
                                  sessionId: sessionId)),
                ),
                ChatComposer(
                    controller: input,
                    busy: streaming,
                    stopping: stopping,
                    pendingImages: pendingImages,
                    quote: quote,
                    onClearQuote: () => setState(() => quote = null),
                    onRemoveImage: (index) => setState(() => pendingImages = [
                          ...pendingImages.take(index),
                          ...pendingImages.skip(index + 1)
                        ]),
                    onAttach: _pickAttachment,
                    onSend: send,
                    onStop: stop)
              ],
            ),
            if (unread > 0 && !_nearBottom)
              Positioned(
                  right: 18,
                  bottom: 82,
                  child: FilledButton.tonalIcon(
                      onPressed: () {
                        setState(() => unread = 0);
                        _bottom();
                      },
                      icon: const Icon(Icons.keyboard_arrow_down_rounded),
                      label: Text('新消息 $unread'))),
            if (consent != null || askUser != null || waitForUser != null)
              Positioned.fill(
                child: ColoredBox(
                  color: Colors.black26,
                  child: Center(
                    child: Card(
                      margin: const EdgeInsets.all(24),
                      child: Padding(
                        padding: const EdgeInsets.all(20),
                        child: consent != null
                            ? ChatConsentCard(
                                info: consent!,
                                onAnswer: (v) async {
                                  final i = consent!;
                                  setState(() => consent = null);
                                  try {
                                    await widget.api
                                        .respondConsent(i.requestId, v);
                                  } catch (e) {
                                    if (mounted)
                                      setState(() {
                                        consent = i;
                                        error = e.toString();
                                      });
                                  }
                                })
                            : askUser != null
                                ? ChatAskCard(
                                    info: askUser!,
                                    secondsLeft: askRemaining,
                                    onAnswer: _answerAsk)
                                : ChatWaitCard(
                                    info: waitForUser!,
                                    secondsLeft: waitRemaining,
                                    onAnswer: _answerWait),
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      );
  Future<void> _pickModel() async {
    if (models.isEmpty) return;
    final v = await showModalBottomSheet<String>(
        context: context,
        builder: (_) => ListView(
            children: models
                .map((m) => ListTile(
                    title: Text(m.id),
                    subtitle: Text(m.provider),
                    onTap: () => Navigator.pop(context, m.id)))
                .toList()));
    if (v != null) setState(() => selectedModel = v);
  }

  Future<void> _pickMode() async {
    if (modes.isEmpty) return;
    final v = await showModalBottomSheet<String>(
        context: context,
        builder: (_) => ListView(children: [
              ListTile(
                  title: const Text('默认模式'),
                  onTap: () => Navigator.pop(context, '')),
              ...modes.map((m) => ListTile(
                  title: Text(m.label),
                  subtitle: Text(m.blurb),
                  onTap: () => Navigator.pop(context, m.key)))
            ]));
    if (v != null) setState(() => selectedMode = v);
  }

  void _openAnnotations() {
    final ids = messages
        .map((message) => int.tryParse(message.id ?? ''))
        .whereType<int>()
        .toList();
    Navigator.of(context).push(MaterialPageRoute(
        builder: (_) =>
            AnnotationsScreen(api: widget.workspaceApi, messageIds: ids)));
  }

  void _openPptPreview() {
    final id = sessionId;
    if (id == null) return;
    Navigator.of(context).push(MaterialPageRoute(
        builder: (_) => PptPreviewScreen(
            api: widget.workspaceApi, sessionId: id, deckPath: _pptPath())));
  }

  String? _pptPath() {
    for (final message in messages.reversed) {
      for (final card in message.cards.reversed) {
        if (card.isPpt && card.path.isNotEmpty) return card.path;
      }
    }
    return null;
  }
}
