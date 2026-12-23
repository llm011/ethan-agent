# 浏览器控制 · 扩展内核(CDP / AX)

本文聚焦 Chrome 扩展侧的内核实现:Service Worker 如何保活、CDP 连接如何按标签页缓存、可访问性树快照如何生成、ref 句柄的生命周期、以及 page-controller 各动作背后的 Chrome DevTools Protocol 调用。

相关代码：`browser-extension/src/offscreen/offscreen.ts`，以及 `src/background/{index,cdp-client,ax-snapshot,ref-store,page-controller,session-store}.ts`。RPC、AX、page-controller、session-store 已按职责拆到同名子目录，顶层文件保留兼容导出。

> 内核源于早期移植，但当前已加入 offscreen、selector/输入兼容、网络捕获、overlay、搜索和阅读能力。旧计划仅作 [历史记录](../browser-control-plan.md)，不能将其“只改传输层”当成当前模块边界。

---

## 1. MV3 与 offscreen 连接生命周期

当前 WS 在 **offscreen document** 中，不由 SW 持有。`background/index.ts` 创建 `offscreen.html`（reason 为 WEB_RTC），推送 serverUrl/token/clientName/instanceId 配置，处理 offscreen 转来的 RPC。offscreen 无 storage API，向 SW 请求配置。

`offscreen/offscreen.ts` 在 auth_ok 后每 15 秒 ping；10 秒未收到 pong 则主动关闭重连；重连基准 1 秒、上限 30 秒，鉴权后稳定 5 秒才重置退避。SW 每 0.5 分钟 alarm 确保 offscreen 存在。此机制不保证浏览器/扩展退出后不断线，也不保证 SW 运行态永不丢失。

popup 状态查询/手动重连经 SW 转发。serverUrl/token 变化触发 offscreen 重连；仅修改名称不在 offscreen 的变化比较内，必要时手动 reconnect。协议与诊断字段见 [传输层](transport-protocol.md)。

本次文档核对不启动真实浏览器；长期断连、调试 attach 与原生页面兼容仍需在独立测试浏览器验证。

---

## 2. CDP 连接:按标签页缓存 attach

`cdp-client.ts` 用 `chrome.debugger` 作为 CDP 通道。每次页面操作都重新 `attach`/`detach` 会导致 Chrome 顶部反复闪烁"正在调试此浏览器"横幅,体验很差。因此采用**按 tabId 缓存 `CdpClient` 实例**:

```mermaid
flowchart LR
    Op["page-controller 某动作"] --> With["withCdpClient(tabId, fn)"]
    With --> Get["getCdpClient(tabId)<br/>(从 Map 取或新建)"]
    Get --> Att{"已 attached?"}
    Att -->|是| Run["fn(client)"]
    Att -->|否| Attach["chrome.debugger.attach(tabId, '1.3')"]
    Attach --> Run
    Run --> Send["client.send(CDP method, params)"]

    TabClosed["chrome.tabs.onRemoved"] --> Release["releaseCdpClient(tabId)<br/>detach + 移除"]
    Detached["chrome.debugger.onDetach"] --> Mark["markDetached(tabId)"]
```

要点:

- **CDP 协议版本固定 `'1.3'`**。
- **attach 去重**:`attach()` 用一个 `attaching: Promise` 字段防止并发重复 attach;若 Chrome 返回 `Another debugger is already attached`,视为已就绪。
- **send 异常感知**:`send()` 若遇 `Debugger is not attached`,标记 `markDetached()` 以便下次重新 attach。
- **生命周期联动**:`chrome.tabs.onRemoved` 触发 `releaseCdpClient(tabId)`(detach + 从 Map 移除);`chrome.debugger.onDetach`(如用户手动停止调试)触发 `markDetached`。
- 失败统一包装为 `BrowserExtensionRpcError(browserPageOperationFailed, message)`。

---

## 3. 可访问性树快照(AX Snapshot)

`ax-snapshot.ts` 是结构化页面理解的核心:把 Chrome 的可访问性树转成"带 ref 句柄的、可供模型阅读的精简结构"。这正是 `agent-browser` 风格操作的基础——模型不直接看 HTML,而是看一棵语义化的、每个可交互元素都带稳定 `ref` 的树。

### 生成流程

```mermaid
flowchart TD
    A["pages.snapshot(params)"] --> B["CDP: 取 AX 全树 + DOM 信息"]
    B --> C["按 selector 限定子树<br/>(可选, DOM.querySelector + describeNode)"]
    C --> D["遍历 AX 节点:<br/>提取 role / name / backendNodeId"]
    D --> E{"shouldRender(node)?"}
    E -->|interactive 模式| F["仅保留交互角色节点"]
    E -->|compact 模式| G["压缩空结构节点"]
    F --> H["分配 ref: e1, e2, …"]
    G --> H
    H --> I["可选: cursor 模式补充<br/>cursor:pointer / onclick / tabindex 元素"]
    I --> J["按 depth 限制渲染深度"]
    J --> K["渲染为 text 或 json:<br/>[role] name (href) …"]
    K --> L["refs map: ref → {role, name, nth, backendNodeId, frameId}"]
```

### 关键参数(由模型决定,工具层给出推荐默认)

| 参数 | 作用 |
|---|---|
| `interactive` | 只保留交互元素(按钮、链接、输入框等)。推荐默认开启,显著缩小输出 |
| `compact` | 压缩仅起结构作用的空节点 |
| `depth` | 限制渲染树深度;超过深度的子树不再展开 |
| `selector` | 用 CSS 选择器限定到某个 DOM 子树(`DOM.querySelector` → `describeNode` 取 backendNodeId 作为子树根) |
| `cursor` | 补充 `cursor:pointer` / 带 `onclick` / 带 `tabindex` 但 AX 角色不显著的可点击元素 |
| `urls` | 在链接节点上附带 `href` |
| `format` | `text`(适合模型阅读)或 `json`(适合程序解析) |

内部常量（`ax-snapshot/constants.ts`）：节点名最长截断到 `MAX_NAME_LENGTH = 100` 字符;空页面返回 `(empty page)`,交互模式空结果返回 `(no interactive elements)`。

> **服务端输出**：完整 snapshot 落 `/tmp/ethan-snapshots`，首段目标 10,000 字符，后续 `browser_page(action="snapshot_read", path=..., offset=...)` 按字符偏移续读（`browser_output.py`），不是 30k 截断丢弃。工具 `no_compress=True` 保留 ID/ref。详见 [会话/并发/安全](session-security.md)。

---

## 4. ref 句柄的生命周期

`ref-store.ts` 维护"每个 tab 的最近一次 snapshot 产出的 ref 表"。

```mermaid
flowchart LR
    Snap["snapshot(tab)"] --> Reset["refStore.reset(tabId, refs)<br/>覆盖该 tab 的旧 ref 表"]
    Reset --> Map["Map&lt;tabId, Map&lt;ref, entry&gt;&gt;"]
    Action["click/fill/get(ref)"] --> GetRef["refStore.get(tabId, ref)"]
    GetRef --> Resolve["resolveRef: backendNodeId →<br/>scrollIntoView + getBoxModel + resolveNode"]
    Resolve --> Center["算中心点坐标 + 命中遮挡检测"]
```

生命周期规则:

- 每次 snapshot 用 `reset(tabId, refs)` **整表覆盖**该 tab 的旧 ref。ref 形如 `e1`、`e2`(查询时归一化:去前导 `@`、trim)。
- 每个 ref entry 记录 `role`、`name`、`nth`、`backendNodeId`、`frameId`。**`backendNodeId` 是真正用于 CDP 定位元素的稳定句柄**。
- **ref 仅对"最近一次该 tab 的 snapshot 上下文"可靠**。页面导航或刷新后,旧 `backendNodeId` 失效,`resolveRef` 会抛 `page_ref_not_found`(4109)。此时必须重新 snapshot。这是该子系统最重要的使用约束。

`resolveRef` 的解析过程(`page-controller.ts`):

1. 从 refStore 取 entry,校验 `backendNodeId` 存在,否则抛 4109。
2. `DOM.scrollIntoViewIfNeeded` 把元素滚入视口。
3. 并行 `DOM.getBoxModel`(取盒模型四角坐标)+ `DOM.resolveNode`(取 JS 对象句柄 `objectId`)。
4. 由盒模型算出元素中心点 `center` 与外接 `box`。
5. 交互类动作(如 click)额外做**遮挡检测** `assertClickPointNotCovered`:用 `Runtime.callFunctionOn` 在页面里 `document.elementFromPoint(x,y)`,确认中心点命中的就是目标元素(或其包含关系),避免点到覆盖在上面的遮罩/弹层。

---

## 5. page-controller:各动作的 CDP 实现

`page-controller.ts` 把每个 `pages.*` 动作落到具体 CDP 调用上。所有动作**默认作用于该 session 的 active tab**(`sessionStore.getActiveTab(sessionId)` 实时获取),并通过 `withCdpClient(activeTabId, …)` 拿到缓存的 CDP 连接。

| 动作 | 关键 CDP / 实现 |
|---|---|
| `snapshot` | `Accessibility.*` + `DOM.*` 构树,`refStore.reset` 后返回 `{snapshot, refs}` |
| `click` / `hover` | `resolveRef`(含遮挡检测) → `Input.dispatchMouseEvent`(move/press/release) |
| `fill` / `type` | `resolveRef` → 聚焦并设选区(`fill` 全选后替换、`type` 光标移末尾追加) → `Input.insertText` 经 CDP 注入文本。**走浏览器真实输入管线**,触发带 `inputType` 的 `beforeinput`/`input`(InputEvent),CodeMirror 6 / Lexical / ProseMirror / React 受控组件都能识别;不再用 `el.value=` / `el.textContent=` 直接改 DOM——那些框架自维护内部 model,直接改 DOM 会被下一次 render 覆盖或读不到,表现为「框里看着有字、内部为空、发送出去是空」。`fill('')` 清空走一次 `Input.dispatchKeyEvent`(Delete) |
| `select` | `resolveRef` → `Runtime.callFunctionOn` 设置 `<select>` 的 value 并派发 change |
| `scroll_into_view` | `resolveRef`(内部已 `DOM.scrollIntoViewIfNeeded`) |
| `press` | `Input.dispatchKeyEvent`(keyDown + keyUp),按 `key` 字段 |
| `scroll` | 按 `direction` + `pixels` 派发滚轮/滚动 |
| `mouse` | 坐标级:`move` / `down` / `up` / `wheel` → `Input.dispatchMouseEvent`(viewport CSS 像素,非屏幕绝对坐标) |
| `get` | `title`/`url` 取页面信息;`text`/`value`/`html`/`box` 经 `resolveRef` + `Runtime.callFunctionOn` 读取 |
| `screenshot` | `Page.captureScreenshot`,`fromSurface:true`;默认 webp（`page-controller/constants.ts`），支持 format/quality；数据位于返回的 screenshot 对象，Python 解码落盘 |
| `wait` | 按 `ms` 定时,或 `waitForLoadState` 等待 `domcontentloaded` 等加载状态 |
| `eval` | `Runtime.evaluate` 执行任意页面 JS,`returnByValue` 取结果(高权限,见安全文档) |

坐标系约定:所有鼠标坐标是 **viewport CSS 像素**,不是屏幕绝对坐标。这与 snapshot 返回的 box/center 一致。

---

## 6. session-store:浏览器状态的唯一真源

`session-store.ts` 是整个子系统里**唯一持有权威浏览器状态**的地方。它把抽象的"session"落到具体的 **Chrome TabGroup** 上:

- **session = 一个 Chrome TabGroup**。`createSession` 把目标 tab 用 `chrome.tabGroups` 归组,组标题由 session 标题或 sessionId 前缀生成。
- 维护 `sessionId → {groupId, title, tabs[]}` 的映射;每个 tab 记录 `tabId`、`windowId`、`groupId`、`url`、`title`、`active`。
- `attachCurrent` 接管当前 active tab 并归入新 session;`attach` 把已有 tab 纳入指定 session。
- `getActiveTab(sessionId)` 返回该 session 当前活动 tab——page-controller 的所有页面操作都以它为目标。
- `handleTabRemoved(tabId)`(由 `chrome.tabs.onRemoved` 触发)清理 session 内被关闭的 tab。
- `openTab` **按规范化 URL 幂等去重**:`tabs.open` 本身不幂等,上游(agent/MCP)在超时/断连等「假失败」后会重试同一个 open,而第一个 tab 往往已经建好——不去重就每重试一次多开一个(用户遇到的「同一地址打开两三次」)。所以开之前先在本 session 的 tab 里按规范化 URL(去末尾斜杠、丢 hash、小写 scheme+host,见 `utils.normalizeUrlForDedup`)找有没有同一页,有就复用并激活它、返回 `reused:true`,不再新建。

> 扩展以实际 Chrome 状态维护 session；服务端不镜像 tab/page，但持有运行态绑定、授权和锁。服务重启会丢失这些状态，探针可重新绑定，却不是持久安全隔离；SW 的 ref/CDP 缓存也不能保证跨重启保留。见 [会话/并发/安全](session-security.md)。

### 6.1 `tabs.organize`:与 session 解耦的 tab 整理

`sessions.*` 管的是「一个 session 一个 TabGroup」,而日常整理 tab(关掉一批、把若干 tab 分进命名组、解散组)跟 session 无关。`tabs.organize` 专做后者,并且**完全不带 session 参数**——它只碰调用方在 `ops` 里点名的 tab:

| op | 语义 |
|---|---|
| `close` | 关掉 `tabs`;已消失的 tab 记入 `skipped`,不报错(已是目标状态) |
| `group` | 把 `tabs` 收进 `title` 指定的组;`groupId` 有就直接用,否则按 title 复用已有组,都没有则新建 |
| `ungroup` | 把 `tabs` 移出所在组 |
| `ungroup_all` | 按 `groupId` 或 `title` 整组解散 |
| `rest` | 让 `tabs` 休息(见 6.2);显式点名,不受「今天打开的」限制 |
| `rest_group` | 按 `groupId` 或 `title` 整组休息;同样是显式点名 |
| `rest_auto` | 整组里「按时间该休息的」才休息,受 `restMode` 与 popup 开关约束 |

`organize` 建的组**不加** `Ethan · ` 前缀(那是 session 管的组),也不写进 session 账本;关掉 tab 后调 `handleTabRemoved` 让 session 账本自愈。

**整理后自动折叠(默认)**:`params.collapse` 控制本次涉及的 TabGroup 是否折叠。

- `'auto'`(默认,不传即此值):折叠所有本次涉及的组,但**跳过包含当前活跃 tab 的组**——折叠用户正在用的那一组会把它当场收起来,打断操作。跳过的组 id 记入 `applied.collapseSkipped`。
- `'none'` / `false`:完全不折叠。
- `true`:强制全折,包括活跃组。
- `'true'` / `'false'`(带引号的字符串):等价于布尔 —— 工具的 schema 同时声明了 `string` 类型,按 schema 去掉引号的客户端可能发字符串形式,这里归一成布尔而不是报非法参数。

`applied.collapsed` 是实际折叠成功的组 id 列表。折叠用 `chrome.tabGroups.update(groupId, {collapsed: true})`;组在此期间被用户删掉时静默跳过(既不记 collapsed 也不记 failed)。`chrome.tabGroups.query` 整体失败(API 不可用)时,本次涉及的组全部记入 `applied.collapseFailed`,避免调用方误以为「都折好了」。

### 6.2 tab「休息」(discard):不占内存但留在标签栏

「休息」= `chrome.tabs.discard(tabId)`(Chrome 54+)。渲染进程被卸载、内存释放,但 tab **仍在标签栏里,标题和分组都保留**;用户点开时 Chrome 按原 URL 重新加载。不需要新权限(`tabs` 已声明),也不会 discard 活跃 tab 或已 discard 的 tab。

代价是**页面状态会丢**:填到一半的表单、滚动位置、SPA 的登录态、暂停中的视频。因为代价不可逆而收益只是省内存,`tab-rest.ts` 里所有判据都朝「更保守」偏——拿不准就不动。判据写成纯函数便于单测钉住(判错一次就是用户丢数据)。

**保护名单**(`decideRest`,`tab-rest.ts`)按顺序判定,命中即不休息并记入 `applied.rest.restSkipped`:

| 原因码 | 含义 |
|---|---|
| `already-discarded` | 已经在休息状态 |
| `active-tab` | 用户正在看的那个(会当场触发重新加载) |
| `audible` | 正在出声(可能在放视频或开会) |
| `pinned` | 用户手动固定了 |
| `auto-discard-disabled` | tab 自己的 `autoDiscardable === false` |
| `live-session-tab` | 正被 Ethan session 账本或 CDP 占用(会被打断) |

`live-session-tab` 取 session 的 tab 时要**同时按 `groupId` 和 `windowId`** 查(和 `store-core.ts` 里 `findSessionByGroup` 的键一致)。Chrome 允许两个窗口各有一个同 id 的组,只按 `groupId` 查会把另一个窗口里用户的普通组也算进来,那个组就永远休息不了、还报「正被会话使用」。
| `protected-url` | `chrome://`/`about:`/`devtools://` 等内部页、`file://`、localhost |
| `opened-today` | 时间判据(仅自动模式) |

`protected-url` 里判 localhost 用的是 `URL().hostname` 精确比对而不是前缀匹配 —— 前缀匹配会把 `https://localhost.example.com` 这种正常公网域名也算进去(方向虽然保守,但会让一个正常网站永远不休息)。

**时间判据**:Chrome **不暴露** tab 的打开时间(`tab.lastAccessed` 是「最近一次被访问」,一个昨天开、今天点过一下的 tab 会被它报成今天),所以扩展自己维护一份账本(`tab-open-times.ts`,`chrome.storage.local` 的 `tabOpenTimes` 键):

- `chrome.tabs.onCreated` 记下打开时间,`onRemoved` 清掉;
- 记完**立刻 flush** 落盘,不等那 500ms 防抖 —— SW 空闲后会被回收,定时器跟着消失,这条记录就丢了。丢一条 `onCreated` 记录的后果不只是少一条数据:那个 tab 之后再也轮不到自动休息;
- tab id 只在浏览器会话内唯一,重启后会重置 —— 所以 service worker 每次启动都调 `reconcileOpenTimes(当前真实 tab)` 裁一遍账本(只删已消失的 id);
- **不给没记录的存量 tab 补时间**。补出来的只能是「现在」,而「没记录」不代表刚打开(可能记录还没落盘 SW 就被回收,也可能只是这一版装上之前就开着)。补成「现在」会让这个 tab 每次 SW 重启都重新变成「今天打开的」,于是永远轮不到自动休息;
- **不用 `tab.lastAccessed` 兜底**。它是「最近访问」,而且拿不到用户交互的后台 tab 长时间不刷新,所以它**偏旧** —— 昨天开着、正在填表的 tab 报的仍是昨天,会被判成「昨天的」而 discard,草稿就没了。方向正好相反,不能当打开时间用。没有记录就留空,判据按「今天」处理(不动);
- 读账本失败**不缓存空表**:一次瞬时失败把 cache 钉成空的,本次会话后续查询都会报「没有记录」(安全),但此时若有写操作就会把空表覆盖回 storage,把真实记录冲掉。所以失败只让这一次调用拿到空表。

**时间判据只在自动模式生效**,用独立的 `enforceRecency` 布尔量控制,而不是把 `startOfToday` 压成哨兵值:那种写法会被 `openedAt === undefined` 那条早退绕过(没有记录时照样判成「今天」),显式点名就失效了。所以 `rest`/`rest_group`(用户说了算)传 `enforceRecency: false`,今天打开的也能休息;`rest_auto` 传 `true`。

**开关与定时**:按时间自动休息默认开启,popup 里「旧标签自动休息」可关(`chrome.storage.local` 的 `autoRestTabs`,默认 `true`,显式 `false` 才关)。background 里有一个每 30 分钟的 `ethan-browser-auto-rest` alarm(`AUTO_REST_INTERVAL_MINUTES`)调用 `autoRestIdleTabs()`,扫描全部 tab、按同一套 `decideRest` + `enforceRecency` 判据休息,只 rest 不关闭/分组/折叠;首次创建 alarm 时会立即跑一轮。`organizeTabs` 的 dispatch 在调用方没传 `restMode` 时读这个开关,注入 `'yesterday'`(开)或 `'off'`(关);工具侧显式传的 `rest_mode` 优先,可逐次覆盖。`restMode: 'off'` 只拦 `rest_auto`,`rest`/`rest_group` 是显式指令,不受开关影响。

结果按 `applied.rest.rested` / `restSkipped`(带中文原因) / `restFailed` 三桶上报。另外一个坑:进 `restTabs` 时要先拿到 CDP 占用集合,拿不到就**整批放弃**并把所有 tab 记入 `restFailed` —— 不能猜一个空集合继续动手,那可能把挂着调试器的 tab 给 discard 了。

## 7. Tab 搜索命令面板(不依赖 ethan)

页面里按快捷键弹出的 tab 搜索浮层。**关键性质:这条链路完全不经过 ethan 的 WebSocket** —— 只要扩展装着,无论 ethan 是否在运行、端口是否改动、系统代理是否拦了 `ws://localhost`,tab 搜索都能用。tab 数据和匹配都在扩展侧。

**为什么匹配不在 Python 侧**:早期 `browser_tab(action='find_tab')` 是把 `tabs.userList` 的全量 tab 拉回 Python,再在那边做 `target in url` 的子串匹配。那是把**数据搬到计算处**,而不是把计算搬到数据处:用户开几百个 tab 时每次搜索都要传一遍全量列表,而插件本来就有 `chrome.tabs` / `chrome.tabGroups`。现在 Python 只发关键词、只收命中的几条。

**两层快捷键**(Chrome 的限制决定的,不是设计选择):

- **扩展层**:`chrome.commands` 的 `open-tab-palette`(默认 `Cmd/Ctrl+Shift+U`)。它**不能**被改成任意按键 —— `chrome.commands` 只接受「修饰键 + 主键」的形式,且键位由浏览器统一管理;这一层的价值是页面**没有焦点时也能开**(比如焦点在地址栏),以及 `chrome://` 页面上仍可用。
- **页面内层**(`content/tab-palette.ts`):content script 自己监听 keydown。这一层**可以**是任意组合,也是 popup 里给用户配的那一个(`chrome.storage.local` 的 `tabPaletteShortcut`,默认 `mod+shift+u`)。`mod` 是平台无关写法(mac=Cmd / 其它=Ctrl),存成 `mod` 让同一份配置跨平台可读。默认值定义在 `shared/tab-palette-config.ts`,**popup / background / content script 三处必须共用同一个默认**:content script 编译成经典脚本不能 import,靠构建时内联,曾经因为漏了兜底导致「全新安装时 popup 显示 ⌘⇧U 但快捷键不生效」。

popup 里用 `keydown` 直接录按键(不是让用户手打组合串),并强制要求至少一个真修饰键(`Cmd`/`Ctrl`/`Alt`)——**只按 Shift 或裸键会和页面自身的输入/快捷键冲突**。`Backspace`/`Delete` 清空 = 停用页面内那一层(此时只剩扩展层生效)。录到 `Cmd/Ctrl+T/N/W/Q`、`Ctrl+Tab` 这类会被浏览器/系统**先**吃掉的组合时给警告,因为扩展根本收不到。

**「输入框里按不出来」是这一层最要命的坑**(已修)。早期实现见到 `input`/`textarea`/`select`/`contenteditable` 就无条件 `return`,理由是「别抢用户正在打的字」——但这条判据过粗:带**真修饰键**(`mod`/`Cmd`/`Ctrl`/`Alt` + 主键)的组合**不会往输入框里插入任何字符**,它正是 `Cmd+K` 这类「命令」的通用形态;而现实里用户多数时候焦点就在某个搜索框/评论框/聊天输入框里。实测(真实 Chromium 加载扩展)`input`/`textarea`/`select`/`contenteditable` 四种聚焦场景**全部打不开**,只有 `body` 聚焦时才正常——这就是「快捷键在很多页面上没反应」。现在的判据是**只在会真的输入字符时才让路**(`shouldYieldToEditable`):只有 Shift、或裸键让路,带真修饰键的一律放行。这套判据抽在 `shared/shortcut-match.ts`(纯函数、有单测),因为「某个按键落进了某条 early return」这种事只看代码很难判断,写成纯函数就能把各场景钉成用例。content script 里跑的就是这份代码本身——构建时按 `@inline` 标记内联,不是另一份副本(见本节末尾)。

**iframe**:外层文档收不到 iframe 内部的 `keydown`,所以注入必须是 `allFrames: true`,切换面板的消息也要发给所有框架。只注主框架时的表现是「在嵌了输入框的 iframe 里按快捷键没反应」,而主框架里的其它地方都正常,极难自查。`broadcastShortcut` 同理,不带 `frameId` 广播,否则 iframe 里那份一直用启动时读到的旧快捷键。

**但「广播给所有框架」和「每层都执行」是两回事**——这是接入 `allFrames` 时踩过的一个坑。`chrome.tabs.sendMessage` 不带 `frameId` 时,那次 `toggle` 会送到**每一个**框架,而每个框架都有一份脚本、都会响应:结果是**一次按键在每层各开一个面板**。用户看到的是顶层面板,输入却进了 iframe 里那个被裁掉的面板——比「按不出来」更难自查。

修法是**把「谁有焦点」的判定下放到框架自己**,而不是在 background 侧去算跨进程的焦点归属(不可靠):每层收到 `toggle` 时自己判断,只有真正接手的那层回 `handled: true`,background 据此确认「有人接住了」而不是「注入失败」。判定分两步:

- 我这层**已经开着面板** → 这次就是「关掉它」,总是接手;
- 否则看焦点到底在哪:焦点落进了我的某个**子框架**里(外层文档的 `document.hasFocus()` 仍为真、但 `activeElement` 是那个 `<iframe>`,且其 `contentDocument.hasFocus()` 为真)→ 不是我这层,让给子框架;我这层自己没焦点 → 也不是我。

只判 `activeElement.tagName === 'IFRAME'` 是不够的:那种情况下若焦点并未真的进入子框架文档(脚本刚设了 `activeElement`、或子框架还没加载完),没有任何一层会接手,表现又变回「按键没反应」。所以要再问一次子框架的 `contentDocument.hasFocus()`;跨源读不到时按「可能进去了」让出去更安全——误抢必定重复开面板,让出去最多是子框架自己接住。

`openPaletteInTab` 在切换前还会**先广播一次 `close`**,把可能残留在别的框架里的面板收掉:面板只该有一份,残留在上次有焦点的 iframe 里时用户看不见,下一次按键看起来就像「没反应」(其实关掉的是那个隐藏面板)。

`e2e-shortcut.mjs` 里为此有三个「多 iframe」场景(焦点分别在外层/第一个/第二个 iframe),并且断言的是**面板总数恰好为 1** 而不是「至少有一个」——只查「有没有」是查不出这个回归的,顶层那个总会命中。

**搜索面板本体常驻注入**：manifest 的 `content_scripts` 声明 `content/tab-palette.js`（`http/https`、`all_frames`、`document_idle`），所以常规页面加载后页面内快捷键立即可用；`tab-palette-host.ts::ensurePaletteInjected` 仍保留按需注入兜底（覆盖扩展安装/重载时已打开的旧页面，以及脚本被干扰的情况），安装/更新/浏览器启动时也会补注入已打开的普通页面，导航后清除 injectedTabs 标记。全局快捷键/popup 触发时焦点可能不在页面里（地址栏、popup 等），各框架 `document.hasFocus()` 都为 false，此时由顶层框架 `force` 模式无条件打开/关闭面板。`chrome://`、扩展页、应用商店等特权页无法注入 —— 这种情况**发系统通知说明原因**,而不是静默无反应。过去 popup 也会「转圈没反馈」,这类「不知道在等什么」的问题比慢本身更糟。

**适用边界**：常规 http(s) 页面可注入，iframe 覆盖仍受权限限制。chrome://、扩展页、应用商店等特权页无法注入搜索面板；扩展层快捷键虽然可由 Chrome 派发，仍不能突破页面注入限制，失败可发系统通知。页面内按键监听器未注入时不能保证收到按键或发出通知。

**匹配语义**(`session-store/tab-search.ts`,纯函数、有单测):空格切词、**任一命中即匹配(OR)**、大小写不敏感、`title` 权重高于 `url`、词边界区分「完全/前缀/子串」匹配(`hub.docker.com` 搜 `hub` 优于 `github.com`)。`searchTabs`(agent 侧)按「命中词数 → 分数 → 活动优先」排序;命令面板用的 `searchTabsWithHistory` 先取回各批不截断的全部匹配,再按**来源分段**(开着 > 今天已关闭 > 浏览历史,浏览历史永远垫底)排,同来源内按**最近使用时间倒序**——开着看 `lastAccessed`(缺失用账本 `openedAt` 兜底),今天关闭看 `closedAt`,浏览历史看 `visitedAt`;时间相同再按命中词数 → 分数 → tabId。

一个易踩的坑:`scoreField` 返回 **`null`** 而不是 `0` 表示未命中 —— 子串命中的加成本来就是 0 分,若用 `0` 兼作「未命中」哨兵,`github.com` 里搜 `hub` 会被当成没命中而漏掉候选。命中与否必须和得分高低分开表达。

### 7.1 历史(已关闭的 tab + 浏览历史)

面板顶部有个**默认开**的「含历史」开关:打开时把「今天关闭的 tab」和「浏览历史(`chrome.history`)」也并进候选,按 `Alt+H` 或点开关可临时关掉(关着只搜还开着的 tab)。默认开意味着默认路径会请求 `sessions`/`history` 数据,缺权限/失败时通过 `closedError` 在面板里明确提示。

两个历史数据源,优先级 `开着 > 今天关闭 > 浏览历史`:

- `chrome.sessions.getRecentlyClosed()` —— 最近关闭的 tab/窗口(最多 25 条,`MAX_SESSION_RESULTS`),带关闭时间;适合「刚才关掉、现在想找回」的场景,还能带 `sessionId` 恢复。
- `chrome.history.search({text:'', startTime:0, maxResults:1000})` —— 浏览过的 URL(含没开成 tab 的页面、不只今天),带最近访问时间。`startTime` 必须显式传 `0`:不传时 Chrome 默认只查最近 24 小时,昨天及更早的历史会静默搜不到。**需要在 manifest 声明 `history` 权限**(安装时会多一条读取浏览历史的权限警告)。不在 Chrome 侧按 `query` 过滤:它的文本查询语义和本地「空格切词 OR + 字段权重」的打分不一致,会漏掉只命中一个词的候选;改为拉最近 1000 条再和已开/已关闭结果一起本地匹配。结果在 background 缓存 5 秒(`HISTORY_CACHE_TTL_MS`),避免面板每次按键都重拉上千条。

其余约束(都在 `session-store/tab-history.ts`,纯函数、有单测):

- **今天已关闭只含今天**:按 `sessions.Session.lastModified` 与本地当天 00:00 比较。跨零点时结果自然清空,不需要额外清理任务。这个字段的**单位有分歧**——Chrome 官方文档写「seconds since the epoch」,而 `@types/chrome` 的类型注释写 milliseconds。猜错的后果是「只搜今天」静默失效(按秒当毫秒算成 1970 年,一条都留不下;按毫秒当秒溢出到未来,昨天的也算今天),而且不报错、只是搜不到,极难发现。所以 `normalizeClosedAt` 不赌单位,用**量级判断**(秒级 ≈1.7e9 / 毫秒级 ≈1.7e12,分界取 1e11)。浏览历史的 `lastVisitTime` 用同一个函数归一。
- **截断在合并之后**:三批各自 `searchTabs` 会各自截到 limit 条,直接并起来等于把上限**翻倍/三倍**(面板一次列出 3×limit 行)。所以合并排序后再按 `clampLimit(params.limit)` 统一切一次,`truncated` 也只看合并后的总数。
- **去重**:按 URL 去重(`dedupeKey`,忽略 hash,根路径的末尾斜杠也归一)。还开着的 URL 不出现在历史里;今天已关闭里出现过的 URL 不再出现在浏览历史里;每类历史内部同 URL 只留最近一次(已关闭取最近关闭、浏览历史取 `visitedAt` 最大)。
- **归并排序**:三批各自匹配后合并(各批先不截断,合并后再统一按 `limit` 截),整体按「来源优先级(开着 > 关闭 > 历史) → 最近使用时间倒序 → 命中词数 → 分数 → tabId」排。开着的时间取 `tab.lastAccessed`,缺失时用账本 `openedAt` 兜底;关闭取 `closedAt`;浏览历史取 `visitedAt`。渲染上不再按窗口分段(否则会把刚用过的 tab 用「窗口 N」标题切断),历史条目仍带「今天已关闭」/「浏览历史」小标题,行右侧标 `已关闭 HH:MM` / `访问 HH:MM`。
- **打开时长**:命令面板搜索时会把打开时间账本(`tab-open-times.ts` 的 `snapshotOpenTimes`)附到每个开着 tab 的 `openedAt` 上,域名旁显示 `· 打开 N 分钟/小时/天`(纯函数 `shared/open-duration.ts` 的 `formatOpenDuration`,不到 1 分钟显示「刚刚打开」)。账本只记录本版本安装后 `onCreated` 的 tab,存量 tab 没有 `openedAt`,不显示时长;已关闭/浏览历史不显示。
- **不能用 `toSessionTab` 转历史条目**。它内部走 `getTabId`,而 `id` 缺失时直接 throw。`sessions` 返回的是**已经不存在的** tab —— `id` 基本取不到,`windowId`/`groupId` 也没有意义(实测就是 `Missing Chrome tab id`)。这个异常会被降级逻辑吞掉,表现成「开关点了完全没反应、且毫无线索」。所以历史走独立的 `closedToSessionTab` / `toHistoryEntries`:id 用负数序号兜底(只求唯一键,浏览历史用 `-1000000` 起与已关闭的区分),`windowId` 置 -1,只保留 URL/标题/图标这些真正有用的字段。
- **打开历史条目**:活着的 tab 走 `updateTab` 切换;已关闭/浏览历史没有活着的 tabId,不能 `updateTab`,改为 `chrome.tabs.create({url, active:true})` 重新打开该 URL(面板 activate 消息里带上 `url` 与 `source`)。

**取不到历史不能拖垮搜索**:`getRecentlyClosed` 失败(缺权限、API 不可用)返回空数组;`searchHistory` 失败时 reject,由调用方 catch 成空数组——两边都不影响已打开的 tab 结果。开关关着时**根本不会调用** `sessions` / `history`;默认开时若取不到会在面板里提示原因。

但**降级可以静默,错误不可以**:失败原因会随 `closedError` 回到面板并显示出来(「历史读取失败:…」)。这条正是被上面那个 `toSessionTab` 的 bug 逼出来的 —— 当时异常被静默吞掉,用户只看到「点了没反应」,从现象完全推不出原因。开关开着却一条历史都没有时,一定要说清是「今天确实没关过」还是「取不到」。

键盘上不用去点开关:`Alt+H` 切换(和 `Enter`/`↑↓` 一样在输入框里也能按)。开关状态**不持久化**,每次打开面板都回到默认开。

## 8. 页面指令:执行、排序与弹窗展示

「页面指令」是短指令(问本页/就选中提问;原「摘要」已并入「问本页」——首轮先输出结构化摘要，之后可继续追问),从 **popup 列表、右键菜单、选中工具条**三处触发,结果流式进页面右上角的结果面板(高 `40vh`,内容区可滚动)。整页指令(如「问本页」)的完整结果会缓存到 `chrome.storage.session` 的 `resultCacheV1`(键为 `commandId::URL`,最多 50 条,超出按 `updatedAt` 淘汰最旧):同一页面在本次浏览器会话内再次点击直接展示缓存、不再请求模型;面板里出现「来自本次会话缓存」提示和「刷新」按钮,点刷新会带 `refresh: true` 跳过缓存重新生成并原地覆盖当前条目与缓存。缓存只写入成功且非空的结果,失败/取消/选区指令不缓存;浏览器关闭后 session storage 自动清空。结果面板的 Markdown 由共享纯函数 `shared/markdown.ts` 渲染(标题/段落/粗斜体/删除线/行内代码/代码块/链接/图片/引用/分隔线/有序无序列表含缩进层级/表格,输出带内联样式,单测覆盖),content script 通过 `@inline` 在构建时内联同一份实现。定义存 `chrome.storage.local` 的 `commands`,内置默认集在 `shared/index.ts` 的 `DEFAULT_COMMANDS`(升级后新增的内置项由 `withBuiltinDefaults` 按 id 补齐,不会覆盖用户改动)。已下线的旧内置指令(`translate`/`translate-sel`/`explain`/`rewrite`/`expand`/`vocab`/`polish`/`summary`)在读取时会被过滤掉;旧版默认字段(如 `ask-page` 旧提示词、`ask-selection` 旧图标)按「完全匹配旧默认值才替换」的方式迁移(`migrateBuiltinDefaults`),用户改过的不覆盖;从旧版本升级且确实清理过旧项时,「问本页」会被挪到第一位。

**三件事分得很开,别混**(纯语义在 `shared/command-prefs.ts`,有单测):

- **顺序**:就是 `commands` 数组本身的次序,**不另存一份顺序表**。少一份状态就少一处能不一致的地方——否则「顺序表」和「指令表」会各自漂移。管理界面里的拖动 / 上移 / 下移最后都落到 `moveItem` 这一次「搬动」上,三种交互共用一套边界处理(第一位的上移、最后一位的下移都要禁用并返回原位)。
- **移出弹窗**(`hiddenCommandIds`):**不是删除**。指令仍可从右键菜单或选中工具条使用。管理页把它收进底部的「已移出」列表，不再显示完整卡片；「加回弹窗」和内置指令的「重置此项」会让它实际可见。如果原位置超过展示上限，就把它移到最后一个可见位置，不改上限。两个内置指令默认均显示，已有隐藏设置不会被升级覆盖。删除自定义指令时用 `pruneHiddenIds` 清掉它的隐藏标记。
- **展示数量**(`popupCommandLimit`):`0` = 不限。默认取 0(不限)而不是猜一个数字。**先剔除移出的、再按 limit 截断**——顺序反了会让用户觉得「我把某个移走了,结果列表里又冒出来一个新指令」。

`popup` 侧只调 `readPopupCommands()`(读指令 → 读偏好 → 筛选),不在 UI 里自己判断顺序或裁剪。

**弹窗里的「打开搜索 Tab」入口**固定在网格第一位，不计入指令展示数量，也不会被新指令挤走。点击后请 background(`tabPaletteHost` 的 `open`)在当前页面打开标签页搜索面板,再把 popup 收起来(popup 一旦失焦就会关闭,所以必须先派发再 `window.close()`)。按钮不再重复展示快捷键(快捷键只在下面「标签页搜索快捷键」卡片里配置)。

**历史 e2e 覆盖**：`browser-extension/scripts/` 下有三个真实浏览器脚本（`npm run e2e`），另有 `npm run e2e:history` 专门验证「含历史」搜索（浏览历史命中、按 URL 去重、点击历史条目重新打开）；下述数量/结果是此前验证记录，不代表本次审计执行，因为「快捷键失效」和「拖动排序」这类问题**只看代码判断不了**,必须在真实 Chromium 里跑:

- `e2e-shortcut.mjs`:11 个场景(普通页 / input / textarea / select / contenteditable / shadow DOM / iframe / 滚动后 / 三个多 iframe 焦点位置)验证快捷键都开得出面板,**且面板总数恰好为 1**。修复前是 3/8,现在是 11/11。
- `e2e-commands.mjs`:16 项断言覆盖排序(含真实 HTML5 拖拽事件序列)、展示数量、移出并找回,以及「点击入口真的出现面板」。
- `e2e-shortcut-record.mjs`:2 项断言验证 popup 录入的**往返一致性**——在 popup 里按下的组合键存进 storage 后,按同样的键在真实页面里必须真的能开面板。这条专门钉住「录入器把 meta/ctrl 折叠成 mod」那个坑(mac 上录 Ctrl+K 存成 `mod+k`,而 `mod` 解析为 Cmd,导致录进去的键永远按不出来)。

三个脚本都必须 `--headless=new`(旧 headless shell 不加载 MV3 扩展,service worker 起不来),且每步自带超时。

**纯逻辑要和单测共用同一份代码**:content script 编译成经典脚本、不能 `import`,但「快捷键组合的解析/匹配」正是最需要单测钉住的部分(它的失效点是「某个按键落进了哪条 early return」,只看代码看不出来)。早期做法是在 content script 里手抄一份,于是 `shared/shortcut-match.ts` 变成「只有单测引用的死代码」,两份实现会各自漂移——你在测试里挂住的可能是页面里根本没跑的那份。

现在由构建期内联解决:`vite.config.ts` 读入口文件里的 `/* @inline: <module> */` 标记,把该模块源码去掉 `export` 后拼在前面,和 content script 落在**同一个 IIFE 作用域**里(和 reading-mode 的拆分、highlight.js 的预打包是同一种手法)。给类型检查器补一份 `declare const ... : typeof import('../shared/shortcut-match')...` 的**仅类型**声明(`tsc` 不做构建期拼接,看不到内联结果,且 `declare` 编译后不留运行时代码),签名用 `typeof import(...)` 映射,不会各写一份。

因为同处一个作用域会重名,shared 侧另导出 `parseComboSpec` / `isEditableTargetIn` 两个别名:页面侧包一层同名适配器调别名,单测调原名,两边指向同一实现(`shortcut-match.spec.ts` 里有 `toBe` 断言钉住这点)。
