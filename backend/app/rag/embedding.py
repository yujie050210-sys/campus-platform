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
import os
import json
from urllib.request import Request
from typing import Protocol

from app.core.config import settings
from app.core import ssrf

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


def format_pgvector(vector: list[float]) -> str:
    if not vector or any(not math.isfinite(float(v)) for v in vector):
        raise ValueError("Invalid embedding vector")
    return "[" + ",".join(format(float(v), ".9g") for v in vector) + "]"


class OpenAICompatibleEmbeddingProvider:
    def __init__(self, base_url: str, api_key: str, model: str, dimension: int = 256,
                 *, allow_loopback: bool = False):
        self.base_url = ssrf.validate_outbound_url(base_url, allow_loopback=allow_loopback)
        self.api_key, self.model, self.dimension = api_key, model, dimension
        self.allow_loopback = allow_loopback

    def embed(self, texts: list[str]) -> list[list[float]]:
        url = ssrf.validate_outbound_url(self.base_url, allow_loopback=self.allow_loopback)
        payload: dict[str, object] = {"input": texts, "model": self.model}
        if os.getenv("EMBEDDING_SEND_DIMENSIONS", "").strip().lower() in {"1", "true", "yes", "on"}:
            payload["dimensions"] = self.dimension
        req = Request(url + "/embeddings", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"})
        with ssrf.safe_opener().open(req, timeout=3.0) as response:
            rows = json.loads(response.read())["data"]
        rows = sorted(rows, key=lambda item: item["index"])
        vectors = [row["embedding"] for row in rows]
        if len(vectors) != len(texts) or [r["index"] for r in rows] != list(range(len(texts))):
            raise ValueError("Invalid embedding response")
        for vector in vectors:
            if len(vector) != self.dimension:
                raise ValueError("Embedding dimension mismatch")
            format_pgvector(vector)
        return vectors


def get_embedding_provider() -> EmbeddingProvider:
    url = os.getenv("EMBEDDING_BASE_URL", "").strip()
    if settings.model_provider == "mock" or not url:
        return provider
    return OpenAICompatibleEmbeddingProvider(url, os.getenv("EMBEDDING_API_KEY", ""),
                                            os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3"), settings.embedding_dimension)
