"""BYOK 密钥加密：AES-256-GCM，主密钥多版本轮换。绝不落明文。"""
from __future__ import annotations
import base64, os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app.core.config import settings
from app.core.errors import AppError


def _master_keys() -> dict[int, bytes]:
    """解析 LLM_KEY_MASTER_SECRET='v1:<b64>,v2:<b64>'；每项 32 字节 base64。
    空/畸形/长度错 → 返回 {}（调用方按 503 处理）。"""
    keys: dict[int, bytes] = {}
    for item in settings.llm_key_master_secret.split(","):
        item = item.strip()
        if not item:
            continue
        version, _, raw = item.partition(":")
        if not version.startswith("v") or not version[1:].isascii() or not version[1:].isdigit():
            return {}
        if int(version[1:]) in keys:
            return {}  # 重复版本号拒绝（C1 硬化建议采纳）
        try:
            key = base64.b64decode(raw, validate=True)
        except Exception:
            return {}
        if len(key) != 32:
            return {}
        keys[int(version[1:])] = key
    return keys


def encrypt_secret(plaintext: str) -> tuple[str, str, int]:
    """返回 (ciphertext_b64, nonce_b64, key_version)。用最大版本号加密。
    主密钥缺失/非法 → AppError('LLM_KEY_MASTER_MISSING', 503)。"""
    keys = _master_keys()
    if not keys:
        raise AppError("LLM_KEY_MASTER_MISSING", "服务器未配置密钥加密主密钥", 503)
    version = max(keys)
    nonce = os.urandom(12)
    ct = AESGCM(keys[version]).encrypt(nonce, plaintext.encode("utf-8"), b"byok")
    return base64.b64encode(ct).decode(), base64.b64encode(nonce).decode(), version


def decrypt_secret(ciphertext_b64: str, nonce_b64: str, key_version: int) -> str:
    keys = _master_keys()
    key = keys.get(key_version)
    if key is None:
        raise AppError("LLM_KEY_MASTER_MISSING", "服务器未配置对应版本主密钥", 503)
    try:
        pt = AESGCM(key).decrypt(base64.b64decode(nonce_b64), base64.b64decode(ciphertext_b64), b"byok")
    except Exception:
        raise AppError("LLM_KEY_DECRYPT_FAILED", "密钥解密失败", 503) from None
    return pt.decode("utf-8")


def mask_secret(plaintext: str) -> str:
    """sk-****1234：保留前 3 后 4；长度 ≤ 8 全掩码。"""
    if len(plaintext) <= 8:
        return "****"
    return plaintext[:3] + "****" + plaintext[-4:]
