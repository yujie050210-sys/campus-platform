"""桌面端 sidecar 入口：被 PyInstaller 打包后由 Tauri 启动。

与 `uvicorn app.main:app` 的区别只有三点：
1. 端口从环境变量 PORT 读，由 Tauri 启动前分配，避免和别的服务抢 8000；
2. 打包后前端产物在 `_MEIPASS/frontend/dist`，通过 FRONTEND_DIST 告诉后端；
3. 只监听 127.0.0.1，不暴露到局域网。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _prepare_paths() -> None:
    if not getattr(sys, "frozen", False):
        return
    base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    dist = base / "frontend" / "dist"
    if dist.exists():
        os.environ.setdefault("FRONTEND_DIST", str(dist))
    # 演示环境默认值，允许被 Tauri 传入的同名变量覆盖
    os.environ.setdefault("DEMO_MODE", "true")
    os.environ.setdefault("MODEL_PROVIDER", "mock")


_prepare_paths()

import uvicorn  # noqa: E402

from app.main import app  # noqa: E402


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        log_level=os.environ.get("LOG_LEVEL", "warning"),
        access_log=False,
    )


if __name__ == "__main__":
    main()
