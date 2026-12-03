part of 'chat_screen.dart';

extension _ChatInteractions on _ChatScreenState {
  void _showAsk(ChatEvent e) {
    askTimer?.cancel();
    final info = AskUserInfo(
        requestId: e.requestId ?? '',
        question: e.question ?? '',
        options: e.options,
        defaultValue: e.defaultValue ?? '',
        timeout: e.timeout ?? 20);
    _update(() {
      askUser = info;
      askRemaining = info.timeout;
    });
    var n = info.timeout;
    askTimer = Timer.periodic(const Duration(seconds: 1), (t) {
      if (!mounted || askUser?.requestId != info.requestId) return t.cancel();
      if (mounted) _update(() => askRemaining = --n);
      if (n <= 0) {
        t.cancel();
        if (info.options.isNotEmpty)
          _answerAsk(info.defaultValue);
        else
          _update(() => askUser = null);
      }
    });
  }

  void _showWait(ChatEvent e) {
    waitTimer?.cancel();
    final info = WaitForUserInfo(
        requestId: e.requestId ?? '',
        prompt: e.prompt ?? '',
        inputType: e.inputType ?? 'confirm',
        placeholder: e.placeholder ?? '',
        confirmLabel: e.confirmLabel ?? '已完成',
        cancelLabel: e.cancelLabel ?? '取消',
        timeout: e.timeout ?? 300);
    _update(() {
      waitForUser = info;
      waitRemaining = info.timeout;
    });
    var n = info.timeout;
    waitTimer = Timer.periodic(const Duration(seconds: 1), (t) {
      if (!mounted || waitForUser?.requestId != info.requestId)
        return t.cancel();
      if (mounted) _update(() => waitRemaining = --n);
      if (n <= 0) {
        t.cancel();
        _answerWait('timeout');
      }
    });
  }

  Future<void> _answerAsk(String value) async {
    final i = askUser;
    if (i == null) return;
    _update(() {
      askUser = null;
      askRemaining = 0;
    });
    askTimer?.cancel();
    try {
      await widget.api.respondAskUser(i.requestId, value);
    } catch (e) {
      if (mounted)
        _update(() {
          askUser = i;
          error = e.toString();
        });
    }
  }

  Future<void> _answerWait(String value) async {
    final i = waitForUser;
    if (i == null) return;
    _update(() {
      waitForUser = null;
      waitRemaining = 0;
    });
    waitTimer?.cancel();
    try {
      await widget.api.respondWaitForUser(i.requestId, value);
    } catch (e) {
      if (mounted)
        _update(() {
          waitForUser = i;
          error = e.toString();
        });
    }
  }

  Future<void> _slash(String command) async {
    final cmd = command.trim().split(RegExp(r'\s+')).first.toLowerCase();
    if (mounted) input.clear();
    switch (cmd) {
      case '/new':
        await _cancelStream();
        if (mounted)
          _update(() {
            sessionId = null;
            title = '新对话';
            messages = [];
            streaming = false;
            error = null;
          });
        return;
      case '/compact':
        if (sessionId == null) return;
        try {
          await widget.api.compactSession(sessionId!);
          await _load();
        } catch (e) {
          if (mounted) _update(() => error = e.toString());
        }
        return;
      case '/help':
        if (mounted)
          _update(() => messages = [
                ...messages,
                const ChatMessage(
                    text:
                        '可用命令：\n/new - 新建对话\n/compact - 压缩历史\n/sessions - 查看最近会话\n/help - 帮助',
                    isUser: false,
                    time: '现在')
              ]);
        return;
      case '/sessions':
        try {
          final rows = await widget.api.sessions();
          final text = rows
              .take(8)
              .map((s) =>
                  '• ${s.title} (${s.id.substring(0, s.id.length > 8 ? 8 : s.id.length)}…)')
              .join('\n');
          if (mounted)
            _update(() => messages = [
                  ...messages,
                  ChatMessage(text: '最近会话：\n$text', isUser: false, time: '现在')
                ]);
        } catch (e) {
          if (mounted) _update(() => error = e.toString());
        }
        return;
      default:
        if (mounted) _update(() => error = '未知命令：$command');
        return;
    }
  }

  Future<void> _pickAttachment() async {
    final result = await FilePicker.platform
        .pickFiles(type: FileType.any, withData: true, allowMultiple: true);
    if (result == null) return;
    final selected = <MessageImage>[];
    final uploads = <String>[];
    for (final file in result.files.where((file) => file.bytes != null)) {
      final mime = _mimeFor(file.extension);
      if (!mime.startsWith('image/')) {
        try {
          final uploaded =
              await widget.api.uploadFile(file.bytes!, file.name, mime);
          final path = uploaded['path']?.toString() ?? '';
          uploads.add(
              '[Uploaded file: ${file.name}${path.isEmpty ? '' : ' at $path'}]');
        } catch (e) {
          if (mounted) _update(() => error = '上传 ${file.name} 失败：$e');
        }
        continue;
      }
      final encoded = base64Encode(file.bytes!);
      selected.add(MessageImage(
          data: encoded,
          mediaType: mime,
          displayUrl: 'data:$mime;base64,$encoded'));
    }
    if (mounted)
      _update(() {
        pendingImages = [...pendingImages, ...selected];
        if (uploads.isNotEmpty) {
          input.text = [input.text.trim(), ...uploads]
              .where((text) => text.isNotEmpty)
              .join('\n');
        }
      });
  }

  String _mimeFor(String? extension) => switch (extension?.toLowerCase()) {
        'jpg' || 'jpeg' => 'image/jpeg',
        'png' => 'image/png',
        'gif' => 'image/gif',
        'webp' => 'image/webp',
        'heic' => 'image/heic',
        'pdf' => 'application/pdf',
        'txt' || 'md' => 'text/plain',
        _ => 'application/octet-stream',
      };

  Future<void> _showOnboarding() async {
    agentName.text = '';
    userInfo.text = '';
    await showDialog<void>(
        context: context,
        barrierDismissible: false,
        builder: (context) => AlertDialog(
              title: const Text('欢迎使用 Ethan'),
              content: Column(mainAxisSize: MainAxisSize.min, children: [
                TextField(
                    controller: agentName,
                    decoration: const InputDecoration(labelText: '给助手起个名字')),
                TextField(
                    controller: userInfo,
                    decoration: const InputDecoration(labelText: '如何称呼你（可选）')),
              ]),
              actions: [
                TextButton(
                    onPressed: () {
                      Navigator.pop(context);
                      if (mounted) {
                        _update(() => onboarding = const OnboardingStatus());
                      }
                    },
                    child: const Text('跳过')),
                FilledButton(
                    onPressed: () async {
                      try {
                        await widget.api.completeOnboarding(
                            agentName.text.trim(), userInfo.text.trim());
                        if (context.mounted) Navigator.pop(context);
                        if (mounted)
                          _update(() => onboarding = const OnboardingStatus());
                      } catch (e) {
                        if (mounted) _update(() => error = e.toString());
                      }
                    },
                    child: const Text('开始使用'))
              ],
            ));
  }

}
