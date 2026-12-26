# Pi 协议兼容层（`ethan-pi`）

`ethan-pi` 是 Ethan 的 Pi 协议桥接入口（`pyproject.toml` 的 `[project.scripts]` 注册为 `ethan.pi_bridge.__main__:run_console`）。它面向 Orca 等把内置 agent id 写死为 `pi` 的客户端：在客户端设置里把 Pi 的「命令」override 成 `ethan-pi` 的绝对路径即可，**不会改动 `ethan` 命令本身的任何参数或默认行为**。

## 兼容的接口

1. **`--version`**：输出 `1.5.2`。Orca 对 Pi structured chat 要求版本 `>= 0.84.0`，对后台压缩 hook 要求 `>= 1.0.4`（另有 `>= 1.5.1` 的图片压缩判定），故桥接层报告固定兼容版本。
2. **TUI / 终端启动**：`<命令> [--model provider/id] [--thinking level] ... ["<prompt>"]`。
   - 带位置 prompt（含 `--` 分隔）时执行一轮并把正文流式打印到 stdout；stdin/stdout 均为真实终端（TTY）时继续留在该会话的交互循环，否则（如一次性子进程调用）执行完即退出；
   - 不带 prompt（或仅有 `ORCA_PI_PREFILL`）时进入简易交互循环（不拉起 `ethan serve` / Web UI）；
   - `--session <jsonl路径或sessionId>`：恢复指定会话继续对话（Orca 恢复会话时传 `.jsonl` 路径，历史列表恢复传 sessionId，两者都支持）。
3. **`--mode rpc` 结构化 chat**：stdin/stdout 收发换行分隔 JSON。stdout 只输出协议帧，日志全部去 stderr。支持命令：`prompt`、`steer`/`follow_up`（当前轮结束后顺序执行）、`abort`、`get_state`、`get_available_models`、`set_model`、`cycle_model`、`set_thinking_level`、`cycle_thinking_level`、`compact`、`set_auto_compaction`、`get_session_stats`、`get_messages`、`get_last_assistant_text`、`get_commands`、`get_entries`、`switch_session`、`new_session`、`set_session_name`、`bash`、`export_html` 等；权限确认通过 `extension_ui_request`（`method: confirm`）与客户端交互。
4. **Pi `.jsonl` 会话与历史扫描**：
   - 目录：默认 `~/.pi/agent/sessions/<cwd-encoded>/`（`--<cwd去掉首斜杠且路径分隔符替换为->` 格式），与真实 Pi 的 `getDefaultSessionDir` 一致；
   - 若进程收到 `PI_CODING_AGENT_DIR` 环境变量，则写到 `<PI_CODING_AGENT_DIR>/sessions/<cwd-encoded>/`；
   - 文件首行是 `{"type":"session","version":3,"id":...,"timestamp":...,"cwd":...}`，后续按树结构（`id`/`parentId`/`timestamp`）追加 `model_change`、`thinking_level_change`、`message`（以及内部映射用的 `type: custom, customType: ethan_session_id`，不参与 LLM 上下文）。
   - 注意：Orca 主进程做历史扫描（scanner service）时用的是**扫描器进程自己的环境变量** `PI_CODING_AGENT_DIR` 或默认 `~/.pi/agent/sessions`，不会自动读取终端 override 里的 env。因此若 Orca 面板的「环境」里给 `pi` 设置了非默认 `PI_CODING_AGENT_DIR`，历史列表扫描器可能扫不到该目录；最稳妥是「环境」留空（默认 `~/.pi/agent/sessions`）或让两者一致。

## 会话上下文恢复机制

- 每个 `.jsonl` 会话对应一个 Ethan `sessions.db` 会话 id（写入 `customType: ethan_session_id` 元数据项）。
- 新建会话行时写 `source`：由 Orca 拉起（环境变量 `ORCA_*` 或 `--extension` 扩展路径含 `orca`）记为 `orca-pi`，否则记 `pi_bridge`；恢复已有会话时不覆盖库里原有的 source。
- Web/Desktop「全部对话」的渠道筛选提供「ACP / Orca」聚合项，`acp`/`orca`/`pi_bridge`/`orca-pi` 四种来源一次筛出。
- `--session` 恢复时：若该 Ethan session id 在 store 中存在，直接复用；否则从 `.jsonl` 解析 `user`/`assistant` 历史消息导入新建的 Ethan 会话，**跨进程/跨来源均不会静默丢上下文**。

## 限制

- Pi 扩展（`--extension` 传入的 TS 插件，如 Orca 的后台任务桥 `backgroundWork` / `backgroundCompactionExtension`）依赖 Pi 自身的扩展运行时；`ethan-pi` 会接受这些 flag 不报错，但扩展脚本不会执行。后台压缩 hook 因此不会触发（Orca 会按正常方式跑对话，不影响主流程）。
- `--fork` 支持在启动时复制源 `.jsonl` 分支生成新会话；RPC 运行期的 `fork`/`clone` 命令未实现（返回 `success: false`）。
