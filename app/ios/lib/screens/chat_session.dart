part of 'chat_screen.dart';

extension _ChatSession on _ChatScreenState {
  /// 切回前台：先探活，再决定要不要接流。
  ///
  /// 为什么不能像以前那样直接 `_resume()`：iOS 在后台会挂起进程、回收 socket，
  /// 而这个 App 收不到任何断线回调 —— 手里那个 `streaming = true` 是**陈旧**的死状态。
  /// 直接 resume 只会在服务端不可达时反复失败，界面没有任何「离线」表达，
  /// 表现就是「放一会儿自己变离线、且不会自己回来」。
  ///
  /// 去抖：切前台在手机上是高频动作（下拉通知栏、切 App 回来都会触发）。
  /// 5 秒内的重复触发直接丢弃 —— 真断线不会在 5 秒内自愈。
  Future<void> _onForegrounded() async {
    final now = DateTime.now();
    if (_lastProbeAt != null &&
        now.difference(_lastProbeAt!) < const Duration(seconds: 5)) {
      return;
    }
    _lastProbeAt = now;
    if (_probing) return;
    _probing = true;
    try {
      final healthy = await widget.api.health();
      if (!mounted) return;
      _update(() {
        offline = !healthy;
        // 探活通了就把错误横幅收掉 —— 之前失败留下的报错挂在一个已经恢复的界面上
        // 会让人以为还没好。
        if (healthy && error != null) error = null;
      });
      if (healthy) {
        // 服务端活着：如果本地认为还有一轮生成在跑（后台期间被挂起丢了流），接回来。
        // force: true —— streaming 此刻正是被挂起留下的陈旧值，不 force 会被 _resume 挡回。
        if (streaming || messages.any((m) => m.isStreaming)) {
          await _resume(force: true);
        }
      } else {
        // 不可达：起一个后台探活循环，直到服务端回来为止。
        unawaited(_awaitOnline());
      }
    } finally {
      _probing = false;
    }
  }

  /// 离线后持续探活直到恢复（退避 1s/2s/4s… 封顶 30s）。
  ///
  /// 不设最大重试次数：这里等的是「用户走出地库/电梯」这类恢复时间完全不可知的外因，
  /// 放弃重试等于让用户回来还得手动操作一次。循环极轻（一次 GET），
  /// 且随 [_onlineProbe] 的取消 / 页面销毁一起结束。
  Future<void> _awaitOnline() async {
    if (_onlineProbe != null) return;
    var attempt = 0;
    final completer = Completer<void>();
    _onlineProbe = completer;
    try {
      while (mounted && offline) {
        await Future<void>.delayed(reconnectDelay(attempt));
        if (!mounted || !offline) break;
        final healthy = await widget.api.health();
        if (!mounted) break;
        if (!healthy) {
          attempt += 1;
          continue;
        }
        // 探活通了：先清离线态。
        _update(() {
          offline = false;
          error = null;
        });
        if (streaming || messages.any((m) => m.isStreaming)) {
          // 接流。force: true —— 这里的 streaming 是后台挂起留下的陈旧值。
          //
          // ⚠️ 必须**先退出循环再接流**（`_resume` 可能又把 offline 置回 true）：
          // `_resume` 如果在中途以非 ApiException 失败，它会 `offline = true` 并调用
          // `_awaitOnline()` —— 而此刻我们仍在循环里、`_onlineProbe` 还非 null，
          // 那次调用会在开头的守卫处直接 return。若这里接着 `break`，循环就带着
          // `offline == true` 退出了，且 `_onlineProbe` 被 finally 置空 ——
          // 界面挂着「正在自动重连…」而**没有任何循环在重试**，只能等下一次切前台。
          // 所以这里用 return：让 finally 先把 `_onlineProbe` 释放，`_resume` 里
          // 那次嵌套调用才能真正起一个新的循环。
          return;
        }
        // 没有活跃 run：只是网络回来了，恢复在线态即可，无需接流。
        break;
      }
    } finally {
      if (!completer.isCompleted) completer.complete();
      _onlineProbe = null;
    }
  }

  Future<void> _load() async {
    await _cancelStream();
    final nextId = widget.sessionId;
    if (mounted)
      _update(() {
        sessionId = nextId;
        title = '新对话';
        messages = [];
        error = null;
        loading = nextId != null;
        streaming = false;
      });
    try {
      final results = await Future.wait([
        widget.api.models(),
        widget.api.modes(),
        widget.api.onboardingStatus(),
        widget.api.defaultModel(),
      ]);
      if (mounted)
        _update(() {
          models = results[0] as List<ModelEntry>;
          modes = results[1] as List<ModeEntry>;
          final serverDefault = results[3] as String?;
          ModelEntry? defaultEntry;
          if (serverDefault != null) {
            for (final model in models) {
              if (model.id == serverDefault ||
                  model.aliases.contains(serverDefault)) {
                defaultEntry = model;
                break;
              }
            }
          }
          selectedModel ??=
              defaultEntry?.id ?? (models.isEmpty ? null : models.first.id);
          onboarding = results[2] as OnboardingStatus;
        });
      if (onboarding?.firstTime == true && mounted) _showOnboarding();
      if (nextId != null) {
        final detail = await widget.api.session(nextId);
        if (mounted && sessionId == nextId)
          _update(() {
            title = detail.title;
            messages = detail.messages;
            selectedModel = detail.model.isEmpty ? selectedModel : detail.model;
            selectedMode = detail.mode ?? '';
            loading = false;
          });
        await _resume();
      }
    } catch (e) {
      if (mounted)
        _update(() {
          error = e.toString();
          loading = false;
        });
    }
    if (mounted && nextId == null) _update(() => loading = false);
  }

  /// 右上角「重新拉取会话最新内容」。
  ///
  /// **不能直接用 [_load]**：那个取的是 `widget.sessionId`，而它只在抽屉/全部对话页
  /// 选中会话时被赋值（`lib/app.dart` 的 `_MainShellState`）。会话是在对话页里被创建时
  /// （新对话发出第一条消息），State 字段 `sessionId` 已经更新，`widget.sessionId` 却
  /// 还是 null —— 此时走 `_load` 会被当成新会话，把眼前这段对话清掉。所以刷新只认
  /// **当前正在显示的那个** `sessionId`。
  ///
  /// 另一处与 [_load] 不同：拉取失败时**保留原内容**。`_load` 是先清空再拉，失败后
  /// 只剩一条错误横幅，一次刷新失败就丢掉用户正在看的东西；Android 侧是只在成功时
  /// 替换，两端应该一致。
  Future<void> _reloadCurrent() async {
    final id = sessionId;
    // 还没有会话（新对话尚未发出第一条消息）：没有“当前会话”可刷，按重新进入处理。
    if (id == null) return _load();
    if (loading || streaming) return;
    final previous = messages;
    _update(() {
      loading = true;
      error = null;
    });
    try {
      final detail = await widget.api.session(id);
      if (!mounted || sessionId != id) return;
      _update(() {
        title = detail.title;
        messages = detail.messages;
        selectedModel = detail.model.isEmpty ? selectedModel : detail.model;
        selectedMode = detail.mode ?? '';
        loading = false;
      });
      // 服务端那边可能还有一轮在跑（比如另一台设备发起的）——和 _load 一样接回去。
      await _resume();
    } catch (e) {
      if (!mounted) return;
      _update(() {
        messages = previous;
        loading = false;
        error = e.toString();
      });
    }
  }

  /// 接回进行中的生成。
  ///
  /// [force] 表示「刚刚探活证明服务端是通的」，此时**跳过 `streaming` 检查**。
  /// 必需的：App 进后台被系统挂起时 `streaming` 会停在 true（`didChangeAppLifecycleState`
  /// 只处理 resumed，没有任何回调会清它），而下面的守卫见到 true 就 return ——
  /// 不 force 的话，「切回前台接回断流」这条路的触发条件（`streaming == true`）
  /// 恰好就是它的拒绝条件，调用必然空转，界面永久停在「正在生成…」。
  /// Android 侧对应 `ChatViewModel.resumeStreamIfNeeded(force = true)`。
  Future<void> _resume({bool force = false}) async {
    final id = sessionId;
    if (id == null || resuming) return;
    if (!force && streaming) return;
    _update(() {
      // force 路径：清掉陈旧的 streaming，让 _consume / 收尾逻辑从干净状态开始。
      if (force) streaming = false;
      resuming = true;
    });
    // 本地是否已有半截正文：有就说明这是一次「接续」而不是「接一条还不存在的流」。
    // 交给 resumeStream 决定首连失败要不要在流内自动重试 —— 后台挂起后刚回来
    // 那几秒网络常常还没就绪，首次连接失败是常态而非终局。
    final hasProgress =
        messages.isNotEmpty && messages.last.isStreaming && messages.last.text.isNotEmpty;
    try {
      await _consume(widget.api.resumeStream(id, hasProgress: hasProgress),
          resumed: true);
      // 接上了 → 服务端可达，离线态清掉。
      if (mounted && offline) _update(() => offline = false);
    } catch (e) {
      if (!mounted) return;
      // 拿不到 HTTP 响应 = 整机不可达；拿到响应（ApiException）说明服务端活着，
      // 只是这一轮 run 接不回来 —— 两者的下一步动作完全不同，不能混成一个错误。
      if (e is ApiException) {
        _update(() => error = e.toString());
      } else {
        _update(() {
          offline = true;
          error = e.toString();
        });
        unawaited(_awaitOnline());
      }
    } finally {
      if (mounted) _update(() => resuming = false);
    }
  }

  Future<void> send() async {
    final text = input.text.trim();
    if (text.isEmpty && pendingImages.isEmpty) return;
    if (streaming) {
      input.clear();
      final id = sessionId;
      if (id != null) {
        try {
          await widget.api.inject(id, text);
        } on ApiException catch (e) {
          if (e.status == 409) {
            if (mounted)
              _update(() {
                streaming = false;
                input.text = text;
              });
            return send();
          }
          if (mounted) _update(() => error = e.toString());
        } catch (e) {
          if (mounted) _update(() => error = e.toString());
        }
      }
      return;
    }
    input.clear();
    if (text.startsWith('/') && pendingImages.isEmpty) {
      return _slash(text);
    }
    final user = ChatMessage(
        text: text,
        isUser: true,
        time: '现在',
        quote: quote,
        images: pendingImages);
    if (mounted)
      _update(() {
        messages = [
          ...messages,
          user,
          const ChatMessage(
              text: '', isUser: false, time: '', isStreaming: true)
        ];
        streaming = true;
        error = null;
        quote = null;
        pendingImages = [];
      });
    try {
      final active = sessionId ??
          (await widget.api.createSession(
                  model: selectedModel,
                  mode: selectedMode.isEmpty ? null : selectedMode))
              .id;
      // createSession 期间用户可能已切到别的会话，不能再拽回旧会话
      if (!mounted || (sessionId != null && sessionId != active)) {
        if (mounted)
          _update(() {
            streaming = false;
            if (messages.isNotEmpty && messages.last.isStreaming)
              messages = messages.sublist(0, messages.length - 1);
          });
        return;
      }
      _update(() => sessionId = active);
      await _consume(widget.api.chat(
          text: text,
          sessionId: active,
          model: selectedModel,
          mode: selectedMode.isEmpty ? null : selectedMode,
          history: messages.where((m) => !m.isStreaming).toList(),
          quote: user.quote,
          images: user.images));
    } catch (e) {
      if (mounted)
        _update(() {
          error = e.toString();
          if (messages.isNotEmpty && messages.last.isStreaming)
            messages = messages.sublist(0, messages.length - 1);
        });
    }
    if (mounted) _update(() => streaming = false);
  }

  Future<void> _consume(Stream<ChatEvent> events,
      {bool resumed = false}) async {
    var content = resumed && messages.isNotEmpty && messages.last.isStreaming
        ? messages.last.text
        : '';
    var steps = resumed && messages.isNotEmpty && messages.last.isStreaming
        ? [...messages.last.toolSteps]
        : <ToolStep>[];
    var cards = resumed && messages.isNotEmpty && messages.last.isStreaming
        ? [...messages.last.cards]
        : <MediaCard>[];
    final started = DateTime.now();
    DateTime? firstContent;
    UsageInfo? usage;
    if (resumed && (messages.isEmpty || !messages.last.isStreaming) && mounted)
      _update(() => messages = [
            ...messages,
            const ChatMessage(
                text: '', isUser: false, time: '', isStreaming: true)
          ]);
    await _cancelStream();
    final done = Completer<void>();
    _streamDone = done;
    streamSub = events.listen((event) {
      if (!mounted) return;
      if (event.error != null) {
        _update(() => error = event.error);
        return;
      }
      if (event.consentRequest)
        _update(() => consent = ConsentInfo(
            requestId: event.requestId ?? '',
            tool: event.tool ?? '',
            description: event.description ?? '',
            detail: event.detail));
      if (event.askUserRequest) _showAsk(event);
      if (event.waitForUserRequest) _showWait(event);
      if (event.content != null) {
        firstContent ??= DateTime.now();
        content += event.content!;
      }
      if (event.tool != null) {
        final step = ToolStep(
            tool: event.tool!,
            id: event.id,
            args: event.args ?? '',
            state: event.state ?? 'start',
            durationMs: event.durationMs,
            resultPreview: event.resultPreview,
            resultDetail: event.resultDetail,
            thought: event.thought,
            intent: event.intent,
            subSteps: event.subSteps);
        final i =
            step.id == null ? -1 : steps.indexWhere((s) => s.id == step.id);
        if (i >= 0)
          steps[i] = step;
        else
          steps.add(step);
      }
      if (event.usage != null) usage = event.usage;
      for (final card in event.cards) {
        final duplicate = cards.any((existing) =>
            (card.path.isNotEmpty && existing.path == card.path) ||
            (card.url.isNotEmpty && existing.url == card.url));
        if (!duplicate) cards.add(card);
      }
      if (messages.isNotEmpty)
        _update(() => messages = [
              ...messages.sublist(0, messages.length - 1),
              ChatMessage(
                  text: content,
                  isUser: false,
                  time: event.done ? '现在' : '',
                  toolSteps: [...steps],
                  cards: [...cards],
                  isStreaming: !event.done,
                  usage: usage,
                  ttfbMs: firstContent?.difference(started).inMilliseconds,
                  totalDurationMs: event.done
                      ? DateTime.now().difference(started).inMilliseconds
                      : null,
                  generationDurationMs: event.done && firstContent != null
                      ? DateTime.now().difference(firstContent!).inMilliseconds
                      : null)
            ]);
      _messageArrived();
    }, onError: (Object e) {
      if (mounted) _update(() => error = e.toString());
      if (!done.isCompleted) done.complete();
    }, onDone: () {
      if (mounted && messages.isNotEmpty && messages.last.isStreaming)
        _update(() => messages = [
              ...messages.sublist(0, messages.length - 1),
              ChatMessage(
                  text: content,
                  isUser: false,
                  time: '现在',
                  toolSteps: _sanitizeSteps(steps),
                  cards: [...cards],
                  usage: usage,
                  ttfbMs: firstContent?.difference(started).inMilliseconds,
                  totalDurationMs:
                      DateTime.now().difference(started).inMilliseconds,
                  generationDurationMs: firstContent == null
                      ? null
                      : DateTime.now().difference(firstContent!).inMilliseconds)
            ]);
      if (!done.isCompleted) done.complete();
    });
    await done.future;
    if (identical(_streamDone, done)) _streamDone = null;
  }

  /// 取消当前流并唤醒等待中的 _consume（订阅 cancel 不会触发 onDone，
  /// 必须在这里手动 complete，否则 send/_resume 会永远挂起）。
  Future<void> _cancelStream() async {
    final sub = streamSub;
    streamSub = null;
    final done = _streamDone;
    if (done != null && !done.isCompleted) done.complete();
    await sub?.cancel();
  }

  Future<void> stop() async {
    final id = sessionId;
    _update(() => stopping = true);
    try {
      if (id != null) await widget.api.stopChat(id);
    } catch (_) {}
    await _cancelStream();
    if (mounted) {
      _update(() {
        streaming = false;
        stopping = false;
        if (messages.isNotEmpty && messages.last.isStreaming)
          messages = [
            ...messages.sublist(0, messages.length - 1),
            ChatMessage(
                text:
                    '${messages.last.text}${messages.last.text.isEmpty ? '' : ' '}[已停止]',
                isUser: false,
                time: '现在',
                toolSteps: _sanitizeSteps(messages.last.toolSteps),
                usage: messages.last.usage,
                ttfbMs: messages.last.ttfbMs,
                totalDurationMs: messages.last.totalDurationMs,
                generationDurationMs: messages.last.generationDurationMs)
          ];
      });
    }
  }

  List<ToolStep> _sanitizeSteps(List<ToolStep> steps) => steps.map((step) {
        final active = step.state == 'start' || step.state == 'running';
        final subSteps = step.subSteps
            .map((sub) => sub.state == 'start' || sub.state == 'running'
                ? sub.copyWith(state: 'cancelled')
                : sub)
            .toList();
        return active
            ? step.copyWith(state: 'cancelled', subSteps: subSteps)
            : step.copyWith(subSteps: subSteps);
      }).toList();

}
