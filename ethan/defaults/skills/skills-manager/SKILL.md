---
name: skills-manager
description: "管理 Agent 技能包：搜索、安装、查看、维护和卸载 Skills。安装使用 Ethan 内置 install_skill 工具，支持 GitHub 仓库或子目录。"
trigger: "install skill|add skill|skills list|skills find|安装技能|添加技能|技能管理|npx skills|skill 包|search skills|装技能|装个技能|卸载技能|删除技能|升级技能|更新技能|技能包|能力包|找技能|搜技能|技能列表|装能力|加能力"
---

# skills-manager

使用 Ethan 内置工具管理技能。不要用 `npx skills add` 或手动 `git clone` 安装；这些路径不保证写入 Ethan 实际加载的技能目录。

## 查找和查看技能

- 已安装技能：`skill_list()`。
- 阅读技能：`skill_read(name="skillname")`；引用文件用 `file` 参数指定。
- 查找社区技能来源：可用 GitHub 搜索；`npx skills find <关键词>` 仅作可选搜索方式，需要 Node.js，不用于安装。

## 安装技能

```text
install_skill(source="https://github.com/owner/repo", name="skillname")
install_skill(source="https://github.com/owner/repo/tree/main/path/to/skill")
```

`source` 必传，`name` 可选；仓库包含多个技能时，用 `name` 指定目录名。工具会连同 scripts/references 等文件安装到当前 profile 的技能目录，默认 profile 为 `~/.ethan/skills/`。

CLI 使用同一个安装工具：

```bash
ethan skill add owner/repo --name skillname
ethan skill list
ethan skill show skillname
```

## 更新和卸载

- 重新安装同名技能前，先确认是否有用户定制并备份；安装工具会替换目标目录。
- 查看、编辑和删除可通过 Ethan 的技能管理页面进行；删除内置技能会记录禁用标记，避免启动时恢复。
- 不要把 `npx skills update/remove` 的结果当成 Ethan 技能已经更新或卸载。

## 注意

- 打包默认技能在 `ethan/defaults/skills/`，默认 profile 启动时同步到 `~/.ethan/skills/`；运行时加载当前 profile 的技能目录。
- 命名 profile 会加载打包默认技能，再叠加其私有技能；同名私有技能覆盖默认技能。
- 更新内置技能可能覆盖默认 profile 中的副本，定制前应备份，不要假定永久保留。
