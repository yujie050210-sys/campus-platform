"""文件存储抽象：新写入 sha256 前缀分桶 + 随机名（不去重）；存量绝对路径兼容；越界防护。
root 每次现读 settings.file_storage_root（测试 env 隔离安全）。"""
from __future__ import annotations
import hashlib, re, secrets
from pathlib import Path
from typing import Protocol, BinaryIO
from app.core.config import settings


class StorageBackend(Protocol):
    @property
    def root(self) -> Path: ...
    def put_bytes(self, content: bytes, *, suffix: str) -> str: ...
    def resolve(self, key_or_path: str) -> Path: ...
    def open_stream(self, key_or_path: str) -> BinaryIO: ...
    def delete(self, key_or_path: str) -> str: ...  # deleted/missing/failed 三态
    # presign_url：M1-C/M2 再加（本批不声明，避免 NotImplementedError 面）


class LocalVolumeStorage:
    """新 key 形态：'{sha256[:2]}/{token_hex(12)}{suffix}'。
    sha256 只用于目录散列；随机名保证同内容两次上传不同 key（删一不牵连另一）。
    存量兼容：绝对路径或旧扁平文件名（token_hex(12)+suffix）原样 resolve。
    越界防护：resolve 结果 .resolve() 后必须位于 root 之内，否则 FileNotFoundError。
    """

    @property
    def root(self) -> Path:
        return Path(settings.file_storage_root).resolve()  # 现读，不缓存

    def put_bytes(self, content: bytes, *, suffix: str) -> str:
        # V2-2：suffix 白名单已写入示例（非 str/空/含路径分隔符/超长一律拒）
        if not isinstance(suffix, str) or not re.fullmatch(r"\.[A-Za-z0-9]{1,8}", suffix):
            raise ValueError("bad suffix")
        digest = hashlib.sha256(content).hexdigest()
        key = f"{digest[:2]}/{secrets.token_hex(12)}{suffix}"
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return key

    def resolve(self, key_or_path: str) -> Path:
        candidate = Path(key_or_path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.root):
            raise FileNotFoundError("storage path escape")
        return resolved

    def open_stream(self, key_or_path: str) -> BinaryIO:
        return self.resolve(key_or_path).open("rb")

    def delete(self, key_or_path: str) -> str:
        """B9 修复：三态返回 'deleted' / 'missing' / 'failed'。
        越界路径（resolve 抛 FileNotFoundError）算 'failed'（安全边界，不静默）。
        privacy 只对 'failed' 计 failed_files；knowledge 忽略 missing/failed。"""
        try:
            path = self.resolve(key_or_path)
        except FileNotFoundError:
            return "failed"
        if not path.exists():
            return "missing"
        try:
            path.unlink()
            return "deleted"
        except OSError:
            return "failed"


storage = LocalVolumeStorage()
