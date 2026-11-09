"""确定性嵌入实现。

Mock 模式下不调用外部服务：使用字符 n-gram 哈希到固定维度并 L2 归一化。
同一文本在任意进程、任意时间得到同一向量，便于可复现实验与单元测试。
真实部署可将 EmbeddingProvider 换成 OpenAI 兼容接口或 Chroma 的嵌入函数，
检索层只依赖 embed(texts) -> list[list[float]] 协议。
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

from app.core.config import settings

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]")


class EmbeddingProvider(Protocol):
    dimension: int
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbeddingProvider:
    """字符 unigram + bigram 的带符号哈希向量。"""

    model = "mock-hash-bigram-v1"

    def __init__(self, dimension: int | None = None) -> None:
        self.dimension = dimension or settings.embedding_dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            return vector
        grams: list[str] = list(tokens)
        grams.extend(a + b for a, b in zip(tokens, tokens[1:]))
        for gram in grams:
            digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0:
            return vector
        return [round(v / norm, 6) for v in vector]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


provider: EmbeddingProvider = HashEmbeddingProvider()
