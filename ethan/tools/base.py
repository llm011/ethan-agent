from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ethan.providers.base import ToolDefinition


@dataclass
class ToolResult:
    tool_call_id: str
    content: str
    is_error: bool = False
    is_cancelled: bool = False  # 用户主动取消（区别于 is_error：取消不是错误，UI 显示「已取消」而非红叉）
    sub_steps: list = field(default_factory=list)  # 委派类工具的子步骤（如 delegate_coding 的 Coding Agent 工具调用）
    ui: list | None = None  # ui_card 工具产出的 A2UI envelope 列表，透传给前端/REPL 渲染卡片
    images: list[dict] | None = None  # 截图等图片，格式 [{"data": "base64...", "media_type": "image/png"}]
    mcp_app: dict | None = None  # 工具 UI 资源：{uri, data}，前端按 uri 拉 HTML 模板后在 iframe 渲染
    cards: list[dict] | None = None  # 结构化卡片数据，前端按 type 渲染横向滚动卡片。每条: {"type": "search_result"|"image", ...}
    cards_meta: dict | None = None  # 卡片元数据，如 {"total_results": 12300, "showing": 7}
    receipt: dict | None = None  # 代码生成的执行/校验证据；缺省不表示校验通过
    public_progress_report: bool = False  # Set by the executor for an actual built-in progress report.


class BaseTool(ABC):
    fast_path: bool = True  # 是否在 Fast Path 时加载。设为 False 的工具只在 Full Path 使用
    cacheable: bool = True  # 同参数是否可缓存；副作用类工具（shell）应设为 False
    side_effect: bool = False  # 是否有副作用（改文件/删数据/执行/花钱/对外发消息）。
    # 三方渠道（如飞书）认主人后，非主人调用 side_effect=True 的工具会被守卫拦截。
    no_compress: bool = False  # 输出永不走 result_compressor 摘要（技能文档/文件原文等必须逐字给模型）。

    def consent_check(self, **kwargs) -> str | None:
        """检查此次调用是否需要用户授权。

        返回非空字符串 → 需要授权，字符串作为授权说明展示给用户；
        返回 None → 放行。默认所有工具放行，子类按参数判定（如 file_read 命中 .secrets/）。
        """
        return None

    def consent_scope(self, **kwargs) -> str:
        """本次授权的记忆作用域（key）。同一 session 内同 scope 授权过则不再询问。

        默认返回工具名（整工具授权一次）。文件类工具可返回目录路径，使「授权某目录后，
        其子目录/同目录文件免问」（见 is_granted 的路径子树覆盖逻辑）。
        """
        return self.name

    def consent_always(self, **kwargs) -> bool:
        """本次调用是否【必须】重新询问授权——即使本会话已对该 scope 授权过也绕过记忆。
        且这种一次性批准不计入会话放行（下次同类仍问）。

        默认 False。用于高危操作（如 shell 的 rm -rf / 管道执行 / 提权），防止「一次授权
        = 整个会话任意高危命令放行」。
        """
        return False

    def consent_destructive(self, **kwargs) -> bool:
        """本次调用是否属于「破坏性」操作——即使超级权限（auto_consent）模式也强制弹窗。

        与 consent_always 的区别：consent_always 覆盖全部高危（含提权 / 密钥泄露面等），
        本方法只圈定不可逆破坏（rm -rf / 格式化 / 写设备等）。agent loop 在超级权限
        （auto_approve）模式下只对本方法返回 True 的调用保留弹窗，其余自动放行。
        默认跟随 consent_always（保守：超级模式下高危照常弹窗）；shell 工具覆写为
        仅破坏性子集。
        """
        return self.consent_always(**kwargs)

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def parameters(self) -> dict[str, Any]: ...

    @abstractmethod
    async def run(self, **kwargs) -> str | ToolResult: ...

    def to_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters=self.parameters,
        )
