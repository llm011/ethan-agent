"""Browser HTTP 路由 —— Web 端读取截图文件 + 清理确认。

挂在 /api 前缀下:GET /api/browser/shot/{name} 返回当前用户 /tmp/ethan-browser-shots/<user>/ 下的图片；
POST /api/browser/cleanup/{request_id} 响应清理确认卡片。
飞书侧不走这里(直接用 send_lark_image 的本地路径)。
"""
from __future__ import annotations

from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ethan.interface.routers.deps import _resolve_user, verify_token

router = APIRouter()


async def _verify_shot_access(request: Request) -> str:
    """截图直链三通道鉴权：Bearer / cookie ethan_token / ?token=。

    截图通常由 <img src> 直接请求，无法带 Authorization header：Web 同源靠
    cookie，Desktop 与跨域 Web 由前端 assetUrl() 自动补 ?token=。长效 ?token=
    仅用于这个临时静态资源端点，与 /api/assets/images 保持一致。
    """
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        user_id = _resolve_user(auth.removeprefix("Bearer ").strip(), request)
        if user_id is not None:
            return user_id
    token = unquote(request.cookies.get("ethan_token", "")) or request.query_params.get("token", "")
    if token:
        user_id = _resolve_user(token, request)
        if user_id is not None:
            return user_id
    raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/browser/shot/{name}")
async def get_shot(name: str, user_id: str = Depends(_verify_shot_access)):
    # 防目录穿越:只允许 shot-*.<ext>,不含路径分隔符
    if "/" in name or "\\" in name or not name.startswith("shot-"):
        raise HTTPException(status_code=400, detail="invalid name")
    from ethan.browser.screenshot import shots_dir

    base = shots_dir(user_id)
    path = base / name
    try:
        resolved = path.resolve()
    except OSError:
        raise HTTPException(status_code=404, detail="not found")
    if resolved.parent != base.resolve() or not resolved.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(resolved)


class CleanupResponse(BaseModel):
    action: str  # "close" | "keep"


@router.post("/browser/cleanup/{request_id}")
async def respond_cleanup(request_id: str, body: CleanupResponse, user_id: str = Depends(verify_token)):
    from ethan.browser.cleanup_confirm import resolve_confirm
    ok = resolve_confirm(request_id, body.action)
    return {"ok": ok}
