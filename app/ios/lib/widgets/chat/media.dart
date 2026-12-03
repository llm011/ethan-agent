import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../../data/api_client.dart';
import '../../models/app_models.dart';
import '../../services/api_service.dart';
import '../../screens/session_media_screens.dart';

class ChatMessageImageView extends StatelessWidget {
  const ChatMessageImageView({required this.image, this.api, this.size = 64});
  final MessageImage image;
  final EthanApiClient? api;
  final double size;

  void _open(BuildContext context, String source) {
    showDialog<void>(
      context: context,
      builder: (_) => Dialog(
        child: InteractiveViewer(
          child: source.startsWith('data:')
              ? Image.memory(base64Decode(source.split(',').last),
                  fit: BoxFit.contain)
              : Image.network(source,
                  fit: BoxFit.contain,
                  headers: Uri.tryParse(source) == null || api == null
                      ? const {}
                      : api!.headersFor(Uri.parse(source))),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final source = image.displayUrl ?? image.url;
    if (source == null || source.isEmpty) {
      return SizedBox(
          width: size, height: size, child: const Icon(Icons.image_outlined));
    }
    if (source.startsWith('data:')) {
      try {
        return GestureDetector(
          onTap: () => _open(context, source),
          child: Image.memory(base64Decode(source.split(',').last),
              width: size,
              height: size,
              fit: BoxFit.cover,
              errorBuilder: (_, __, ___) => const Icon(Icons.broken_image)),
        );
      } catch (_) {
        return const Icon(Icons.broken_image);
      }
    }
    final uri = Uri.tryParse(source);
    return GestureDetector(
      onTap: () => _open(context, source),
      child: Image.network(source,
          width: size,
          height: size,
          fit: BoxFit.cover,
          headers: uri == null || api == null ? const {} : api!.headersFor(uri),
          errorBuilder: (_, __, ___) => const Icon(Icons.broken_image)),
    );
  }
}

class ChatMediaCards extends StatefulWidget {
  const ChatMediaCards(
      {required this.cards,
      required this.api,
      required this.workspaceApi,
      this.sessionId});
  final List<MediaCard> cards;
  final EthanApiClient api;
  final EthanApiService workspaceApi;
  final String? sessionId;

  @override
  State<ChatMediaCards> createState() => ChatMediaCardsState();
}

class ChatMediaCardsState extends State<ChatMediaCards> {
  // build 里内联创建 Future 会让流式期间每次重建都重新请求媒体，
  // 按 path 缓存住，同一文件只拉一次。
  final _mediaFutures = <String, Future<Uint8List>>{};

  Future<Uint8List> _futureFor(String path) => _mediaFutures.putIfAbsent(
      path, () => widget.api.fetchMediaBytes(path, sessionId: widget.sessionId));

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 12, bottom: 2),
            child: Row(children: [
              Icon(Icons.inventory_2_outlined,
                  size: 16, color: Theme.of(context).colorScheme.secondary),
              const SizedBox(width: 6),
              Text('交付内容',
                  style: Theme.of(context).textTheme.labelLarge?.copyWith(
                      fontWeight: FontWeight.w700,
                      color: Theme.of(context).colorScheme.secondary)),
            ]),
          ),
          ...widget.cards.map((card) {
            if (card.isImage) {
              final source = card.url.isNotEmpty ? card.url : card.path;
              if (source.startsWith('data:')) {
                try {
                  return GestureDetector(
                    onTap: () => showDialog<void>(
                      context: context,
                      builder: (_) => Dialog(
                        child: InteractiveViewer(
                            child: Image.memory(
                                base64Decode(source.split(',').last),
                                fit: BoxFit.contain)),
                      ),
                    ),
                    child: Padding(
                      padding: const EdgeInsets.only(top: 8),
                      child: Image.memory(base64Decode(source.split(',').last),
                          height: 180, fit: BoxFit.contain),
                    ),
                  );
                } catch (_) {}
              }
              if (card.isFile &&
                  widget.sessionId != null &&
                  widget.sessionId!.isNotEmpty) {
                return FutureBuilder<Uint8List>(
                  future: _futureFor(card.path),
                  builder: (_, snapshot) => Padding(
                    padding: const EdgeInsets.only(top: 8),
                    child: snapshot.hasData
                        ? Image.memory(snapshot.data!,
                            height: 180, fit: BoxFit.contain)
                        : snapshot.hasError
                            ? const Icon(Icons.broken_image_outlined)
                            : const SizedBox(
                                height: 120,
                                child:
                                    Center(child: CircularProgressIndicator())),
                  ),
                );
              }
              final uri = Uri.tryParse(source);
              if (uri != null && source.startsWith('http')) {
                return GestureDetector(
                  onTap: () => showDialog<void>(
                    context: context,
                    builder: (_) => Dialog(
                      child: InteractiveViewer(
                          child: Image.network(source,
                              fit: BoxFit.contain,
                              headers: widget.api.headersFor(uri))),
                    ),
                  ),
                  child: Padding(
                    padding: const EdgeInsets.only(top: 8),
                    child: Image.network(source,
                        height: 180,
                        fit: BoxFit.contain,
                        headers: widget.api.headersFor(uri),
                        errorBuilder: (_, __, ___) =>
                            const Icon(Icons.broken_image_outlined)),
                  ),
                );
              }
            }
            if (card.isAudio) {
              // 深度听书交付的是 MP3：必须给一个「播」入口。以前这类卡片落到下面
              // 的通用 file 卡片（无 onTap），等于把交付的音频变成死卡。
              final audioTitle =
                  card.title.isEmpty ? card.path.split('/').last : card.title;
              return Card(
                margin: const EdgeInsets.only(top: 8),
                child: ListTile(
                  leading: const Icon(Icons.graphic_eq_rounded),
                  title: Text(audioTitle),
                  subtitle: const Text('音频文件 · 点击播放'),
                  trailing: const Icon(Icons.play_circle_outline_rounded),
                  onTap: () => Navigator.of(context).push(MaterialPageRoute(
                    builder: (_) => AudioPreviewScreen(
                      api: widget.api,
                      sessionId: widget.sessionId ?? '',
                      path: card.path,
                      title: audioTitle,
                    ),
                  )),
                ),
              );
            }
            return Card(
              margin: const EdgeInsets.only(top: 8),
              child: ListTile(
                leading: Icon(card.isVideo
                    ? Icons.movie_outlined
                    : card.isPpt
                        ? Icons.slideshow_outlined
                        : Icons.insert_drive_file_outlined),
                title: Text(card.title.isEmpty
                    ? card.path.split('/').last
                    : card.title),
                subtitle: Text(card.isVideo
                    ? '视频文件'
                    : card.isPpt
                        ? 'PPT 文件'
                        : '已交付文件'),
                trailing: card.isVideo || card.isPpt
                    ? const Icon(Icons.chevron_right_rounded)
                    : null,
                onTap: card.isVideo
                    ? () => Navigator.of(context).push(MaterialPageRoute(
                          builder: (_) => VideoPreviewScreen(
                              api: widget.api,
                              sessionId: widget.sessionId ?? '',
                              path: card.path,
                              title: card.title),
                        ))
                    : card.isPpt && widget.sessionId != null
                        ? () => Navigator.of(context).push(MaterialPageRoute(
                              builder: (_) => PptPreviewScreen(
                                  api: widget.workspaceApi,
                                  sessionId: widget.sessionId!,
                                  deckPath: card.path),
                            ))
                        : null,
              ),
            );
          }).toList(),
        ],
      );
}

