# 语音合成（TTS）配置

Ethan 的两个媒体技能——`article-to-video`（文章转视频）和 `book-audio-digest`（深度听书）——
需要把文字念出来。配音后端是**可配置**的：

| 后端 | 说明 | 依赖 |
| --- | --- | --- |
| `edge-tts`（默认） | 微软 Edge 在线语音，装完即用 | 首次运行自动装 `edge-tts` |
| `ethan-tts` | 本机跑的 [ethan-tts](https://github.com/llm011/ethan-tts)（Qwen3-TTS） | 需要自己安装，仅 Apple Silicon |

**媒体技能默认就是 `edge-tts`，不配置也能用（需要网络，首次可能安装依赖）。** 只有想用本机音色（更自然、可克隆、不联网）时才需要改配置。

---

> 外部 ethan-tts 的 setup/doctor、平台、模型体积和时延属于既有接入说明，本次仅核对主仓 wrapper 与双端接口，未联网验证外部 CLI 版本或性能。

## 快速开始：切到本地 ethan-tts

### 1. 先装好 ethan-tts

Ethan 不打包它；可单独安装或通过语音设置的一键配置安装（仓库：[llm011/ethan-tts](https://github.com/llm011/ethan-tts)）：

```bash
uv tool install --python 3.12 ethan-tts
ethan-tts setup                                  # 检查环境，并询问是否下载默认模型（约 1.6 GB）
```

`ethan-tts setup` 会检查平台、Python 和依赖，然后**问你要不要下模型**——不会偷偷下 1.6 GB；
非交互环境（agent、CI、管道）默认跳过，不会挂住等输入。想直接下就加 `--download`。

> 从源码改造 / 调试时改用：`git clone` 后
> `uv tool install --python 3.12 --editable .`，再跑一次 `ethan-tts setup`。

装完想确认没问题，可以跑自检：

```bash
ethan-tts doctor        # 只读检查，坏在哪一环就告诉你该敲什么修
```

装完确认命令可用，并看一眼有哪些音色：

```bash
ethan-tts status --json     # server_running 应为 true（没有会自动拉起）
ethan-tts voices list       # 记下想用的音色 id 或名称
```

输出大概长这样（`id` 那一列就是配置里要填的值）：

```
preset:Vivian     薇薇安     custom   中文女声，清晰自然
preset:Serena     塞琳娜     custom   中文女声，温和流畅
preset:Uncle_Fu   傅叔叔     custom   中文男声，沉稳
voice:f3ea7d52…   老凌的声音  clone    我的声音
```

### 2. 改 `~/.ethan/config.yaml`

在文件里加一个顶层 `tts:` 段（没有就新建，注意顶格写、不要缩进到别的段下面）：

```yaml
tts:
  backend: ethan-tts
  voice: preset:Vivian
```

保存即可，**下次合成自动生效**，不用重启服务。

> `ETHAN_DATA_DIR` 环境变量生效时，配置文件在 `$ETHAN_DATA_DIR/config.yaml`。

### 3. 验证

```bash
cd ~/.ethan/skills/book-audio-digest/scripts
python3 audio_pipeline.py validate --manifest /path/to/manifest.json
```

输出里的 `tts` 字段会告诉你实际会用哪个后端、哪个音色、配置来自哪里：

```json
"tts": {"backend": "ethan-tts", "voice": "ethan-tts（preset:Vivian）", "source": "config"}
```

`source` 的含义：

| 值 | 来自 |
| --- | --- |
| `argument` | 命令行 `--backend` |
| `manifest` | manifest 里的 `voice.backend` |
| `config` | `~/.ethan/config.yaml` 的 `tts.backend` |
| `env` | 环境变量 `ETHAN_TTS_BACKEND` |
| `default` | 没配，用的默认 `edge-tts` |

---

## 配置项全表

`~/.ethan/config.yaml` 顶层 `tts:` 段：

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `backend` | `edge-tts` | `edge-tts` 或 `ethan-tts` |
| `voice` | 空（媒体共享后端回退 preset:Vivian） | ethan-tts 后端的音色，id 或名称都行（见 `ethan-tts voices list`） |
| `instruct` | 空 | ethan-tts 后端的语气指令，如「轻快一点」「沉稳一些」 |
| `base_url` | 空 | ethan-tts 服务地址，空=用 CLI 默认 `127.0.0.1:8765`；连远端实例时才需要 |
| `command` | 空 | ethan-tts 可执行文件路径，空=用 PATH 里的 `ethan-tts` |
| `timeout_sec` | `0` | 单次合成超时秒数，`0`=共享媒体后端默认 600 秒；长文本可调大 |
| `rate` | 空 | 默认语速，`+N%` / `-N%` 写法（如 `+10%`）。空=`跟随 manifest`。**配了会覆盖 manifest 的 `voice.rate`** |
| `autostart` | `true` | 服务没跑时是否让 CLI 自动在后台拉起 |

```yaml
# 完整示例：本地后端 + 指定音色 + 语气 + 语速 + 放宽超时
tts:
  backend: ethan-tts
  voice: 老凌的声音
  instruct: 语速平稳，像在讲一件有意思的事
  rate: +10%
  timeout_sec: 600
  autostart: true
```

### 语速

`rate` 用 `+N%` / `-N%` 写法，两个后端都认：

- `edge-tts`：直接传给在线服务
- `ethan-tts`：换算成保音高的倍率（`+10%` → `1.1×`），底层走 ffmpeg `atempo`

**优先级：`--rate` > `config.yaml` 的 `tts.rate` > manifest 的 `voice.rate` > `+0%`**

`config.yaml` 优先于 manifest 是刻意的：定时任务每次由模型生成 manifest，几乎总会
写上一句 `"rate": "-5%"`。如果让 manifest 优先，你在配置里设的语速会被静默吃掉。

想给**单次任务**换语速，用命令行参数压过全局配置：

```bash
python3 ~/.ethan/skills/book-audio-digest/scripts/audio_pipeline.py run \
  --manifest manifest.json --output-dir out --rate +20%
```

---

## 三种临时切换方式

不想改配置文件时，这几种优先级更高（从高到低）：

**1. 命令行参数**（只影响这一次）

```bash
python3 ~/.ethan/skills/book-audio-digest/scripts/audio_pipeline.py run \
  --manifest manifest.json --output-dir out --backend ethan-tts
```

**2. manifest 里指定**（只影响这一个项目）

```json
{
  "title": "我的视频",
  "voice": {
    "backend": "ethan-tts",
    "ethan_voice": "preset:Serena",
    "rate": "+5%"
  },
  "scenes": [...]
}
```

**3. 环境变量**（只影响当前 shell）

```bash
ETHAN_TTS_BACKEND=ethan-tts ETHAN_TTS_VOICE=preset:Serena \
  python3 ~/.ethan/skills/book-audio-digest/scripts/audio_pipeline.py run ...
```

可用的环境变量：`ETHAN_TTS_BACKEND`、`ETHAN_TTS_VOICE`、`ETHAN_TTS_URL`、
`ETHAN_TTS_COMMAND`、`ETHAN_TTS_TIMEOUT_SEC`、`ETHAN_TTS_AUTOSTART`。

完整优先级：`--backend` > manifest `voice.backend` > `config.yaml` > 环境变量 > 默认 `edge-tts`。

> `edge` / `ethan` 这类简写仍可用（大小写、下划线都容忍），但**回显和落盘一律用规范名** `edge-tts` / `ethan-tts`。

---

## 语速和音色参数怎么对应

两个后端的参数不完全一样：

| 参数 | edge-tts | ethan-tts |
| --- | --- | --- |
| `voice.name` | 在线音色名（如 `zh-CN-YunxiNeural`） | **不生效**，用 `ethan_voice` |
| `voice.rate` | 直接传给服务（`+10%`） | 换算成保音高的语速倍率（`+10%` → `1.1×`） |
| `voice.volume` | 生效（`+0%`） | 不生效 |
| `voice.pitch` | 生效（`+0Hz`） | 不生效 |
| `voice.instruct` | 忽略 | 生效，语气指令 |

所以从 edge 切到 ethan 时，`rate` 可以直接沿用，`volume`/`pitch` 会被忽略（不会报错）。
ethan 想调整音色质感，用 `instruct` 或换一个 `voice`。

---

## 两个后端的差异

| | edge-tts | ethan-tts |
| --- | --- | --- |
| 运行位置 | 在线服务 | 本机推理 |
| 音频格式 | MP3 24kHz 单声道 | WAV 24kHz 单声道 |
| 字幕时间轴 | 真实词级边界，精确 | 按句比例分配 + 静音检测校正 |
| 断网可用 | 否 | 是 |
| 平台 | 任意 | 仅 Apple Silicon（MLX） |
| 内存 | 无 | 常驻后 Metal 活跃约 1.8 GB |

**字幕精度说明**：ethan-tts 不返回词级时间戳，所以字幕边界是按句子字数比例估算，
再用 `ffmpeg` 的静音检测对齐到真实停顿。实测偏差在几十毫秒量级；
如果某段没有明显停顿（语速很平），会退化成纯比例分配，偏差可能到一两百毫秒——
但字幕文本始终完整、不重叠、不越界。

**缓存是分开的**：缓存键包含后端签名，切到 ethan 不会误用 edge 的旧音频，
切回 edge 也能命中原来那份，不用重新合成。

---

## 常见问题

**报「找不到命令 'ethan-tts'」**

说明配置写了 `backend: ethan-tts` 但本机没装。要么按上面第 1 步安装，要么把配置改回 `edge-tts`：

```yaml
tts:
  backend: edge-tts
```

**合成很慢 / 超时**

本地模型首次调用要加载权重。**首次运行**还要编译 Metal 内核 + 预热磁盘，实测可能到 30–40 秒（一次性，之后不再出现）；**之后**的冷启动约 6 秒，热态 3–5 秒合成 6 秒音频。确认服务在跑：

```bash
ethan-tts status
```

首次跑完一轮后模型常驻内存（Metal 活跃内存约 1.8 GB），后续就快了。长文本可以调大超时：

```yaml
tts:
  backend: ethan-tts
  timeout_sec: 900
```

**字幕整体偏早或偏晚**

该段可能没有明显句间停顿。把长句拆成几个短句（多加句号），静音检测就有落点可对齐。

**想临时切回在线**

`--backend edge-tts`，或把 `tts.backend` 改成 `edge-tts`，或在 config/manifest 未指定 backend 时临时 `ETHAN_TTS_BACKEND=edge-tts`（环境变量不能覆盖配置文件）。

**改了配置没生效**

先看 `validate` 输出里的 `tts.source` 字段：
- 如果显示 `manifest`，说明 manifest 里写了 `voice.backend`，它的优先级高于 config.yaml；
- 如果显示 `argument`，说明命令行带了 `--backend`。

---

## 阅读模式朗读

此入口与媒体技能的 backend 选择分开：`/api/tts/speak` 始终代理 ethan-tts，不因 `tts.backend=edge-tts` 改为在线。请求文本 1–8000 字符，需 API token；音色优先 request.voice，再 tts.voice，再服务默认。路由读取 command/base_url/voice，不使用媒体侧 rate/instruct/timeout/autostart；当前仍会尝试拉起 CLI。可配置 base_url 指向远端，因此“本地”隐私保证以默认回环地址为前提。返回流式 WAV（含 PCM16），不是裸 PCM HTTP body。

语音管理另有鉴权的 `/api/tts/backends`、`/setup`、`/setup/status`、`/select`：一键配置先预检再安装/下载，选择本地后端先验证可用才保存；这些不是普通朗读按钮的隐式安装动作。

阅读模式右上角有朗读按钮（🔊）。Web/Desktop 点了会**流式**念出来：边生成边播，不用等整段合成完。

- **读什么**：正文里有选中就读选中那段，没选中读全篇。卡片（图片/文件/A2UI）不念。
- **首包延迟**：服务已常驻时约 **0.4 秒**出声。
- **首次使用**：服务没跑时会自动拉起并加载模型，实测约 **6–10 秒**，界面上会显示
  「正在启动本地语音」的提示，不会让你以为按钮坏了。
- **控制**：点一次开始/暂停，再点继续；旁边的停止按钮随时中止。

底层链路是 `POST /api/tts/speak`：ethan 后端确认服务在线后，直连本机 ethan-tts 的
`/api/tts/stream`，把 PCM 逐块转发给浏览器，前端用 Web Audio 边收边播。

> **为什么不经过 `ethan-tts say --stream`？** 那个 CLI 命令内部是「整段读完再落盘」，
> 不往 stdout 吐音频，拿它做流式代理只会等到全部合成完（实测直接 120 秒超时）。
> 所以这条链路绕开 CLI，直连服务的 HTTP 接口。

**跟读高亮是估算的。** ethan-tts 的流式接口不返回词级时间戳，所以当前句是按
「已播时长 × 句子字数占比」推出来的：正文按句末标点切段，播到第 N 段高亮第 N 段。
句间停顿均匀时对得挺准；连续长句、没有停顿的段落会偏，实测在一两百毫秒量级。
要精确得等 TTS 侧返回时间轴。

**没装 ethan-tts 时**：按钮置灰，tooltip 提示「本机未安装 ethan-tts，无法朗读」。
不会偷偷回退到在线 TTS —— 朗读是本地功能，回退会把正文发给第三方服务。

---

## 相关文件

| 用途 | 路径 |
| --- | --- |
| 共享实现（技能） | `ethan/defaults/skills/_shared/tts_backend.py` |
| 技能内说明 | `ethan/defaults/skills/article-to-video/references/tts-backends.md` |
| 配置模型 | `ethan/core/config.py` 的 `TtsConfig` |
| 阅读模式朗读路由 | `ethan/interface/routers/tts.py` |
| 朗读前端 hook | `web/hooks/use-speaking.ts`、`desktop/src/hooks/use-speaking.ts` |
| 测试 | `tests/test_tts_backend.py`、`tests/test_tts_router.py` |
