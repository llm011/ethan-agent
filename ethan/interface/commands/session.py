"""session 子命令组：管理对话会话。

命令：
  ethan session list              列出最近的会话
  ethan session show <id>         查看某个会话摘要
  ethan session rename <id> <标题> 重命名会话
  ethan session delete <id>       删除会话
  ethan session cleanup-assets    清理孤儿/重复图片资产（默认 dry-run）
"""
import asyncio
from datetime import datetime
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from ethan.memory.session import get_session_store

console = Console()
app = typer.Typer(help="管理对话会话", invoke_without_command=True)


def _user_session_db_path() -> "Path":
    """CLI session 命令默认操作 admin 用户的会话库。"""
    from ethan.core.paths import user_sessions_db_path
    from ethan.core.users import get_user_store
    return user_sessions_db_path(get_user_store().get_admin_user_id())


@app.callback(invoke_without_command=True)
def _default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit()


@app.command("list")
def list_sessions(
    limit: int = typer.Option(20, "-n", "--limit", help="显示数量"),
) -> None:
    """列出最近的会话。"""
    async def _run():
        store = await get_session_store()
        sessions = await store.list_recent(limit)

        if not sessions:
            console.print("[dim]暂无历史会话。[/dim]")
            return

        table = Table(title="历史会话", show_lines=True)
        table.add_column("ID", style="cyan", max_width=20)
        table.add_column("标题", max_width=40)
        table.add_column("模型", style="yellow")
        table.add_column("时间", style="dim")

        for s in sessions:
            t = datetime.fromtimestamp(s.updated_at).strftime("%m-%d %H:%M")
            table.add_row(s.id, s.title, s.model, t)

        console.print(table)

    asyncio.run(_run())


@app.command("show")
def show_session(
    session_id: str = typer.Argument(..., help="会话 ID"),
) -> None:
    """查看某个会话的消息摘要。"""
    async def _run():
        store = await get_session_store()
        session = await store.load(session_id)

        if not session:
            console.print(f"[red]会话 {session_id!r} 不存在。[/red]")
            raise typer.Exit(1)

        console.print(f"[bold]{session.title}[/bold]  [dim]({session.model})[/dim]\n")
        for msg in session.messages:
            if msg.role == "user":
                console.print(f"[green]> {msg.content[:80]}[/green]")
            elif msg.role == "assistant" and msg.content:
                preview = msg.content[:100].replace("\n", " ")
                console.print(f"  {preview}{'…' if len(msg.content) > 100 else ''}")

    asyncio.run(_run())


@app.command("rename")
def rename_session(
    session_id: str = typer.Argument(..., help="会话 ID"),
    title: str = typer.Argument(..., help="新标题"),
) -> None:
    """重命名一个会话。"""
    async def _run():
        store = await get_session_store()
        session = await store.load(session_id)
        if not session:
            console.print(f"[red]会话 {session_id!r} 不存在。[/red]")
            raise typer.Exit(1)
        await store.update_title(session_id, title)
        console.print(f"[green]✓ 已重命名：{session_id} → {title!r}[/green]")

    asyncio.run(_run())


@app.command("delete")
def delete_session(
    session_id: str = typer.Argument(..., help="要删除的会话 ID"),
) -> None:
    """删除一个会话及其所有消息。"""
    async def _run():
        store = await get_session_store()
        ok = await store.delete(session_id)

        if ok:
            console.print(f"[green]✓ 已删除会话：{session_id}[/green]")
        else:
            console.print(f"[red]会话 {session_id!r} 不存在。[/red]")
            raise typer.Exit(1)

    asyncio.run(_run())


@app.command("cleanup-assets")
def cleanup_assets_cmd(
    apply: bool = typer.Option(
        False, "--apply", help="真正写库并删除文件；不加时只做 dry-run 统计"
    ),
) -> None:
    """清理 assets/images 下的孤儿与内容重复图片，并改写重复引用。

    扫描全部 profile 的主库 + 归档库 + intermediate 过程记录收集引用；
    未被引用且确实存在的文件视为孤儿，同内容多份只保留一份。
    """
    from ethan.core.asset_cleanup import cleanup_assets
    from ethan.core.config import CONFIG_DIR

    profile_dirs = [CONFIG_DIR]
    profiles_root = CONFIG_DIR / "profiles"
    if profiles_root.is_dir():
        profile_dirs.extend(p for p in sorted(profiles_root.iterdir()) if p.is_dir())

    if apply:
        from ethan.interface.cli import _find_conflicting_servers

        conflicts = _find_conflicting_servers()
        if conflicts:
            pids = ", ".join(str(pid) for pid, _ in conflicts)
            console.print(
                f"[red]✗ 检测到正在写入 sessions.db 的服务进程（pid={pids}），"
                "拒绝执行。请先停服务或先不加 --apply 查看 dry-run。[/red]"
            )
            raise typer.Exit(1)

    from ethan.core.assets import IMAGES_DIR

    result = cleanup_assets(
        images_dir=IMAGES_DIR, profile_dirs=profile_dirs, dry_run=not apply
    )
    mode = "apply" if apply else "dry-run"
    mb = 1024 * 1024
    console.print(
        f"[bold]cleanup-assets ({mode})[/bold]\n"
        f"  库数量: {result['db_count']}，被引用文件: {result['referenced']}\n"
        f"  资产文件总数: {result['total_files']}\n"
        f"  孤儿: {result['orphans']} 个 / {result['orphan_bytes'] / mb:.1f} MB\n"
        f"  重复: {result['duplicates']} 个 / {result['duplicate_bytes'] / mb:.1f} MB"
    )
    if apply:
        stats = result["stats"]
        console.print(
            f"  [green]已删除 {stats['files_deleted']} 个文件，"
            f"改写 {stats['db_rows']} 行库记录 / {stats['md_files']} 个过程记录，"
            f"共 {stats['refs_rewritten']} 处引用[/green]"
        )
    else:
        console.print("  [dim]未改动任何文件；确认后加 --apply 执行。[/dim]")
